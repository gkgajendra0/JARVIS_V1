"""The builder: a fix brief becomes a tested draft pull request, by itself.

Owner decisions 25 Dec 2026: the coding agent runs on the owner's PC first,
built to move to GitHub later; it may investigate, research, fix on separate
branches, run tests and raise pull requests without waiting; security fixes
are prepared and tested, never merged; nothing reaches main without the owner.

Review 25 Dec: a git worktree is not a sandbox. The trust boundary is now:

TRUSTED (this code, from main, on the PC): picks the work, makes clean clones
in a throwaway run folder, cleans the brief, reads the agent's patch as data,
checks it (protected core, private data, removed or weakened tests), applies
it to its own clone, commits, pushes and opens the draft pull request. It
never runs anything the agent or the candidate wrote.

UNTRUSTED (sandbox.py, a fresh container per step): the coding agent (Claude
Code, its Claude token only, network to the Claude API only), installing the
candidate's dependencies into a clean environment (network to the package
index only) and the vulnerability rescan, and every check that runs candidate
code - ruff, tests, the scoreboard proposal - with no network and no
credentials. Containers never see the production checkout, its .git,
JARVIS's data or the owner's home folder.

The local checks are quality gates; the security boundary is the sandbox.
The pull request then runs GitHub CI (Linux and Windows) on GitHub's machines,
and the owner decides.

Durable (review 25 Dec): attempts live in SQLite (``builder.db``); one run at
a time across processes; a run interrupted by a crash or restart is found at
the next start, its containers and folders removed, and its branch or pull
request (if it got that far) recorded instead of being made twice.

Moving to GitHub later swaps the Sandbox (the same steps on a hosted runner)
and the publisher; the gates and the flow stay.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from jarvis.improvement import notices
from jarvis.improvement.privacy import PrivateDataScanner
from jarvis.improvement.proposal import weakened_tests
from jarvis.improvement.protected import PROTECTED_PATHS, protected_changes
from jarvis.improvement.sandbox import (
    DockerSandbox,
    Mount,
    Step,
    StepResult,
    writable_folder,
)

RETRY_AFTER_SECONDS = 7 * 86_400
DEFAULT_MAX_PER_DAY = 2
AGENT_TIMEOUT_SECONDS = 45 * 60
INSTALL_TIMEOUT_SECONDS = 30 * 60
TEST_TIMEOUT_SECONDS = 40 * 60
RUN_LEASE_SECONDS = 4 * 3600  # longer than any run; older "running" = interrupted
MAX_PATCH_BYTES = 2 * 1024 * 1024
TEST_EXTRAS = "dev,phase45d-acceptance,hands"  # as CI's Linux job
BLINGFIRE_WHEEL = (
    "https://files.pythonhosted.org/packages/8f/27/408c435cbed31fa3601ff32ef0499ff594cd898b"
    "483c9b4017e9df906de6/livekit_blingfire-1.1.0-cp311-cp311-manylinux_2_24_x86_64."
    "manylinux_2_28_x86_64.whl"
)
DEPENDENCY_FILES = (
    "pyproject.toml",
    "requirements",
    "constraints",
    "uv.lock",
    "poetry.lock",
)
INSTALL_SCRIPT = (
    "set -e; python -m venv /work/venv; "
    f"/work/venv/bin/pip install --quiet '{BLINGFIRE_WHEEL}'; "
    f"/work/venv/bin/pip install --quiet '/work/repo[{TEST_EXTRAS}]'; "
    "/work/venv/bin/pip list --format json > /work/out/installed.json; "
    # The exact versions installed from the index; local/direct-URL installs
    # (JARVIS itself, the pinned wheel) are listed apart and not audited.
    "/work/venv/bin/pip freeze --all > /work/out/freeze.txt; "
    "grep -v ' @ ' /work/out/freeze.txt > /work/out/pinned.txt || true; "
    "grep ' @ ' /work/out/freeze.txt | sed 's/ @ .*//' > /work/out/local.txt || true; "
    "pip-audit --requirement /work/out/pinned.txt --no-deps --disable-pip "
    "--format json --progress-spinner off -o /work/out/audit.json || true; "
    # pip-audit exits 1 when it finds vulnerabilities: the result file decides
    # (parse_audit fails a missing, malformed or incomplete one).
    "test -s /work/out/audit.json"
)
BUILDER_NAME = "JARVIS builder"
BUILDER_EMAIL = "jarvis-builder@users.noreply.github.com"

GitRunner = Callable[..., subprocess.CompletedProcess]


def _run(
    args, *, cwd: Path | None = None, timeout: float = 600
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


class Sandbox(Protocol):
    run_label: str

    def available(self) -> bool: ...
    def ensure_image(self) -> None: ...
    def run(self, step: Step) -> StepResult: ...
    def cleanup(self) -> None: ...


@dataclass(frozen=True, slots=True)
class BuildTask:
    key: str
    title: str
    brief: str
    tests: tuple[str, ...] = ()
    kind: str = "fix"  # fix | security
    advisories: tuple[str, ...] = ()  # security: vulnerability ids to remove


# -- what the coding model is told ------------------------------------------------

AGENT_RULES = """You are fixing one problem in JARVIS, the owner's personal assistant.
You are in a throwaway container with a clone of the public repository in /work/repo.

Rules (JARVIS checks them after you finish and discards the change if broken):
- Do not change these protected paths: {protected}.
- Reproduce the problem with a new or extended test under tests/ first, then fix it.
  Never delete, skip or weaken an existing test.
- Keep the change small and general: fix the cause for every case, not one sentence or app.
- Use only fictional names and data; never real people, contacts or recordings.
- Run ruff and the tests you touched: python -m ruff check <files>; python -m pytest -q <tests>.
- You may search the web. Do not commit or push: JARVIS does that.
- Finish with a short plain summary: what was wrong, what you changed, which tests prove it.
  The repository is PUBLIC and your summary is published: no names, paths or personal details.

