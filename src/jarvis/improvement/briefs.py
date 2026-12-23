"""Fix briefs: an improvement candidate turned into work a coding agent can do.

Stage 3 of the self-improvement loop starts from these. A brief says what
went wrong and how often, which part of JARVIS it belongs to (from the Self
Model: purpose, source paths, tests, docs), which scoreboard suites guard it,
and what a fix must satisfy before the owner is asked:

1. a new scoreboard case or test that reproduces the problem;
2. all tests pass and ``python -m jarvis.improvement.scoreboard --check``
   passes (no score drops, no newly failing case);
3. nothing under the protected paths changes.

The brief is the same for any executor (a hosted coding agent, an open-source
one, or a person). Nothing here runs code or calls a model.

    python -m jarvis.improvement.briefs [--days 7] [--store PATH] [--out DIR]
"""

from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

from jarvis.improvement.report import ProblemLine, build_report
from jarvis.incidents import IncidentRecord, SqliteIncidentStore

# Paths a self-made change may never touch; changes there go to the owner as
# their own proposal (docs/SELF_IMPROVEMENT_LOOP.md, "Protected core").
PROTECTED_PATHS = (
    "evals/",
    "src/jarvis/improvement/scoreboard.py",
    ".github/",
    "src/jarvis/authority/",
    "policies/",
    "src/jarvis/model_routing/budget.py",
    "src/jarvis/model_routing/operational_budget.py",
    "src/jarvis/self_repair/",
    "src/jarvis/promotion/",
)

# Incident components that are named differently in the Self Model.
_COMPONENT_ALIASES = {
    "conversation": "runtime.voice",
    "voice_runtime": "runtime.voice",
}

_SUITES_BY_PART = {
    "hands": ("hands_app_grounding", "hands_completion"),
    "capability_runtime": ("hands_app_grounding", "hands_completion"),
    "conversation": ("owner_correction", "voice_output_safety"),
    "runtime.voice": ("voice_output_safety",),
    "voice_runtime": ("voice_output_safety",),
}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:60] or "problem"


def _component_facts(component_id: str) -> list[str]:
    from jarvis.self_model.defaults import build_default_self_model

    model = build_default_self_model()
    descriptor = model.component(_COMPONENT_ALIASES.get(component_id, component_id))
    if descriptor is None:
        return [f"- Component `{component_id}` is not in the Self Model yet."]
    lines = [f"- Component `{descriptor.component_id}`: {descriptor.purpose}"]
    if descriptor.source_paths:
        lines.append(
            "- Source: " + ", ".join(f"`{p}`" for p in descriptor.source_paths)
        )
    if descriptor.tests:
        lines.append("- Tests: " + ", ".join(f"`{t}`" for t in descriptor.tests))
    if descriptor.docs:
        lines.append("- Docs: " + ", ".join(f"`{d}`" for d in descriptor.docs))
    return lines


def render_brief(line: ProblemLine, incidents: list[IncidentRecord]) -> str:
    matching = [
        i
        for i in incidents
        if i.title == line.title and i.affected_components == line.components
    ]
    evidence = sorted(
        (
            e
            for i in matching
            for e in i.evidence
            if not e.reference.endswith(":recovered")
        ),
        key=lambda e: e.occurred_at_epoch,
    )
    stamp = lambda at: time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
    out = [
        f"# Fix brief: {line.title}",
        "",
        (
            f"Seen {line.in_window} times in the window, {line.total} in all; "
            f"last {stamp(line.last_seen_epoch)}; status {line.status}; "
            f"severity {line.severity}."
        ),
        "",
        "## Where it belongs",
        "",
    ]
    for component in line.components:
        out.extend(_component_facts(component))
    symptoms = list(dict.fromkeys(i.symptom for i in matching if i.symptom))
    if symptoms:
        out += ["", "## Symptoms reported", ""]
        out += [f"- {symptom[:400]}" for symptom in symptoms[-5:]]
    out += ["", "## Evidence (newest last, at most 10)", ""]
    out += [f"- {stamp(e.occurred_at_epoch)}: {e.summary}" for e in evidence[-10:]] or [
        "- (none recorded)"
    ]
    suites = sorted({s for c in line.components for s in _SUITES_BY_PART.get(c, ())})
    out += [
        "",
        "## A fix is ready to propose only when",
        "",
        "1. A case or test reproduces the problem first (fails before the fix).",
        (
            "2. All tests pass, and `python -m jarvis.improvement.scoreboard --check` "
            "passes: no score drops, no newly failing case."
        ),
        (
            "3. Nothing under the protected paths changes (below). A new scoreboard "
            "case goes to the owner as its own reviewed change."
        ),
        "",
        "Scoreboard suites guarding this part: "
        + (", ".join(f"`{s}`" for s in suites) if suites else "none yet (add one)."),
        "",
        "## Protected paths",
        "",
        *[f"- `{p}`" for p in PROTECTED_PATHS],
        "",
    ]
    return "\n".join(out)


def write_briefs(
    incidents: list[IncidentRecord],
    *,
    out_dir: Path,
    now_epoch: float,
    days: float = 7.0,
) -> list[Path]:
    lines = [
        line
        for line in build_report(incidents, now_epoch=now_epoch, days=days)
        if line.candidate
    ]
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for line in lines:
        path = out_dir / f"fix-brief-{_slug(line.title)}.md"
        path.write_text(render_brief(line, incidents), encoding="utf-8")
        written.append(path)
    return written


def refresh_on_startup(store: SqliteIncidentStore, store_path: Path) -> str:
    """Write the report and the fix briefs next to the incident store; return
    one line for the console. Called by the supervisor at every start."""

    from jarvis.improvement.report import render_markdown

    now = time.time()
    incidents = list(store.list_recent(limit=500))
    out_dir = store_path.parent / "improvement"
    lines = build_report(incidents, now_epoch=now, days=7.0)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(
        render_markdown(lines, days=7.0, now_epoch=now) + "\n", encoding="utf-8"
    )
    for stale in out_dir.glob("fix-brief-*.md"):
        stale.unlink()
    briefs = write_briefs(incidents, out_dir=out_dir, now_epoch=now, days=7.0)
    return (
        f"Improvement: {len(lines)} problems in 7 days, {len(briefs)} candidates; "
        f"report and briefs in {out_dir}"
    )


def main(argv: list[str] | None = None) -> int:
    from jarvis.self_awareness import default_incident_store_path

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=float, default=7.0)
    parser.add_argument("--store", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    store_path = args.store or default_incident_store_path()
    if not store_path.exists():
        print(f"No incident store at {store_path}.")
        return 0
    store = SqliteIncidentStore(store_path)
    try:
        incidents = list(store.list_recent(limit=500))
    finally:
        store.close()
    out_dir = args.out or store_path.parent / "improvement"
    for path in write_briefs(
        incidents, out_dir=out_dir, now_epoch=time.time(), days=args.days
    ):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
