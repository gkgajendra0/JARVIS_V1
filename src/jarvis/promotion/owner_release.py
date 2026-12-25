"""Owner releases: every production update runs from an exact release slot,
is watched for three days, and can return to the Last Known Good.

Owner decisions 25 Dec 2026: observe every production merge for three days;
roll back automatically only for objectively verified critical regressions,
with safeguards and notifications; production moves to the existing Phase-7
release slots (instead of ``git pull`` in the checkout).

The Phase-7 coordinators are bound to JARVIS's own governed engineering
changes (signed evidence, merges by its GitHub App). A change the OWNER
merged on GitHub has none of that, so this module does not invent it: it
reuses the same release mechanics - ``GitReleaseStager`` slots, the
``DeploymentMetadataStore`` active / Last Known Good / recovery records the
production supervisor already starts from, ``assess_ordinary_compatibility``
and the same schema rule as ``RollbackCoordinator`` - under an honest owner
record (``promotion_owner_<sha>``).

Deploy (the owner, replacing ``git pull``):
    python -m jarvis.promotion.owner_release deploy        # origin/main
The commit must be on origin/main (merged through the protected branch). It
gets its own Python environment built from its own dependency list
(``release_env``; releases with the same dependencies share one), so an
update never changes what the Last Known Good runs on. The slot is staged and
recorded; the supervisor switches at its next start, on that environment.

Watch (3 days, ``OBSERVATION_SECONDS``): runtime exposure (supervisor time
with JARVIS ready), spoken turns, operator tasks done / failed, failures,
spoken-turn latency, event-loop stalls and crashes, against the Last Known
Good's own record. Not enough use is "insufficient evidence", never success:
the window extends (up to ``MAX_OBSERVATION_SECONDS``), then the owner is
asked. Enough use and no worse: the release becomes the Last Known Good.

Automatic rollback only on objective critical regressions inside the window:
3 failed starts, 3 unexpected exits within 30 minutes, or the scoreboard
failing on the release. And only if it is safe: same schema versions as the
Last Known Good (no migrations since), the Last Known Good's own environment
present and healthy, and never twice for one release. Otherwise the owner is told.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from jarvis.dev_control import RuntimeReleaseIdentity

from .compatibility import assess_ordinary_compatibility
from .models import CompatibilityVerdict
from .release import (
    DeploymentMetadataStore,
    GitReleaseStager,
    RecoveryPhase,
    RecoveryRecord,
    ReleaseRecord,
    default_deployment_root,
    default_releases_root,
)
from .release_env import ReleaseEnvError, ReleaseEnvironments

OBSERVATION_SECONDS = 3 * 86_400
MAX_OBSERVATION_SECONDS = 14 * 86_400
MIN_RUNTIME_SECONDS = 4 * 3_600
MIN_SPOKEN_TURNS = 20
START_FAILURES_FOR_ROLLBACK = 3
EXITS_FOR_ROLLBACK = 3
EXIT_WINDOW_SECONDS = 30 * 60
ATTEMPT_PREFIX = "promotion_owner_"
_MIGRATION_DIRS = {
    "memory": "src/jarvis/memory/migrations",
    "incidents": "src/jarvis/incidents/migrations",
}
_TOTAL_MS = re.compile(r"scope=voice_turn\b.*?\btotal_ms=([0-9.]+)")
_OPERATOR_DONE = re.compile(r"^Operator finished \| state=(\w+)")
_MAX_LOG_LINES = 400_000

Git = Callable[..., subprocess.CompletedProcess]
Notify = Callable[[str, str, str], object]


class OwnerReleaseError(RuntimeError):
    pass


def _git_run(args, *, cwd: Path, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def schema_versions(root: Path) -> tuple[tuple[str, int], ...]:
    """Highest migration number per database in a source tree."""

    out = []
    for name, folder in sorted(_MIGRATION_DIRS.items()):
        numbers = [
            int(m.group(1))
            for p in (root / folder).glob("*.sql")
            if (m := re.match(r"(\d+)_", p.name))
        ]
        out.append((name, max(numbers, default=0)))
    return tuple(out)


def config_digest() -> str:
    """The machine configuration JARVIS starts with (shared by all releases)."""

    try:
        from jarvis.machine_config import default_machine_config_path

        data = default_machine_config_path().read_bytes()
    except (OSError, ImportError):
        data = b""
    return hashlib.sha256(data).hexdigest()


# -- the owner-release record -------------------------------------------------------


@dataclass(slots=True)
class Watch:
    sha: str
    lkg_sha: str
    phase: str  # pending | observing | accepted | rolled_back | rollback_blocked | worse | insufficient
    rollback_allowed: bool
    rollback_reason: str = ""
    deployed_at: float = 0.0
    observing_since: float = 0.0
    runtime_seconds: float = 0.0
    start_failures: int = 0
    exits: list[float] = field(default_factory=list)
    scoreboard_ok: bool | None = None
    notes: list[str] = field(default_factory=list)


class WatchStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _tx(self):
        from jarvis.improvement.notices import _open_shared

        with closing(_open_shared(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS watches (sha TEXT PRIMARY KEY, body TEXT NOT NULL)"
                )
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def set_env(self, sha: str, env: str) -> None:
        with self._tx() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS environments (sha TEXT PRIMARY KEY, env TEXT NOT NULL)"
            )
            db.execute(
                "INSERT INTO environments (sha, env) VALUES (?, ?) "
                "ON CONFLICT(sha) DO UPDATE SET env = excluded.env",
                (sha, env),
            )

    def env(self, sha: str) -> str:
        with self._tx() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS environments (sha TEXT PRIMARY KEY, env TEXT NOT NULL)"
            )
            row = db.execute(
                "SELECT env FROM environments WHERE sha = ?", (sha,)
            ).fetchone()
        return row[0] if row else ""

    def get(self, sha: str) -> Watch | None:
        with self._tx() as db:
            row = db.execute(
                "SELECT body FROM watches WHERE sha = ?", (sha,)
            ).fetchone()
        return Watch(**json.loads(row[0])) if row else None

    def put(self, watch: Watch) -> None:
        from dataclasses import asdict

        with self._tx() as db:
            db.execute(
                "INSERT INTO watches (sha, body) VALUES (?, ?) "
                "ON CONFLICT(sha) DO UPDATE SET body = excluded.body",
                (watch.sha, json.dumps(asdict(watch))),
            )


# -- measuring real use --------------------------------------------------------------


@dataclass(slots=True)
class Exposure:
    spoken_turns: int = 0
    turn_ms: list[float] = field(default_factory=list)
    tasks_done: int = 0
    tasks_failed: int = 0
    stalls: int = 0
    failures: int = 0

    @property
    def p50(self) -> float | None:
        return statistics.median(self.turn_ms) if len(self.turn_ms) >= 10 else None


def measure(log_path: Path, start: float, end: float, incidents=()) -> Exposure:
    """Read the structured log (and incidents) for one time window."""

    from jarvis.observability.evidence_query import _timestamp_epoch

    found = Exposure()
    seen = 0
    files = sorted(
        (p for p in log_path.parent.glob(log_path.name + "*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
    )
    for path in files:
        try:
            handle = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                seen += 1
                if seen > _MAX_LOG_LINES:
                    break
                if not (
                    "voice_turn" in line
                    or "Operator finished" in line
                    or "Event loop stall" in line
                ):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                at = _timestamp_epoch(record.get("timestamp"))
                if at is None or not start <= at < end:
                    continue
                event = str(record.get("event") or "")
                if match := _TOTAL_MS.search(event):
                    found.spoken_turns += 1
                    found.turn_ms.append(float(match.group(1)))
                elif match := _OPERATOR_DONE.search(event):
                    if match.group(1) == "done":
                        found.tasks_done += 1
                    elif match.group(1) in {"failed", "unconfirmed"}:
                        found.tasks_failed += 1
                elif event.startswith("Event loop stall"):
                    found.stalls += 1
    for incident in incidents:
        from jarvis.improvement.report import _occurrences

        found.failures += sum(1 for at in _occurrences(incident) if start <= at < end)
    return found


def worse_than(
    before: Exposure, after: Exposure, before_s: float, after_s: float
) -> list[str]:
    """Non-critical regressions: reported to the owner, never rolled back alone."""

    days_b, days_a = max(before_s / 86_400, 1 / 24), max(after_s / 86_400, 1 / 24)
    out = []
    rate_b, rate_a = before.failures / days_b, after.failures / days_a
    if after.failures >= 5 and rate_a >= 2 * max(rate_b, 0.5):
        out.append(f"failures went from {rate_b:.1f} to {rate_a:.1f} a day")
    if (
        before.p50
        and after.p50
        and after.p50 > before.p50 * 1.3
        and after.p50 - before.p50 > 300
    ):
        out.append(
            f"spoken replies slower: median {before.p50:.0f} -> {after.p50:.0f} ms"
        )
    tasks_b = before.tasks_done + before.tasks_failed
    tasks_a = after.tasks_done + after.tasks_failed
    if tasks_a >= 5 and tasks_b >= 5:
        fail_b, fail_a = before.tasks_failed / tasks_b, after.tasks_failed / tasks_a
        if fail_a > fail_b + 0.2:
            out.append(f"computer tasks failing more: {fail_b:.0%} -> {fail_a:.0%}")
    if after.stalls / max(after_s / 3600, 1) > 2 * max(
        before.stalls / max(before_s / 3600, 1), 0.5
    ):
        out.append("more event-loop stalls")
    return out


# -- the manager ----------------------------------------------------------------------


class OwnerReleases:
    def __init__(
        self,
        repo: Path,
        *,
        metadata: DeploymentMetadataStore | None = None,
        stager: GitReleaseStager | None = None,
        watches: WatchStore | None = None,
        git: Git = _git_run,
        notify: Notify | None = None,
        clock=time.time,
        config=config_digest,
        environments: ReleaseEnvironments | None = None,
    ) -> None:
        self.repo = repo
        self.metadata = metadata or DeploymentMetadataStore(default_deployment_root())
        self.stager = stager or GitReleaseStager(repo, default_releases_root())
        self.watches = watches or WatchStore(
            default_deployment_root() / "owner_releases.db"
        )
        self._git = git
        self._clock = clock
        self._config = config
        self.environments = environments or ReleaseEnvironments(
            default_deployment_root() / "envs"
        )
        if notify is None:
            from jarvis.improvement import notices

            notify = notices.notify
        self._notify = notify

    # -- records ---------------------------------------------------------------------

    def _record(self, sha: str, root: Path, *, kind: str) -> ReleaseRecord:
        return ReleaseRecord(
            release_sha=sha,
            release_root=str(root),
            promotion_attempt_id=f"{ATTEMPT_PREFIX}{sha[:16]}",
            promotion_evidence_digest=_digest({"kind": kind, "sha": sha}),
            config_digest=self._config(),
            schema_versions=schema_versions(root),
            accepted_at_epoch=self._clock(),
        )

    def _resolve(self, ref: str) -> str:
        fetched = self._git(
            ["fetch", "--quiet", "origin", "main"], cwd=self.repo, timeout=300
        )
        if fetched.returncode != 0:
            raise OwnerReleaseError("could not fetch origin/main")
        sha = self._git(
            ["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=self.repo
        ).stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise OwnerReleaseError(f"unknown commit {ref!r}")
        on_main = self._git(
            ["merge-base", "--is-ancestor", sha, "origin/main"], cwd=self.repo
        )
        if on_main.returncode != 0:
            raise OwnerReleaseError("only commits merged into main can be released")
        return sha

    def _environment(self, sha: str, root: Path) -> str:
        try:
            env = self.environments.ensure(root)
        except ReleaseEnvError as exc:
            raise OwnerReleaseError(
                f"could not build this release's environment: {exc}"
            ) from exc
        self.watches.set_env(sha, str(env.path))
        return str(env.path)

    def python_for(self, sha: str) -> str:
        """The interpreter of a managed release's own, checked environment.

        Raises ReleaseEnvironmentMissing when it is missing or broken: a
        managed release never falls back to another interpreter.
        """

        from .release_env import ReleaseEnvironmentMissing, python_in

        env = self.watches.env(sha)
        if not env or not self.environments.healthy(Path(env)):
            raise ReleaseEnvironmentMissing(
                f"release {sha[:10]}: its own environment is missing or broken"
            )
        return str(python_in(Path(env)))

    def bootstrap(self) -> ReleaseRecord:
        """First use: the revision production runs today becomes the first
        Last Known Good (it has been running; no switch happens)."""

        existing = self.metadata.lkg()
        if existing is not None:
            return existing
        dirty = self._git(
            ["status", "--porcelain", "--untracked-files=no"], cwd=self.repo
        ).stdout
        if dirty.strip():
            raise OwnerReleaseError("the production checkout has local changes")
        sha = self._git(["rev-parse", "HEAD"], cwd=self.repo).stdout.strip()
        self._resolve(sha)
        root = self.stager.stage(sha)
        self._environment(sha, root)  # its own environment, apart from the checkout's
        record = self._record(sha, root, kind="owner_bootstrap")
        self.metadata.set_lkg(record)
        self.metadata.set_active(record)
        return record

    def deploy(self, ref: str = "origin/main") -> Watch:
        lkg = self.bootstrap()
        if self.metadata.recovery() is not None:
            raise OwnerReleaseError(
                "a release switch is already pending or being watched"
            )
        sha = self._resolve(ref)
        active = self.metadata.active()
        if active is not None and active.release_sha == sha:
            raise OwnerReleaseError("that commit is already running")
        root = self.stager.stage(sha)
        # The release runs on an environment built from its own dependency
        # list; a failure to build it means no deployment.
        self._environment(sha, root)
        changed = self._git(
            ["diff", "--name-only", lkg.release_sha, sha], cwd=self.repo
        ).stdout.split()
        candidate = self._record(sha, root, kind="owner_release")
        allowed, reason = self._rollback_safety(candidate, lkg, changed)
        watch = Watch(
            sha=sha,
            lkg_sha=lkg.release_sha,
            phase="pending",
            rollback_allowed=allowed,
            rollback_reason=reason,
            deployed_at=self._clock(),
        )
        self.watches.put(watch)
        self.metadata.set_recovery(
            RecoveryRecord(
                f"deployment_owner_{sha[:16]}",
                candidate.promotion_attempt_id,
                RecoveryPhase.STAGED,
                candidate,
                lkg,
            )
        )
        keep = {
            Path(self.watches.env(r.release_sha)).name
            for r in (self.metadata.active(), lkg, candidate)
            if r is not None and self.watches.env(r.release_sha)
        }
        self.environments.prune(keep)
        return watch

    def _rollback_safety(
        self, candidate: ReleaseRecord, lkg: ReleaseRecord, changed: list[str]
    ) -> tuple[bool, str]:
        """Same rule as RollbackCoordinator, plus dependencies and config."""

        if candidate.schema_versions != lkg.schema_versions:
            return False, "the release changes a database schema"
        if changed:
            evidence = assess_ordinary_compatibility(changed).evidence
            if evidence.dbos is not CompatibilityVerdict.SAFE:
                return False, "the release changes durable workflow storage"
        if candidate.config_digest != lkg.config_digest:
            return False, "the machine configuration changed since the Last Known Good"
        env = self.watches.env(lkg.release_sha)
        if not env or not self.environments.healthy(Path(env)):
            return False, "the Last Known Good's own environment is missing or broken"
        return True, ""

    # -- supervisor hooks --------------------------------------------------------------

    def _owned_recovery(self) -> RecoveryRecord | None:
        recovery = self.metadata.recovery()
        if recovery is None or not recovery.attempt_id.startswith(ATTEMPT_PREFIX):
            return None
        return recovery

    def _set_phase(
        self, recovery: RecoveryRecord, phase: RecoveryPhase
    ) -> RecoveryRecord:
        updated = RecoveryRecord(
            recovery.deployment_id,
            recovery.attempt_id,
            phase,
            recovery.candidate,
            recovery.lkg,
        )
        self.metadata.set_recovery(updated)
        return updated

    def startup(self) -> RuntimeReleaseIdentity | None:
        """What the supervisor should start, if an owner release decides it."""

        recovery = self._owned_recovery()
        if recovery is None:
            return None
        watch = self.watches.get(recovery.candidate.release_sha)
        if recovery.phase in {
            RecoveryPhase.ROLLBACK_STARTED,
            RecoveryPhase.ROLLBACK_VERIFIED,
        }:
            return recovery.lkg.runtime_identity()
        if watch is not None and watch.start_failures >= START_FAILURES_FOR_ROLLBACK:
            return self._rollback(recovery, watch, "failed to start 3 times")
        self._set_phase(recovery, RecoveryPhase.NEW_RUNTIME_STARTED)
        return recovery.candidate.runtime_identity()

    def started(self) -> None:
        """The started release passed readiness."""

        recovery = self._owned_recovery()
        if recovery is None:
            return
        if recovery.phase is RecoveryPhase.ROLLBACK_STARTED:
            self.metadata.set_active(recovery.lkg)
            self._set_phase(recovery, RecoveryPhase.ROLLBACK_VERIFIED)
            self.metadata.clear_recovery()
            return
        self.metadata.set_active(recovery.candidate)
        self._set_phase(recovery, RecoveryPhase.NEW_RUNTIME_VERIFIED)
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is not None and watch.phase == "pending":
            watch.phase, watch.observing_since = "observing", self._clock()
            self.watches.put(watch)

    def start_failed(self) -> None:
        recovery = self._owned_recovery()
        if recovery is None or recovery.phase is RecoveryPhase.ROLLBACK_STARTED:
            if recovery is not None:
                self._notify(
                    "critical",
                    f"lkg-start-failed-{recovery.lkg.release_sha[:12]}",
                    "I rolled back, but the previous version also failed to start. I need you.",
                )
            return
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is not None:
            watch.start_failures += 1
            self.watches.put(watch)
        self._set_phase(recovery, RecoveryPhase.STARTUP_FAILED)

    def environment_missing(self) -> RuntimeReleaseIdentity | None:
        """The release could not start because its own environment is missing
        or broken: straight back to the Last Known Good (if its environment is
        healthy), or the owner is told."""

        recovery = self._owned_recovery()
        if recovery is None:
            return None
        if recovery.phase is RecoveryPhase.ROLLBACK_STARTED:
            self._notify(
                "critical",
                f"lkg-env-broken-{recovery.lkg.release_sha[:12]}",
                "I rolled back, but the previous version's own environment is "
                "missing or broken, so I cannot start it. I need you.",
            )
            return None
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is None:
            return None
        self._set_phase(recovery, RecoveryPhase.STARTUP_FAILED)
        return self._rollback(
            recovery, watch, "could not start: its own environment is missing or broken"
        )

    def exited(self) -> RuntimeReleaseIdentity | None:
        """JARVIS exited unexpectedly; the Last Known Good to start instead, or
        None to let the supervisor's own recovery restart the same release."""

        recovery = self._owned_recovery()
        if recovery is None or recovery.phase is not RecoveryPhase.NEW_RUNTIME_VERIFIED:
            return None
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is None or watch.phase != "observing":
            return None
        now = self._clock()
        watch.exits = [t for t in watch.exits if now - t <= EXIT_WINDOW_SECONDS] + [now]
        self.watches.put(watch)
        if len(watch.exits) >= EXITS_FOR_ROLLBACK:
            return self._rollback(recovery, watch, "crashed 3 times within 30 minutes")
        return None

    def scoreboard_result(self, ok: bool | None) -> RuntimeReleaseIdentity | None:
        """The scoreboard run on the release once it is up (None: could not run)."""

        recovery = self._owned_recovery()
        if recovery is None or ok is None:
            return None
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is None or watch.scoreboard_ok is not None:
            return None
        watch.scoreboard_ok = ok
        self.watches.put(watch)
        if ok is False:
            return self._rollback(
                recovery, watch, "the scoreboard got worse on this PC"
            )
        return None

    def _rollback(
        self, recovery: RecoveryRecord, watch: Watch, why: str
    ) -> RuntimeReleaseIdentity | None:
        sha = recovery.candidate.release_sha[:10]
        blocked = ""
        if not watch.rollback_allowed or watch.phase == "rolled_back":
            blocked = watch.rollback_reason or "it was already rolled back once"
        else:
            # Checked again now, not only at deploy time (review 25 Dec).
            env = self.watches.env(recovery.lkg.release_sha)
            if not env or not self.environments.healthy(Path(env)):
                blocked = "the previous version's own environment is missing or broken"
        if blocked:
            watch.phase = "rollback_blocked"
            watch.notes.append(why)
            self.watches.put(watch)
            self._notify(
                "critical",
                f"release-critical-{sha}",
                f"The new version {sha} {why}, and I cannot roll back automatically "
                f"because {blocked}. I need you.",
            )
            return None
        watch.phase = "rolled_back"
        watch.notes.append(why)
        self.watches.put(watch)
        self._set_phase(recovery, RecoveryPhase.ROLLBACK_STARTED)
        self._notify(
            "critical",
            f"release-rolled-back-{sha}",
            f"The new version {sha} {why}, so I went back to the previous version "
            f"{recovery.lkg.release_sha[:10]}. Nothing else was changed.",
        )
        return recovery.lkg.runtime_identity()

    def tick(self, alive_seconds: float) -> None:
        """Called by the supervisor while JARVIS is up and healthy."""

        recovery = self._owned_recovery()
        if recovery is None or recovery.phase is not RecoveryPhase.NEW_RUNTIME_VERIFIED:
            return
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is None or watch.phase != "observing":
            return
        watch.runtime_seconds += max(0.0, float(alive_seconds))
        self.watches.put(watch)

    def evaluate(self, log_path: Path, incidents=()) -> str:
        """At the end of the window: accept, extend, or tell the owner."""

        recovery = self._owned_recovery()
        if recovery is None:
            return ""
        watch = self.watches.get(recovery.candidate.release_sha)
        if watch is None or watch.phase != "observing":
            return ""
        now = self._clock()
        elapsed = now - watch.observing_since
        after = measure(log_path, watch.observing_since, now, incidents)
        enough = (
            watch.runtime_seconds >= MIN_RUNTIME_SECONDS
            and after.spoken_turns >= MIN_SPOKEN_TURNS
        )
        summary = (
            f"version {watch.sha[:10]}: {elapsed / 3600:.1f} h watched, "
            f"{watch.runtime_seconds / 3600:.1f} h in use, {after.spoken_turns} spoken turns, "
            f"{after.tasks_done} tasks done, {after.tasks_failed} failed, {after.failures} failures"
        )
        if elapsed < OBSERVATION_SECONDS:
            return "watching " + summary
        if not enough:
            if elapsed < MAX_OBSERVATION_SECONDS:
                return "insufficient evidence so far (window extended): " + summary
            watch.phase = "insufficient"
            self.watches.put(watch)
            self._notify(
                "intervention",
                f"release-insufficient-{watch.sha[:10]}",
                f"The new version {watch.sha[:10]} was barely used in two weeks, so I cannot "
                "judge it. It keeps running; tell me if it is fine to keep.",
            )
            return "insufficient evidence: " + summary
        before_start = max(0.0, watch.deployed_at - (now - watch.observing_since))
        before = measure(log_path, before_start, watch.deployed_at, incidents)
        findings = worse_than(before, after, watch.deployed_at - before_start, elapsed)
        if findings:
            watch.phase = "worse"
            watch.notes += findings
            self.watches.put(watch)
            self._notify(
                "intervention",
                f"release-worse-{watch.sha[:10]}",
                f"After three days the new version {watch.sha[:10]} looks worse: "
                + "; ".join(findings)
                + ". It keeps running; tell me whether to go back.",
            )
            return "worse: " + summary
        watch.phase = "accepted"
        self.watches.put(watch)
        self.metadata.set_lkg(recovery.candidate)
        self.metadata.clear_recovery()
        return "accepted as Last Known Good: " + summary


