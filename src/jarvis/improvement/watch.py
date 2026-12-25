"""The three-day watch after a new version: is it worse than the one before?

Owner decision 25 Dec 2026: observe every production merge for three days
for regressions, performance, reliability and recurring failures. This
module only measures and reports; objective critical regressions are rolled
back by ``deployments`` (scoreboard, failed starts, crash loop), everything
here is information.

Compared: the version's time so far against the seven days before it.

- reliability: failure signals and incidents per day, unexpected exits;
- recurring failures: a problem seen 3+ times since the version that was not
  seen before it;
- performance: median spoken-turn latency (``Perf stages | scope=voice_turn``)
  and event-loop stalls per hour, read from the local structured log.

The report is ``watch.md`` next to the improvement report. When a version's
window ends worse than before, the owner gets one notice; otherwise none.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from jarvis.improvement.deployments import OBSERVATION_SECONDS, Version

BEFORE_SECONDS = 7 * 86_400
_TOTAL_MS = re.compile(r"scope=voice_turn\b.*?\btotal_ms=([0-9.]+)")
_STALL = re.compile(r"^Event loop stall\b")
_MAX_LINES = 400_000


@dataclass(slots=True)
class Window:
    seconds: float
    failures: int = 0
    problems: Counter = field(default_factory=Counter)
    turn_ms: list[float] = field(default_factory=list)
    stalls: int = 0

    @property
    def days(self) -> float:
        return max(self.seconds / 86_400, 1 / 24)

    @property
    def hours(self) -> float:
        return max(self.seconds / 3_600, 1.0)

    @property
    def p50(self) -> float | None:
        return statistics.median(self.turn_ms) if len(self.turn_ms) >= 10 else None


@dataclass(slots=True)
class WatchReport:
    sha: str
    elapsed: float
    before: Window
    after: Window
    findings: list[str]

    @property
    def worse(self) -> bool:
        return bool(self.findings)

    @property
    def complete(self) -> bool:
        return self.elapsed >= OBSERVATION_SECONDS

    def markdown(self) -> str:
        b, a = self.before, self.after

        def p50(w: Window) -> str:
            return f"{w.p50:.0f} ms" if w.p50 is not None else "not enough turns"

        lines = [
            f"# Watch: version {self.sha[:10]}",
            "",
            (
                f"Watched {self.elapsed / 3600:.1f} h of "
                f"{OBSERVATION_SECONDS / 3600:.0f} h; compared with the 7 days before it."
            ),
            "",
            "| Measure | Before | Since |",
            "| --- | --- | --- |",
            f"| Failures per day | {b.failures / b.days:.1f} | {a.failures / a.days:.1f} |",
            f"| Spoken-turn latency, median | {p50(b)} | {p50(a)} |",
            f"| Event-loop stalls per hour | {b.stalls / b.hours:.2f} | {a.stalls / a.hours:.2f} |",
            "",
            "Findings: "
            + (
                "; ".join(self.findings)
                if self.findings
                else "none, no worse than before"
            ),
        ]
        return "\n".join(lines) + "\n"


def _incident_times(incident) -> Iterable[float]:
    from jarvis.improvement.report import _occurrences

    return _occurrences(incident)


def add_incidents(
    before: Window, after: Window, incidents, start: float, now: float
) -> None:
    for incident in incidents:
        for at in _incident_times(incident):
            if start - BEFORE_SECONDS <= at < start:
                before.failures += 1
                before.problems[incident.title] += 1
            elif start <= at <= now:
                after.failures += 1
                after.problems[incident.title] += 1


def _log_files(path: Path) -> list[Path]:
    return sorted(
        (p for p in path.parent.glob(path.name + "*") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
    )


def add_logs(
    before: Window, after: Window, log_path: Path, start: float, now: float
) -> None:
    from jarvis.observability.evidence_query import _timestamp_epoch

    seen = 0
    for path in _log_files(log_path):
        try:
            handle = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                seen += 1
                if seen > _MAX_LINES:
                    return
                if "voice_turn" not in line and "Event loop stall" not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                at = _timestamp_epoch(record.get("timestamp"))
                if at is None:
                    continue
                window = (
                    before
                    if start - BEFORE_SECONDS <= at < start
                    else after
                    if start <= at <= now
                    else None
                )
                if window is None:
                    continue
                event = str(record.get("event") or "")
                match = _TOTAL_MS.search(event)
                if match:
                    window.turn_ms.append(float(match.group(1)))
                elif _STALL.search(event):
                    window.stalls += 1


def findings(before: Window, after: Window, version: Version) -> list[str]:
    out = []
    before_rate = before.failures / before.days
    after_rate = after.failures / after.days
    if after.failures >= 5 and after_rate >= 2 * max(before_rate, 0.5):
        out.append(f"failures went from {before_rate:.1f} to {after_rate:.1f} a day")
    for title, count in after.problems.items():
        if count >= 3 and not before.problems.get(title):
            out.append(f"new recurring problem: {title} ({count} times)")
    if (
        before.p50 is not None
        and after.p50 is not None
        and after.p50 >= before.p50 * 1.3
        and after.p50 - before.p50 >= 300
    ):
        out.append(
            f"spoken replies got slower: median {before.p50:.0f} ms to {after.p50:.0f} ms"
        )
    before_stalls = before.stalls / before.hours
    after_stalls = after.stalls / after.hours
    if (
        after_stalls >= 2 * max(before_stalls, 0.5)
        and after_stalls - before_stalls >= 3
    ):
        out.append(
            f"event-loop stalls went from {before_stalls:.1f} to {after_stalls:.1f} an hour"
        )
    recent_exits = len(version.exits)
    if recent_exits >= 2:
        out.append(f"JARVIS exited unexpectedly {recent_exits} times")
    return out


def evaluate(
    version: Version, incidents, log_path: Path | None, *, now: float | None = None
) -> WatchReport:
    now = time.time() if now is None else now
    start = version.first_seen
    elapsed = max(0.0, now - start)
    before = Window(seconds=BEFORE_SECONDS)
    after = Window(seconds=max(elapsed, 3_600.0))
    add_incidents(before, after, incidents, start, now)
    if log_path is not None:
        add_logs(before, after, log_path, start, now)
    return WatchReport(
        version.sha, elapsed, before, after, findings(before, after, version)
    )
