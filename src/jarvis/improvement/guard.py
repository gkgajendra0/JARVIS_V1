"""The supervisor's side of the watch: check, record, roll back, tell.

Called by ``jarvis.dev_supervisor`` around starting JARVIS (git checkout
mode). Every method is best-effort: a failure here is printed and never
stops JARVIS from starting.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from jarvis.improvement import notices
from jarvis.improvement.deployments import Deployments, default_deployments_path

SCOREBOARD_TIMEOUT_SECONDS = 180


def scoreboard_ok(root: Path) -> bool | None:
    """True/False from ``scoreboard --check`` on this checkout; None if unknown."""

    try:
        result = subprocess.run(
            [sys.executable, "-m", "jarvis.improvement.scoreboard", "--check"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=SCOREBOARD_TIMEOUT_SECONDS,
            env={**os.environ, "PYTHONPATH": str(root / "src")},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return True
    if (
        result.returncode == 1
        and "regress" in (result.stdout + result.stderr).casefold()
    ):
        return False
    return None


class ProductionGuard:
    def __init__(
        self,
        repo,
        root: Path,
        *,
        deployments: Deployments | None = None,
        scoreboard=scoreboard_ok,
        notify=notices.notify,
        log=print,
    ) -> None:
        self._repo = repo
        self._root = root
        self.deployments = deployments or Deployments(default_deployments_path())
        self._scoreboard = scoreboard
        self._notify = notify
        self._log = log
        self.sha = ""

    def _act(self, decision, sha: str) -> str:
        """Carry out a decision; return the commit rolled back to, or ''."""

        if decision.notice:
            self._notify(
                "critical", f"version-{sha[:12]}-{decision.reason}", decision.notice
            )
            self._log(f"Watch: {decision.notice}")
        if not decision.rollback_to:
            return ""
        if not self._repo.is_clean():
            text = (
                f"Version {sha[:7]} had a critical problem ({decision.reason}), but the "
                "JARVIS folder has uncommitted changes, so I did not roll it back."
            )
            self._notify("critical", f"version-{sha[:12]}-dirty", text)
            self._log(f"Watch: {text}")
            return ""
        target = decision.rollback_to
        try:
            self._repo.reset_hard(target)
        except subprocess.CalledProcessError as exc:
            self._notify(
                "critical",
                f"version-{sha[:12]}-rollback-failed",
                f"Version {sha[:7]} had a critical problem and rolling back failed. "
                "Please check JARVIS.",
            )
            self._log(f"Watch: rollback to {target[:10]} failed: {exc}")
            return ""
        self.deployments.rolled_back(sha, decision.reason)
        self.sha = target
        reason = {
            "scoreboard": "failed its own safety and quality checks on this PC",
            "failed_starts": "kept failing to start",
            "crash_loop": "kept crashing",
        }.get(decision.reason, decision.reason)
        text = (
            f"The new version {sha[:7]} {reason}, so I rolled JARVIS back to the "
            f"previous version {target[:7]}. Nothing else was changed. The new "
            "version stays rolled back until you update again."
        )
        self._notify("critical", f"version-{sha[:12]}-rolled-back", text)
        self._log(
            f"Watch: rolled back {sha[:10]} -> {target[:10]} ({decision.reason})."
        )
        return target

    def before_start(self) -> str:
        try:
            sha = self._repo.local_sha()
            version = self.deployments.starting(sha)
            self.sha = sha
            ok = None
            if self.deployments.observing(sha) and not version.scoreboard_checked:
                ok = self._scoreboard(self._root)
                if ok is not None:
                    version.scoreboard_checked = True
                    self.deployments.save()
            return self._act(self.deployments.decide(sha, scoreboard_ok=ok), sha)
        except Exception as exc:  # noqa: BLE001 - never block a start
            self._log(f"Watch unavailable: {type(exc).__name__}: {exc}")
            return ""

    def started(self) -> None:
        try:
            if self.sha:
                self.deployments.started(self.sha)
        except Exception as exc:  # noqa: BLE001
            self._log(f"Watch unavailable: {type(exc).__name__}: {exc}")

    def start_failed(self) -> None:
        try:
            if self.sha:
                self.deployments.start_failed(self.sha)
        except Exception as exc:  # noqa: BLE001
            self._log(f"Watch unavailable: {type(exc).__name__}: {exc}")

    def exited(self) -> str:
        """JARVIS exited unexpectedly; returns the commit rolled back to, or ''."""

        try:
            if not self.sha:
                return ""
            self.deployments.exited(self.sha)
            return self._act(self.deployments.decide(self.sha), self.sha)
        except Exception as exc:  # noqa: BLE001
            self._log(f"Watch unavailable: {type(exc).__name__}: {exc}")
            return ""

    def refresh_watch(self, incidents, out_dir: Path, log_path: Path | None) -> str:
        """Write watch.md for the current version; one notice if it ended worse."""

        try:
            version = self.deployments.version(self.sha) if self.sha else None
            if version is None:
                return ""
            from jarvis.improvement.watch import evaluate

            report = evaluate(version, incidents, log_path, now=time.time())
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "watch.md").write_text(report.markdown(), encoding="utf-8")
            if report.complete and report.worse and not version.watch_notified:
                self._notify(
                    "intervention",
                    f"version-{self.sha[:12]}-watch",
                    f"Version {self.sha[:7]} finished its three-day watch worse than "
                    f"before: {'; '.join(report.findings[:2])}. Please have a look.",
                )
                version.watch_notified = True
                self.deployments.save()
            state = "worse" if report.worse else "no worse"
            return f"Watch: version {self.sha[:10]}, {report.elapsed / 3600:.0f} h watched, {state}."
        except Exception as exc:  # noqa: BLE001
            return f"Watch report unavailable: {type(exc).__name__}: {exc}"