# -- the command line ---------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Owner releases from exact release slots"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    deploy = sub.add_parser(
        "deploy", help="stage a merged commit; JARVIS switches at its next start"
    )
    deploy.add_argument("ref", nargs="?", default="origin/main")
    deploy.add_argument("--repo", type=Path, default=Path.cwd())
    status = sub.add_parser(
        "status", help="active, Last Known Good and the current watch"
    )
    status.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    releases = OwnerReleases(args.repo)
    if args.command == "deploy":
        try:
            watch = releases.deploy(args.ref)
        except OwnerReleaseError as exc:
            print(f"Not deployed: {exc}")
            return 1
        print(
            f"Staged {watch.sha[:10]} (Last Known Good {watch.lkg_sha[:10]}). Restart JARVIS to switch."
        )
        print(
            "Automatic rollback: "
            + (
                "allowed"
                if watch.rollback_allowed
                else f"not possible ({watch.rollback_reason})"
            )
        )
        return 0
    active, lkg = releases.metadata.active(), releases.metadata.lkg()
    print(
        f"Active: {active.release_sha[:10] if active else 'checkout (no release slots yet)'}"
    )
    print(f"Last Known Good: {lkg.release_sha[:10] if lkg else '-'}")
    recovery = releases.metadata.recovery()
    if recovery is not None:
        watch = releases.watches.get(recovery.candidate.release_sha)
        print(f"Switch: {recovery.phase.value}; watch: {watch.phase if watch else '-'}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
