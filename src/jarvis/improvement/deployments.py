"""Production versions: 3-day observation and objective automatic rollback.

Owner decisions 25 Dec 2026:
- observe every production merge for three days (regressions, performance,
  reliability, recurring failures);
- roll back automatically only for an objectively verified critical
  regression, with safeguards, and tell the owner.

A version is the git commit the supervisor starts. When it differs from the
last one recorded, a new observation starts and the previous commit becomes
the rollback target. The critical regressions that roll back by themselves:

1. ``scoreboard``: the new version fails ``scoreboard --check`` on this PC
   (deterministic: the same code gives the same answer every time);
2. ``failed_starts``: it failed to start 3 times;
3. ``crash_loop``: it exited unexpectedly 3 times within 30 minutes.

Safeguards: only during the version's observation window; only to the
version that ran before it, and only if that one started successfully at
least once; at most one automatic rollback per version (a rolled-back
version started again by the owner is never rolled back twice, only
reported); never with uncommitted local changes. Everything else seen in
the window (more failures, slower turns) is reported, never acted on.

State is ``deployments.json`` next to the improvement report.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

OBSERVATION_SECONDS = 3 * 86_400
CRASH_LOOP_EXITS = 3
CRASH_LOOP_WINDOW_SECONDS = 30 * 60
FAILED_STARTS = 3


@dataclass(slots=True)
class Version:
    sha: str
    first_seen: float
    previous: str = ""
    good_starts: int = 0
    failed_starts: int = 0
    exits: list[float] = field(default_factory=list)
    status: str = "observing"  # observing, good, rolled_back
    rollback_reason: str = ""
    scoreboard_checked: bool = False
    watch_notified: bool = False


@dataclass(slots=True)
class Decision:
    rollback_to: str = ""
    reason: str = ""
    notice: str = ""  # something the owner must hear (critical), if any


class Deployments:
    def __init__(self, path: Path, *, clock=time.time) -> None:
        self._path = path
        self._clock = clock
        self.current = ""
        self.versions: dict[str, Version] = {}
        self._load()

    # -- state -------------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.current = str(data.get("current") or "")
        for row in data.get("versions") or ():
            try:
                version = Version(**row)
            except TypeError:
                continue
            self.versions[version.sha] = version

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        recent = sorted(self.versions.values(), key=lambda v: v.first_seen)[-30:]
        tmp.write_text(
            json.dumps(
                {"current": self.current, "versions": [asdict(v) for v in recent]},
                indent=1,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, self._path)

    def version(self, sha: str) -> Version | None:
        return self.versions.get(sha)

    def observing(self, sha: str) -> bool:
        version = self.versions.get(sha)
        if version is None or version.status != "observing":
            return False
        return self._clock() - version.first_seen < OBSERVATION_SECONDS

    # -- events --------------------------------------------------------------

    def starting(self, sha: str) -> Version:
        """The supervisor is about to start ``sha``."""

        version = self.versions.get(sha)
        if version is None:
            previous = self.current if self.current != sha else ""
            version = Version(sha=sha, first_seen=self._clock(), previous=previous)
            self.versions[sha] = version
        self.current = sha
        self._settle(version)
        self.save()
        return version

    def _settle(self, version: Version) -> None:
        if (
            version.status == "observing"
            and self._clock() - version.first_seen >= OBSERVATION_SECONDS
        ):
            version.status = "good"

    def started(self, sha: str) -> None:
        version = self.versions.get(sha)
        if version is not None:
            version.good_starts += 1
            self.save()

    def start_failed(self, sha: str) -> None:
        version = self.versions.get(sha)
        if version is not None:
            version.failed_starts += 1
            self.save()

    def exited(self, sha: str) -> None:
        version = self.versions.get(sha)
        if version is not None:
            now = self._clock()
            version.exits = [t for t in version.exits if now - t < 86_400] + [now]
            self.save()

    # -- decisions -------------------------------------------------------------

    def _rollback_target(self, version: Version) -> str:
        previous = self.versions.get(version.previous)
        if previous is None or previous.good_starts < 1:
            return ""
        if previous.status == "rolled_back":
            return ""
        return previous.sha

    def decide(self, sha: str, *, scoreboard_ok: bool | None = None) -> Decision:
        """Whether ``sha`` must be rolled back now, and why."""

        version = self.versions.get(sha)
        if version is None:
            return Decision()
        reason = ""
        if scoreboard_ok is False:
            reason = "scoreboard"
        elif version.failed_starts >= FAILED_STARTS:
            reason = "failed_starts"
        else:
            now = self._clock()
            recent = [t for t in version.exits if now - t < CRASH_LOOP_WINDOW_SECONDS]
            if len(recent) >= CRASH_LOOP_EXITS:
                reason = "crash_loop"
        if not reason:
            return Decision()
        words = {
            "scoreboard": "fails its own safety and quality checks on this PC",
            "failed_starts": f"failed to start {version.failed_starts} times",
            "crash_loop": f"crashed {CRASH_LOOP_EXITS} times within 30 minutes",
        }[reason]
        short = sha[:7]
        if version.status == "rolled_back":
            return Decision(
                reason=reason,
                notice=(
                    f"Version {short} {words}. I rolled it back once already, so I "
                    "did not do it again. Please check it."
                ),
            )
        if not self.observing(sha):
            return Decision(
                reason=reason,
                notice=f"Version {short} {words}. It is past its watch period, so "
                "I did not roll it back. Please check it.",
            )
        target = self._rollback_target(version)
        if not target:
            return Decision(
                reason=reason,
                notice=f"Version {short} {words}, and there is no earlier working "
                "version to go back to. Please check it.",
            )
        return Decision(rollback_to=target, reason=reason)

    def rolled_back(self, sha: str, reason: str) -> None:
        version = self.versions.get(sha)
        if version is not None:
            version.status = "rolled_back"
            version.rollback_reason = reason
        target = version.previous if version is not None else ""
        if target:
            self.current = target
        self.save()


def default_deployments_path() -> Path:
    from jarvis.self_awareness import default_incident_store_path

    return default_incident_store_path().parent / "improvement" / "deployments.json"