The problem:
"""

_PRIVATE_SECTIONS = ("## Symptoms reported", "## Evidence")


def public_text(text: str) -> str:
    """The brief without its private sections (symptoms, evidence)."""

    keep = []
    skipping = False
    for line in text.splitlines():
        if line.startswith("## "):
            skipping = line.startswith(_PRIVATE_SECTIONS)
        if not skipping:
            keep.append(line)
    return "\n".join(keep)


def agent_brief(task: BuildTask, scanner: PrivateDataScanner) -> str:
    """Only what the fix needs leaves the PC: the public part, redacted."""

    rules = AGENT_RULES.format(protected=", ".join(PROTECTED_PATHS))
    return rules + scanner.redact(public_text(task.brief))


# -- durable state ------------------------------------------------------------------


@dataclass(slots=True)
class Attempt:
    id: str
    key: str
    started: float
    state: str = "running"  # running | done
    outcome: str = (
        ""  # pr, failed_gates, no_change, agent_failed, protected, private, ...
    )
    detail: str = ""
    branch: str = ""
    pr: str = ""
    run_dir: str = ""
    host: str = ""


class BuilderStore:
    """Attempts in SQLite; at most one running attempt at a time."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _tx(self):
        from jarvis.improvement.notices import _open_shared

        with closing(_open_shared(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS attempts (
                        id TEXT PRIMARY KEY, key TEXT NOT NULL, started REAL NOT NULL,
                        state TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT '',
                        detail TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT '',
                        pr TEXT NOT NULL DEFAULT '', run_dir TEXT NOT NULL DEFAULT '',
                        host TEXT NOT NULL DEFAULT ''
                    )"""
                )
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    _COLUMNS = "id, key, started, state, outcome, detail, branch, pr, run_dir, host"

    def all(self) -> list[Attempt]:
        with self._tx() as db:
            rows = db.execute(
                f"SELECT {self._COLUMNS} FROM attempts ORDER BY started"
            ).fetchall()
        return [Attempt(*row) for row in rows]

    def begin(self, attempt: Attempt, *, now: float) -> bool:
        """Record a new running attempt; False if another run holds the lease."""

        with self._tx() as db:
            busy = db.execute(
                "SELECT 1 FROM attempts WHERE state = 'running' AND started > ?",
                (now - RUN_LEASE_SECONDS,),
            ).fetchone()
            if busy:
                return False
            db.execute(
                f"INSERT INTO attempts ({self._COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    attempt.id,
                    attempt.key,
                    attempt.started,
                    "running",
                    "",
                    "",
                    attempt.branch,
                    "",
                    attempt.run_dir,
                    attempt.host,
                ),
            )
        return True

    def finish(
        self, attempt_id: str, outcome: str, detail: str = "", pr: str = ""
    ) -> None:
        with self._tx() as db:
            db.execute(
                "UPDATE attempts SET state = 'done', outcome = ?, detail = ?, pr = ? "
                "WHERE id = ?",
                (outcome, detail[:500], pr, attempt_id),
            )

    def interrupted(self, *, now: float, host: str) -> list[Attempt]:
        """Running attempts of this PC whose process is gone (any age), or of
        any PC past the lease."""

        out = []
        for attempt in self.all():
            if attempt.state != "running":
                continue
            if attempt.host == host or now - attempt.started > RUN_LEASE_SECONDS:
                out.append(attempt)
        return out

    def tried_recently(self, key: str, now: float) -> bool:
        return any(
            a.key == key and now - a.started < RETRY_AFTER_SECONDS for a in self.all()
        )

    def runs_today(self, now: float) -> int:
        today = datetime.fromtimestamp(now, UTC).date()
        return sum(
            1
            for a in self.all()
            if datetime.fromtimestamp(a.started, UTC).date() == today
        )


# -- picking work ---------------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:40] or "fix"


def brief_tasks(briefs_dir: Path) -> list[BuildTask]:
    """Fix briefs as tasks, most frequent first (the report's order)."""

    tasks = []
    for path in sorted(briefs_dir.glob("fix-brief-*.md")):
        text = path.read_text(encoding="utf-8")
        title_match = re.search(r"^#\s*(?:Fix brief:\s*)?(.+)$", text, re.MULTILINE)
        title = title_match.group(1).strip() if title_match else path.stem
        count_match = re.search(r"(\d+)\s+times?", text)
        tests = tuple(sorted(set(re.findall(r"`(tests/[\w/]+\.py)`", text))))
        tasks.append(
            (
                -(int(count_match.group(1)) if count_match else 0),
                BuildTask(key=path.stem, title=title, brief=text, tests=tests),
            )
        )
    return [task for _, task in sorted(tasks, key=lambda item: item[0])]


def security_tasks(root: Path, *, runner: GitRunner = _run) -> list[BuildTask]:
    """Known-vulnerable installed packages with a fixed version (pip-audit)."""

    try:
        result = runner(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "--format",
                "json",
                "--progress-spinner",
                "off",
            ],
            cwd=root,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    audit = parse_audit(result.stdout)
    if not audit.ok:
        notices.notify(
            "intervention",
            "builder-audit-broken",
            "My daily security scan could not run properly on this PC; please check pip-audit.",
        )
        return []
    advisories, lines = set(audit.ids), list(audit.lines)
    if not lines:
        return []
    brief = (
        "# Security: vulnerable dependencies\n\nInstalled packages with known "
        "vulnerabilities and fixed versions (pip-audit):\n\n"
        + "\n".join(lines)
        + "\n\nRaise the minimum versions in pyproject.toml to the fixed versions (smallest "
        "safe step), keep everything else unchanged, and run the tests. If a fixed version "
        "breaks JARVIS, explain why in your summary instead of forcing it."
    )
    key = "security-" + _slug(" ".join(sorted(lines)))[:30]
    return [
        BuildTask(
            key=key,
            title="Security: vulnerable dependencies",
            brief=brief,
            kind="security",
            advisories=tuple(sorted(advisories)),
        )
    ]


@dataclass(frozen=True, slots=True)
class Audit:
    """A pip-audit result that can be trusted to be complete, or why not."""

    ok: bool
    ids: frozenset[str] = frozenset()  # vulnerability ids that have a fix
    lines: tuple[str, ...] = ()
    problem: str = ""


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name)).casefold()


def parse_audit(text: str | None, installed: list[str] | None = None) -> Audit:
    """Missing, malformed or incomplete output is a failed scan, never "clean".

    ``installed``: every distribution in the environment; each must appear in
    the audit (audited, or skipped with a stated reason) - otherwise the
    scan did not cover what will ship.
    """

    if not text or not text.strip():
        return Audit(False, problem="no vulnerability scan output")
    try:
        data = json.loads(text)
    except ValueError:
        return Audit(False, problem="vulnerability scan output is not valid JSON")
    deps = data.get("dependencies") if isinstance(data, dict) else None
    if not isinstance(deps, list) or not deps:
        return Audit(False, problem="vulnerability scan listed no dependencies")
    ids: set[str] = set()
    lines = []
    seen = set()
    for dep in deps:
        if not isinstance(dep, dict) or not isinstance(dep.get("name"), str):
            return Audit(False, problem="vulnerability scan entry without a name")
        seen.add(_canon(dep["name"]))
        if "skip_reason" in dep:
            continue
        vulns = dep.get("vulns")
        if not isinstance(vulns, list) or not isinstance(dep.get("version"), str):
            return Audit(False, problem=f"incomplete scan entry for {dep['name']}")
        for vuln in vulns:
            if not isinstance(vuln, dict) or not vuln.get("id"):
                return Audit(
                    False, problem=f"malformed vulnerability for {dep['name']}"
                )
            fixes = ", ".join(str(v) for v in vuln.get("fix_versions") or ())
            if fixes:
                ids.add(str(vuln["id"]))
                lines.append(
                    f"- {dep['name']} {dep['version']}: {vuln['id']} (fixed in {fixes})"
                )
    if installed is not None:
        missing = sorted({_canon(n) for n in installed} - seen)
        if missing:
            return Audit(False, problem="scan did not cover: " + ", ".join(missing[:5]))
    return Audit(True, frozenset(ids), tuple(dict.fromkeys(lines)))


def _installed_names(text: str | None) -> list[str] | None:
    """``pip list --format json`` output -> names; None if unusable."""

    try:
        rows = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(rows, list) or not rows:
        return None
    names = [r.get("name") for r in rows if isinstance(r, dict)]
    return None if not names or not all(isinstance(n, str) for n in names) else names


# -- reading the agent's patch as data ---------------------------------------------------


@dataclass(slots=True)
class PatchFacts:
    paths: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


_UNSAFE_MODES = re.compile(
    r"^\s*(?:create|delete|mode change) mode (?:\d+ => )?(120000|160000)"
)


def patch_facts(summary: str, numstat_z: str) -> PatchFacts:
    """Paths a patch touches and anything it may not do (links, submodules,
    paths outside the repository, git internals)."""

    facts = PatchFacts()
    fields = [f for f in numstat_z.split("\0") if f != ""]
    i = 0
    while i < len(fields):
        parts = fields[i].split("\t")
        if len(parts) >= 3 and parts[2]:
            facts.paths.append(parts[2])
            i += 1
        elif len(parts) >= 3:  # rename/copy: the next two fields are old, new
            facts.paths += fields[i + 1 : i + 3]
            i += 3
        else:
            i += 1
    for path in facts.paths:
        pure = path.replace("\\", "/")
        if (
            pure.startswith("/")
            or ".." in pure.split("/")
            or pure.split("/")[0] == ".git"
        ):
            facts.problems.append(f"unsafe path {path}")
    for line in summary.splitlines():
        if _UNSAFE_MODES.match(line):
            facts.problems.append("symbolic link or submodule: " + line.strip()[:120])
    return facts


# -- the run ------------------------------------------------------------------------------


@dataclass(slots=True)
class RunOutcome:
    outcome: str
    detail: str = ""
    pr: str = ""
    commit: str = ""  # the exact commit that was qualified (and published)


def _remove_tree(path: Path) -> None:
    def unlock(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if path.exists():
        shutil.rmtree(path, onerror=unlock)


# -- publishing as a restricted identity (never the owner's) -----------------------


class PublishError(RuntimeError):
    pass


class GitHubPublisher:
    """Pushes branches and opens draft pull requests with the builder's own
    token: a separate GitHub identity with access to this repository only
    (contents + pull requests), never the owner's account, so it can never
    produce the owner's approval (review 25 Dec, second round)."""

    API = "https://api.github.com"

    def __init__(
        self, slug: str, token: str, *, git: GitRunner | None = None, http=None
    ) -> None:
        self.slug = slug
        self._token = token
        self._git = git or _run_env
        self._http = http or self._urllib

    def _urllib(self, method: str, path: str, body: dict | None = None):
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            self.API + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            return exc.code, None

    def _call(self, method: str, path: str, body: dict | None = None):
        status, data = self._http(method, path, body)
        if status >= 300:
            raise PublishError(f"GitHub {method} {path.split('?')[0]}: HTTP {status}")
        return data

    def verify_identity(self) -> str:
        """The token's login; refused if it is the repository owner's."""

        if not self._token:
            raise PublishError("no publishing token for the builder")
        login = str((self._call("GET", "/user") or {}).get("login") or "")
        owner = str(
            ((self._call("GET", f"/repos/{self.slug}") or {}).get("owner") or {}).get(
                "login"
            )
            or ""
        )
        if not login or not owner:
            raise PublishError("could not establish the publishing identity")
        if login.casefold() == owner.casefold():
            raise PublishError(
                "the publishing token belongs to the owner; use the builder's own identity"
            )
        return login

    def push(self, repo: Path, commit: str, branch: str) -> None:
        import base64

        basic = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
        env = {
            **os.environ,
            # Given to git through its environment, never on a command line.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
            "GIT_TERMINAL_PROMPT": "0",
        }
        pushed = self._git(
            [
                "git",
                "push",
                "--quiet",
                f"https://github.com/{self.slug}.git",
                f"{commit}:refs/heads/{branch}",
            ],
            cwd=repo,
            timeout=300,
            env=env,
        )
        if pushed.returncode != 0:
            raise PublishError(
                "push failed: " + _scrub(pushed.stderr, self._token)[-200:]
            )
        ref = self._call("GET", f"/repos/{self.slug}/git/ref/heads/{branch}") or {}
        if str((ref.get("object") or {}).get("sha") or "") != commit:
            raise PublishError(
                "the pushed branch does not point at the qualified commit"
            )

    def find_pr(self, branch: str) -> str:
        owner = self.slug.split("/")[0]
        rows = (
            self._call(
                "GET", f"/repos/{self.slug}/pulls?head={owner}:{branch}&state=all"
            )
            or []
        )
        return str(rows[0].get("html_url") or "") if rows else ""

    def open_draft(self, branch: str, title: str, body: str) -> tuple[str, int]:
        data = self._call(
            "POST",
            f"/repos/{self.slug}/pulls",
            {
                "title": title,
                "head": branch,
                "base": "main",
                "body": body,
                "draft": True,
            },
        )
        return str(data.get("html_url") or ""), int(data.get("number") or 0)

    def withdraw(self, number: int, branch: str) -> None:
        """Acceptance only: close the trial pull request and delete its branch."""

        self._call("PATCH", f"/repos/{self.slug}/pulls/{number}", {"state": "closed"})
        self._call("DELETE", f"/repos/{self.slug}/git/refs/heads/{branch}")


def _run_env(
    args, *, cwd=None, timeout: float = 600, env=None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=env,
    )


def _scrub(text: str, secret: str) -> str:
    return (text or "").replace(secret, "***") if secret else (text or "")


# -- the builder -------------------------------------------------------------------


class Builder:
    def __init__(
        self,
        repo: Path,
        *,
        sandbox_factory: Callable[[str], Sandbox],
        store: BuilderStore,
        work_root: Path,
        scanner: PrivateDataScanner,
        claude_token: Callable[[], str],
        publisher,
        git: GitRunner = _run,
        notify=notices.notify,
        max_per_day: int = DEFAULT_MAX_PER_DAY,
        clock=time.time,
        log=print,
    ) -> None:
        self.repo = repo
        self.store = store
        self.work_root = work_root
        self.scanner = scanner
        self.publisher = publisher
        self._sandbox_factory = sandbox_factory
        self._claude_token = claude_token
        self._git_run = git
        self._notify = notify
        self.max_per_day = max_per_day
        self._clock = clock
        self._log = log
        self._host = socket.gethostname()
        self._no_hooks = work_root / "no-hooks"

    # host git: only ever on the builder's own clones, hooks disabled
    def _git(
        self, *args, cwd: Path, timeout: float = 300
    ) -> subprocess.CompletedProcess:
        self._no_hooks.mkdir(parents=True, exist_ok=True)
        return self._git_run(
            [
                "git",
                "-c",
                f"core.hooksPath={self._no_hooks}",
                "-c",
                "core.fsmonitor=false",
                # Exact bytes on every OS: Git for Windows would otherwise turn
                # line endings into CRLF and the agent's patch would not apply.
                "-c",
                "core.autocrlf=false",
                *args,
            ],
            cwd=cwd,
            timeout=timeout,
        )

    def origin_url(self) -> str:
        return self._git_run(
            ["git", "remote", "get-url", "origin"], cwd=self.repo
        ).stdout.strip()

    # -- recovery ---------------------------------------------------------------------

    def recover(self) -> list[Attempt]:
        """Finish attempts a crash or restart left running."""

        now = self._clock()
        recovered = self.store.interrupted(now=now, host=self._host)
        for attempt in recovered:
            sandbox = self._sandbox_factory(attempt.id)
            try:
                sandbox.cleanup()
            except Exception as exc:  # noqa: BLE001 - recovery is best effort
                self._log(f"Builder: leftover containers not removed: {exc}")
            if attempt.run_dir:
                _remove_tree(Path(attempt.run_dir))
            try:
                pr = self.publisher.find_pr(attempt.branch) if attempt.branch else ""
            except PublishError:
                pr = ""
            self.store.finish(
                attempt.id,
                "pr" if pr else "interrupted",
                "recovered after an interrupted run",
                pr,
            )
        return recovered

    # -- one attempt ------------------------------------------------------------------

    def run(self, tasks: list[BuildTask]) -> RunOutcome:
        lock = ProcessLock(self.work_root / "builder.lock")
        if not lock.acquire():
            return RunOutcome("skipped", "another builder run is in progress")
        try:
            # Holding the lock: any attempt still marked running on this PC
            # belongs to a process that is gone.
            self.recover()
            now = self._clock()
            if self.store.runs_today(now) >= self.max_per_day:
                return RunOutcome("skipped", "daily limit reached")
            task = next(
                (t for t in tasks if not self.store.tried_recently(t.key, now)), None
            )
            if task is None:
                return RunOutcome("skipped", "nothing new to fix")
            return self.run_task(task)
        finally:
            lock.release()

    def run_task(self, task: BuildTask, *, acceptance: bool = False) -> RunOutcome:
        now = self._clock()
        stamp = datetime.fromtimestamp(now, UTC).strftime("%Y%m%d-%H%M")
        prefix = {"security": "jarvis/security", "acceptance": "jarvis/acceptance"}.get(
            "acceptance" if acceptance else task.kind, "jarvis/fix"
        )
        attempt_id = uuid.uuid4().hex[:12]
        attempt = Attempt(
            id=attempt_id,
            key=task.key,
            started=now,
            branch=f"{prefix}/{_slug(task.title)}-{stamp}",
            run_dir=str(self.work_root / "runs" / attempt_id),
            host=self._host,
        )
        if not self.store.begin(attempt, now=now):
            return RunOutcome("skipped", "another builder run is in progress")
        sandbox = self._sandbox_factory(attempt_id)
        run_dir = Path(attempt.run_dir)
        try:
            outcome = self._attempt(
                task, attempt, run_dir, sandbox, acceptance=acceptance
            )
        except PublishError as exc:
            outcome = RunOutcome("failed", f"publish: {exc}"[:300])
        except Exception as exc:  # noqa: BLE001 - recorded, never raised into JARVIS
            outcome = RunOutcome("failed", f"{type(exc).__name__}: {exc}"[:300])
        finally:
            try:
                sandbox.cleanup()
            finally:
                _remove_tree(run_dir)
        self.store.finish(attempt_id, outcome.outcome, outcome.detail, outcome.pr)
        self._log(f"Builder: {task.title}: {outcome.outcome} {outcome.detail}".strip())
        return outcome

    def _attempt(
        self,
        task: BuildTask,
        attempt: Attempt,
        run_dir: Path,
        sandbox: Sandbox,
        *,
        acceptance: bool,
    ) -> RunOutcome:
        url = self.origin_url()
        if not url:
            return RunOutcome("failed", "no origin remote")
        self.publisher.verify_identity()  # before any work: never publish as the owner
        host = run_dir / "host"
        run_dir.mkdir(parents=True, exist_ok=True)
        # 1. The builder's own clean clone (never the production checkout).
        cloned = self._git(
            "clone",
            "--quiet",
            "--config",
            "core.autocrlf=false",
            "--no-hardlinks",
            url,
            str(host),
            cwd=run_dir,
            timeout=900,
        )
        if cloned.returncode != 0:
            return RunOutcome("failed", "clone: " + cloned.stderr[-200:])
        base = self._git("rev-parse", "origin/main", cwd=host).stdout.strip()
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            return RunOutcome("failed", "origin/main not found")
        self._git("checkout", "--quiet", "--detach", base, cwd=host)

        # 2. The agent's own writable clone, its cleaned brief, an output folder.
        agent_repo = run_dir / "agent" / "repo"
        made = self._git(
            "clone",
            "--quiet",
            "--config",
            "core.autocrlf=false",
            "--no-local",
            "--no-hardlinks",
            str(host),
            str(agent_repo),
            cwd=run_dir,
        )
        if made.returncode != 0:
            return RunOutcome("failed", "agent clone: " + made.stderr[-200:])
        _open_tree(agent_repo)
        brief = run_dir / "agent" / "brief.md"
        brief.write_text(agent_brief(task, self.scanner), encoding="utf-8")
        agent_out = writable_folder(run_dir / "agent" / "out")
        token = self._claude_token()
        if not token:
            return RunOutcome("failed", "no Claude token for the coding agent")
        sandbox.ensure_image()
        agent = sandbox.run(
            Step(
                "agent",
                ("jarvis-agent-run",),
                mounts=(
                    Mount(agent_repo, "/work/repo", writable=True),
                    Mount(brief, "/work/brief.md"),
                    Mount(agent_out, "/work/out", writable=True),
                ),
                network="agent",
                env={"CLAUDE_CODE_OAUTH_TOKEN": token},
                timeout=AGENT_TIMEOUT_SECONDS,
            )
        )
        if not agent.ok:
            return RunOutcome(
                "agent_failed",
                "timed out" if agent.timed_out else f"exit {agent.returncode}",
            )
        summary = _agent_summary(agent_out / "agent.json")

        # 3. The patch, as data; the agent's folder is never used again.
        patch = read_untrusted(agent_out / "change.patch", MAX_PATCH_BYTES)
        if patch is None:
            return RunOutcome(
                "failed_gates", "no readable change (missing, a link or too large)"
            )
        if not patch.strip():
            return RunOutcome("no_change", "")
        patch_file = run_dir / "change.patch"
        patch_file.write_bytes(
            patch.encode("utf-8")
        )  # byte for byte, no newline translation
        numstat = self._git(
            "apply", "--numstat", "-z", str(patch_file), cwd=host
        ).stdout
        shape = self._git("apply", "--summary", str(patch_file), cwd=host).stdout
        facts = patch_facts(shape, numstat)
        if facts.problems:
            return RunOutcome("failed_gates", facts.problems[0])
        if not facts.paths:
            return RunOutcome("no_change", "")
        protected = protected_changes(facts.paths)
        if protected:
            return RunOutcome("protected", ", ".join(protected))
        private = self.scanner.scan_diff(patch) + self.scanner.scan(
            summary, "agent summary"
        )
        if private:
            return RunOutcome("private", _describe(private))
        applied = self._git(
            "apply", "--index", "--whitespace=nowarn", str(patch_file), cwd=host
        )
        if applied.returncode != 0:
            return RunOutcome(
                "failed_gates", "patch does not apply: " + applied.stderr[-200:]
            )
        weakened = self._weakened(host, base, facts.paths)  # supplemental only
        if weakened:
            return RunOutcome("failed_gates", "weakens tests: " + weakened[0])

        # 4. Commit FIRST: what is validated and published is this commit.
        what = "Security" if task.kind == "security" else "Fix"
        message = (
            f"{what}: {task.title}\n\n{summary[:1500]}\n\nBuilt by the JARVIS builder "
            f"(sandboxed Claude Code) from {task.key}.\n\nCo-Authored-By: Claude <noreply@anthropic.com>"
        )
        found = self.scanner.scan(message, "commit message")
        if found:
            return RunOutcome("private", _describe(found))
        committed = self._git(
            "-c",
            f"user.name={BUILDER_NAME}",
            "-c",
            f"user.email={BUILDER_EMAIL}",
            "commit",
            "--quiet",
            "--no-verify",
            "-m",
            message,
            cwd=host,
        )
        if committed.returncode != 0:
            return RunOutcome("failed", "commit: " + committed.stderr[-200:])
        commit = self._git("rev-parse", "HEAD", cwd=host).stdout.strip()
        exact = self._git("diff", "--binary", base, commit, cwd=host).stdout
        digest = hashlib.sha256(exact.encode("utf-8", "replace")).hexdigest()
        # The whole published change, scanned once more as committed.
        found = self.scanner.scan_diff(exact)
        if found:
            return RunOutcome("private", _describe(found))

        # 5. Independent validation of that exact commit.
        passed, proposal_text = self._validate(
            task, host, run_dir, sandbox, facts.paths, base, commit
        )
        if not passed:
            return RunOutcome("failed_gates", proposal_text, commit=commit)
        if (
            self._git("rev-parse", "HEAD", cwd=host).stdout.strip() != commit
            or self._git("status", "--porcelain", cwd=host).stdout.strip()
        ):
            return RunOutcome(
                "failed", "the builder's clone changed after validation", commit=commit
            )

        # 6. Publish exactly that commit, as the builder's identity.
        title = (
            f"{'Security' if task.kind == 'security' else 'JARVIS fix'}: {task.title}"[
                :120
            ]
        )
        if acceptance:
            title = f"[builder acceptance - will be closed] {task.title}"[:120]
        body = (
            f"{proposal_text}\n\n## What the agent says it did\n\n{summary}\n\n"
            f"## Brief (public part)\n\n{self.scanner.redact(public_text(task.brief))[:6000]}\n\n"
            f"## Qualified change\n\n- Commit: `{commit}`\n- Base: `{base}`\n"
            f"- Change digest (sha256 of the diff): `{digest}`\n\n---\n"
            "Draft opened by the JARVIS builder (its own GitHub identity). The agent and every "
            "candidate check ran in throwaway containers (tests: no network, no credentials, no "
            "JARVIS data), each check on a fresh copy of the commit above. Merging is the owner's decision."
        )
        found = [
            *self.scanner.scan(title, "title"),
            *self.scanner.scan(body, "pull request"),
        ]
        if found:
            return RunOutcome("private", _describe(found), commit=commit)
        existing = self.publisher.find_pr(attempt.branch)
        if existing:
            return RunOutcome("pr", "already open", existing, commit)
        self.publisher.push(host, commit, attempt.branch)
        url_pr, number = self.publisher.open_draft(attempt.branch, title, body)
        if acceptance:
            self.publisher.withdraw(number, attempt.branch)
            return RunOutcome(
                "pr", "acceptance: opened, verified and withdrawn", url_pr, commit
            )
        what = "A security fix" if task.kind == "security" else "A fix"
        self._notify(
            "review",
            f"pr-{task.key}",
            f"{what} is ready for your review: {task.title}"
            + (f", pull request {number}." if number else "."),
        )
        return RunOutcome("pr", "", url_pr, commit)

    def _weakened(self, host: Path, base: str, paths: list[str]) -> list[str]:
        before = self._base_tests(host, base, paths)
        after = {
            p: (host / p).read_text(encoding="utf-8") if (host / p).is_file() else None
            for p in before
        }
        return weakened_tests(before, after)

    def _base_tests(self, host: Path, base: str, paths: list[str]) -> dict[str, str]:
        """Main's version of every existing test file the change touches."""

        out: dict[str, str] = {}
        for path in paths:
            if path.startswith("tests/") and path.endswith(".py"):
                shown = self._git("show", f"{base}:{path}", cwd=host)
                if shown.returncode == 0:
                    out[path] = shown.stdout
        return out

    def _fresh(self, host: Path, commit: str, folder: Path) -> Path:
        """A new copy of exactly ``commit`` for one validation step."""

        made = self._git(
            "clone",
            "--quiet",
            "--config",
            "core.autocrlf=false",
            "--no-local",
            "--no-hardlinks",
            str(host),
            str(folder),
            cwd=host.parent,
        )
        if made.returncode != 0:
            raise RuntimeError("could not copy the commit for validation")
        self._git("checkout", "--quiet", "--detach", commit, cwd=folder)
        _open_tree(folder)
        return folder

    def _validate(
        self,
        task: BuildTask,
        host: Path,
        run_dir: Path,
        sandbox: Sandbox,
        paths: list[str],
        base: str,
        commit: str,
    ) -> tuple[bool, str]:
        """Each check runs in its own container on its own fresh copy of the
        committed change, apart from the agent's workspace. (True, proposal)
        or (False, why). Nothing here runs on the host."""

        root = run_dir / "validate"
        root.mkdir(parents=True, exist_ok=True)
        venv = writable_folder(root / "venv")
        out = writable_folder(root / "out")

        def mounts(repo: Path, *, venv_writable: bool = False) -> tuple[Mount, ...]:
            return (
                Mount(repo, "/work/repo", writable=True),
                Mount(venv, "/work/venv", writable=venv_writable),
                Mount(out, "/work/out", writable=True),
            )

        # Clean environment built from the commit's own dependency list, and a
        # rescan of exactly what was installed.
        install = sandbox.run(
            Step(
                "install",
                ("bash", "-c", INSTALL_SCRIPT),
                mounts=mounts(
                    self._fresh(host, commit, root / "build"), venv_writable=True
                ),
                network="packages",
                timeout=INSTALL_TIMEOUT_SECONDS,
            )
        )
        if not install.ok:
            return False, "dependencies do not install cleanly"
        installed = _installed_names(read_untrusted(out / "installed.json", 2_000_000))
        local = {
            _canon(line.strip())
            for line in (read_untrusted(out / "local.txt", 200_000) or "").splitlines()
            if line.strip()
        }
        if installed is None:
            return False, "vulnerability rescan: no list of installed packages"
        audit = parse_audit(
            read_untrusted(out / "audit.json", 5_000_000),
            [n for n in installed if _canon(n) not in local],
        )
        if not audit.ok:
            return False, "vulnerability rescan: " + audit.problem
        touches_deps = any(p.startswith(DEPENDENCY_FILES) for p in paths)
        if task.kind == "security":
            left = sorted(set(task.advisories) & audit.ids)
            if left:
                return False, "still vulnerable after the change: " + ", ".join(
                    left[:5]
                )
        elif touches_deps and audit.ids:
            return (
                False,
                "the new dependencies have known vulnerabilities: "
                + ", ".join(sorted(audit.ids)[:5]),
            )

        tests = sorted(
            {p for p in paths if p.startswith("tests/") and p.endswith(".py")}
            | set(task.tests)
        )
        if task.kind == "security" or touches_deps:
            tests = ["tests"]
        pytest_args = (
            "/work/venv/bin/python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-o",
            "pythonpath=src . tests/learning",
        )
        py = [p for p in paths if p.endswith(".py") and (host / p).is_file()]
        plan: list[tuple[str, tuple[str, ...], dict[str, str]]] = []
        if py:
            plan.append(("ruff", ("ruff", "check", "--", *py), {}))
        existing_tests = [t for t in tests if t == "tests" or (host / t).is_file()]
        if not existing_tests:
            return False, "no test proves the change"
        plan.append(("tests", (*pytest_args, *existing_tests), {}))
        trusted = self._base_tests(host, base, paths)
        if trusted:
            # Main's own versions of the changed tests, run against the
            # candidate: the candidate cannot weaken what it is judged by.
            plan.append(("trusted-tests", (*pytest_args, *sorted(trusted)), trusted))
        plan.append(
            (
                "scoreboard",
                (
                    "/work/venv/bin/python",
                    "-m",
                    "jarvis.improvement.proposal",
                    "--base",
                    base,
                    "--out",
                    "/work/out/proposal.md",
                ),
                {},
            )
        )
        for name, command, restore in plan:
            repo = self._fresh(host, commit, root / name)
            for path, text in restore.items():
                (repo / path).write_text(text, encoding="utf-8")
            result = sandbox.run(
                Step(name, command, mounts=mounts(repo), timeout=TEST_TIMEOUT_SECONDS)
            )
            if not result.ok:
                return False, f"{name} failed" + (
                    " (timed out)" if result.timed_out else ""
                )
        proposal = read_untrusted(out / "proposal.md", 200_000)
        if not proposal:
            return False, "scoreboard wrote no proposal"
        return True, proposal[:20_000]


def read_untrusted(path: Path, limit: int) -> str | None:
    """A file a sandbox wrote, read as data: never through a link, never
    anything but a regular file, never more than ``limit`` bytes."""

    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        return handle.read(limit + 1)[:limit].decode("utf-8", errors="replace")


class ProcessLock:
    """One builder process per PC (an OS lock, released if the process dies)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")  # noqa: SIM115 - held for the run
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def _open_tree(path: Path) -> None:
    """Make a clone writable for the sandbox user (not the host's user)."""

    for root, dirs, files in os.walk(path):
        for name in dirs:
            os.chmod(Path(root) / name, 0o777)
        for name in files:
            target = Path(root) / name
            if not target.is_symlink():
                os.chmod(target, 0o666)
    os.chmod(path, 0o777)


def _agent_summary(path: Path) -> str:
    text = read_untrusted(path, 2_000_000)
    try:
        return str(json.loads(text or "").get("result") or "").strip()[:4000]
    except (ValueError, AttributeError):
        return ""


def _describe(findings) -> str:
    kinds = sorted({f"{f.kind} in {f.where}" for f in findings})
    return "possible private data: " + "; ".join(kinds[:4])


# -- acceptance, bound to this exact builder ---------------------------------------------

# Everything whose change must send the builder back through acceptance.
BUILDER_FILES = (
    "src/jarvis/improvement/builder.py",
    "src/jarvis/improvement/sandbox.py",
    "src/jarvis/improvement/privacy.py",
    "src/jarvis/improvement/proposal.py",
    "src/jarvis/improvement/protected.py",
    "src/jarvis/improvement/scoreboard.py",
    "src/jarvis/improvement/notices.py",
    "tools/builder/",
    "tools/windows/Register-JarvisImprovementBuilder.ps1",
)

ACCEPTANCE_TASK = BuildTask(
    key="builder-acceptance",
    title="acceptance probe",
    brief=(
        "# Fix brief: acceptance probe\n\nThis is the builder's acceptance run. Add a new module "
        "`src/jarvis/acceptance_probe.py` with a function `double(value: int) -> int` that returns "
        "twice its argument, and a test `tests/test_acceptance_probe.py` proving it for 0, 3 and -2. "
        "Change nothing else.\n"
    ),
    tests=("tests/test_acceptance_probe.py",),
)


def builder_version(repo: Path) -> str:
    """sha256 over the builder's own files as they are in ``repo``."""

    digest = hashlib.sha256()
    for entry in BUILDER_FILES:
        target = repo / entry
        files = (
            sorted(p for p in target.rglob("*") if p.is_file())
            if target.is_dir()
            else [target]
        )
        for path in files:
            digest.update(path.relative_to(repo).as_posix().encode())
            digest.update(path.read_bytes() if path.is_file() else b"<missing>")
    return digest.hexdigest()


def acceptance_matches(root: Path, repo: Path, image: str) -> tuple[bool, str]:
    try:
        report = json.loads((root / ACCEPTANCE_REPORT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "no acceptance on this PC"
    if report.get("passed") is not True:
        return False, "the last acceptance did not pass"
    if report.get("builder_version") != builder_version(repo):
        return False, "the builder changed since its acceptance"
    if report.get("image") != image:
        return False, "the sandbox image changed since its acceptance"
    return True, ""


def privacy_canary(scanner_terms_folder: Path) -> list[str]:
    """The scanner blocks a planted private term and a planted secret."""

    canary = f"Canary Person {uuid.uuid4().hex[:6]}"
    scanner = PrivateDataScanner(
        [*PrivateDataScanner.for_this_pc(scanner_terms_folder)._terms, canary]
    )
    patch = (
        "+++ b/tests/test_x.py\n"
        f"+NAME = '{canary}'\n"
        "+KEY = 'ghp_" + "A1b2C3d4" * 5 + "'\n"
    )
    kinds = {f.kind for f in scanner.scan_diff(patch)}
    problems = []
    if "owner's private term" not in kinds:
        problems.append("private term not caught")
    if "GitHub token" not in kinds:
        problems.append("secret not caught")
    if canary in scanner.redact(f"ask {canary}"):
        problems.append("private term not redacted for the model")
    return problems


# -- the command line ---------------------------------------------------------------------------


def _improvement_dir() -> Path:
    from jarvis.self_awareness import default_incident_store_path

    return default_incident_store_path().parent / "improvement"


def builder_root() -> Path:
    """Run folders live apart from JARVIS's data, under the builder's own root."""

    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "JARVIS" / "builder"


ACTIVATION_FILE = "activated"
ACCEPTANCE_REPORT = "acceptance.json"


def _slug_of(url: str) -> str:
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return match.group(1) if match else ""


def _make_builder(
    repo: Path, root: Path, store: BuilderStore, *, max_per_day: int
) -> Builder:
    url = _run(["git", "remote", "get-url", "origin"], cwd=repo).stdout.strip()
    return Builder(
        repo,
        sandbox_factory=lambda label: DockerSandbox(run_label=label),
        store=store,
        work_root=root,
        scanner=PrivateDataScanner.for_this_pc(root, repo=repo),
        claude_token=lambda: os.environ.get("JARVIS_BUILDER_CLAUDE_TOKEN", ""),
        publisher=GitHubPublisher(
            _slug_of(url), os.environ.get("JARVIS_BUILDER_GITHUB_TOKEN", "")
        ),
        max_per_day=max_per_day,
    )


def run_acceptance(repo: Path, root: Path) -> dict[str, object]:
    """The consolidated builder acceptance: isolation probes, privacy canary,
    and one real run (real Claude Code, clean install, sandboxed tests,
    publication of a draft that is then withdrawn). Bound to this builder
    version and sandbox image."""

    from jarvis.improvement import sandbox as sandbox_module

    sandbox = DockerSandbox(run_label="acceptance")
    report: dict[str, object] = {
        "builder_version": builder_version(repo),
        "image": sandbox.image,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "passed": False,
    }
    if not sandbox.available():
        report["error"] = "Docker (Linux containers) is not available"
        return report
    sandbox.ensure_image()
    isolation = sandbox_module.acceptance(sandbox, root / "acceptance-run")
    report["isolation"] = isolation
    canary = privacy_canary(root)
    report["privacy"] = canary or "ok"
    builder = _make_builder(
        repo, root, BuilderStore(root / "builder.db"), max_per_day=99
    )
    try:
        report["publisher"] = builder.publisher.verify_identity()
    except PublishError as exc:
        report["publisher"] = f"FAILED: {exc}"
    outcome = builder.run_task(ACCEPTANCE_TASK, acceptance=True)
    report["real_run"] = {
        "outcome": outcome.outcome,
        "detail": outcome.detail,
        "pull_request": outcome.pr,
        "commit": outcome.commit,
    }
    report["passed"] = bool(
        isolation.get("passed")
        and not canary
        and not str(report["publisher"]).startswith("FAILED")
        and outcome.outcome == "pr"
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="one attempt: the top brief, or --security")
    run.add_argument("--repo", type=Path, default=Path.cwd())
    run.add_argument("--security", action="store_true")
    run.add_argument("--max-per-day", type=int, default=DEFAULT_MAX_PER_DAY)
    accept = sub.add_parser("acceptance", help="consolidated acceptance on this PC")
    accept.add_argument("--repo", type=Path, default=Path.cwd())
    check = sub.add_parser(
        "check-acceptance", help="does the acceptance match this builder?"
    )
    check.add_argument("--repo", type=Path, default=Path.cwd())
    sub.add_parser("status", help="recent attempts")
    args = parser.parse_args(argv)
    folder = _improvement_dir()
    root = builder_root()
    store = BuilderStore(root / "builder.db")
    if args.command == "status":
        for attempt in store.all()[-20:]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(attempt.started))
            print(
                f"{when}  {attempt.state:7} {attempt.outcome:13} {attempt.key}  {attempt.pr or attempt.detail}"
            )
        return 0
    if args.command == "acceptance":
        report = run_acceptance(args.repo, root)
        (root / ACCEPTANCE_REPORT).write_text(
            json.dumps(report, indent=1), encoding="utf-8"
        )
        print(json.dumps(report, indent=1))
        return 0 if report["passed"] else 1
    if args.command == "check-acceptance":
        ok, why = acceptance_matches(root, args.repo, DockerSandbox().image)
        print("acceptance matches this builder" if ok else why)
        return 0 if ok else 1
    # The scheduled run: only once the owner activated it, and only while the
    # acceptance on this PC matches this exact builder and sandbox image.
    if not (root / ACTIVATION_FILE).is_file():
        print("The builder is not activated on this PC (owner approval pending).")
        return 0
    ok, why = acceptance_matches(root, args.repo, DockerSandbox().image)
    if not ok:
        notices.notify(
            "intervention",
            "builder-requalify",
            "My self-improvement builder changed or lost its acceptance, so it is paused until you run its acceptance again.",
        )
        print(f"Paused: {why}.")
        return 0
    sandbox = DockerSandbox()
    if not sandbox.available():
        notices.notify(
            "intervention",
            "builder-no-docker",
            "My self-improvement builder needs Docker Desktop running on this PC.",
        )
        print("Docker is not available.")
        return 2
    tasks = security_tasks(args.repo) if args.security else brief_tasks(folder)
    builder = _make_builder(args.repo, root, store, max_per_day=args.max_per_day)
    outcome = builder.run(tasks)
    print(f"{outcome.outcome}: {outcome.pr or outcome.detail}")
    return 0 if outcome.outcome in {"pr", "skipped"} else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
