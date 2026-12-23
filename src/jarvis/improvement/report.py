"""What broke, how often: the owner-facing improvement report.

Reads the engineering incident store and ranks problems by how often they
happened in a window. A problem seen three or more times in the window, or
any error-severity problem, is an improvement candidate: the input the later
self-fix and self-upgrade stages work from.

    python -m jarvis.improvement.report [--days 7] [--store PATH]
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path

from jarvis.incidents import IncidentRecord, IncidentSeverity, SqliteIncidentStore

CANDIDATE_MIN_OCCURRENCES = 3


@dataclass(frozen=True, slots=True)
class ProblemLine:
    title: str
    components: tuple[str, ...]
    status: str
    severity: str
    in_window: int
    total: int
    last_seen_epoch: float
    candidate: bool


def _occurrences(incident: IncidentRecord) -> list[float]:
    """Times the problem happened (recoveries are not occurrences)."""

    times = [
        evidence.occurred_at_epoch
        for evidence in incident.evidence
        if not evidence.reference.endswith(":recovered")
    ]
    return times or [incident.created_at_epoch]


def build_report(
    incidents: tuple[IncidentRecord, ...] | list[IncidentRecord],
    *,
    now_epoch: float,
    days: float = 7.0,
) -> list[ProblemLine]:
    since = now_epoch - days * 86_400
    merged: dict[tuple[str, tuple[str, ...]], ProblemLine] = {}
    for incident in incidents:
        times = _occurrences(incident)
        in_window = sum(1 for at in times if at >= since)
        key = (incident.title, incident.affected_components)
        previous = merged.get(key)
        line = ProblemLine(
            title=incident.title,
            components=incident.affected_components,
            status=incident.status.value,
            severity=incident.severity.value,
            in_window=in_window + (previous.in_window if previous else 0),
            total=len(times) + (previous.total if previous else 0),
            last_seen_epoch=max(
                [*times, previous.last_seen_epoch if previous else 0.0]
            ),
            candidate=False,
        )
        merged[key] = line
    lines = []
    for line in merged.values():
        if line.in_window == 0:
            continue
        candidate = line.in_window >= CANDIDATE_MIN_OCCURRENCES or (
            line.severity in {IncidentSeverity.ERROR.value, "critical"}
        )
        lines.append(ProblemLine(**{**_as_dict(line), "candidate": candidate}))
    lines.sort(
        key=lambda item: (-item.candidate, -item.in_window, -item.last_seen_epoch)
    )
    return lines


def _as_dict(line: ProblemLine) -> dict:
    return {name: getattr(line, name) for name in ProblemLine.__slots__}


def render_markdown(lines: list[ProblemLine], *, days: float, now_epoch: float) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now_epoch))
    if not lines:
        return f"JARVIS improvement report, last {days:g} days ({stamp}): no problems recorded."
    candidates = sum(1 for line in lines if line.candidate)
    out = [
        f"JARVIS improvement report, last {days:g} days ({stamp})",
        f"{len(lines)} problems, {candidates} improvement candidates.",
        "",
        "| Candidate | Problem | Times (window) | Times (all) | Status | Last seen |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for line in lines:
        seen = time.strftime("%d %b %H:%M", time.localtime(line.last_seen_epoch))
        out.append(
            f"| {'yes' if line.candidate else ''} | {line.title} | {line.in_window} "
            f"| {line.total} | {line.status} | {seen} |"
        )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    from jarvis.self_awareness import default_incident_store_path

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=float, default=7.0)
    parser.add_argument("--store", type=Path, default=None)
    args = parser.parse_args(argv)
    path = args.store or default_incident_store_path()
    if not path.exists():
        print(f"No incident store at {path}.")
        return 0
    store = SqliteIncidentStore(path)
    try:
        incidents = store.list_recent(limit=500)
    finally:
        store.close()
    now = time.time()
    print(
        render_markdown(
            build_report(incidents, now_epoch=now, days=args.days),
            days=args.days,
            now_epoch=now,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
