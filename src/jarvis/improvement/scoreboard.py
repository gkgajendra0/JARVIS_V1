"""The scoreboard: how JARVIS knows whether a change made it better.

Each suite scores one part of JARVIS on a fixed, versioned set of cases kept
under ``evals/`` (owner-protected: see evals/README.md). Suites here are
deterministic and offline: no model calls, no owner data, no cost. A run
prints one score per suite; ``--check`` compares with ``evals/baseline.json``
and fails when any score drops, which is the gate every self-fix and
self-upgrade must pass. A score below 100% is expected: the failing cases are
the known gaps the improvement loop works on.

    python -m jarvis.improvement.scoreboard [--check] [--write-baseline]
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

EVALS_DIR = Path(__file__).resolve().parents[3] / "evals"
BASELINE = "baseline.json"


@dataclass(frozen=True, slots=True)
class SuiteResult:
    suite: str
    part: str
    passed: int
    total: int
    failures: tuple[str, ...] = field(default=())

    @property
    def score(self) -> float:
        return round(self.passed / self.total, 4) if self.total else 0.0


def _cases(name: str, evals_dir: Path) -> list[dict[str, Any]]:
    path = evals_dir / f"{name}.jsonl"
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("//"):
            rows.append(json.loads(line))
    if not rows:
        raise ValueError(f"suite {name} has no cases")
    return rows


def _score(name: str, part: str, cases, check: Callable[[dict], bool]) -> SuiteResult:
    failures = []
    for case in cases:
        try:
            ok = bool(check(case))
        except Exception:  # noqa: BLE001 - a crash is a failed case
            ok = False
        if not ok:
            failures.append(str(case["id"]))
    return SuiteResult(
        name, part, len(cases) - len(failures), len(cases), tuple(failures)
    )


# -- suites -------------------------------------------------------------------


class _Catalog:
    def __init__(self, names):
        from jarvis.hands.app_catalog import InstalledApp

        self._entries = tuple(
            InstalledApp(display_name=name, app_id=f"app.{index}", source="eval")
            for index, name in enumerate(names)
        )

    def entries(self):
        return self._entries


def _resolver(evals_dir: Path):
    from jarvis.hands.entities import AppEntityResolver

    names = json.loads((evals_dir / "app_catalog.json").read_text(encoding="utf-8"))
    return AppEntityResolver(_Catalog(names))


def hands_app_grounding(evals_dir: Path = EVALS_DIR) -> SuiteResult:
    """Which installed app an utterance names, or none."""

    resolver = _resolver(evals_dir)

    def check(case):
        best = resolver._unique_best(resolver._mentioned_apps((case["text"],)))
        found = best[0].display_name if best else None
        return found == case["expect"]

    return _score(
        "hands_app_grounding", "hands", _cases("hands_app_grounding", evals_dir), check
    )


def hands_completion(evals_dir: Path = EVALS_DIR) -> SuiteResult:
    """Whether executed steps prove the request was done."""

    from jarvis.voice.goal_completion import ExecutedStep, assess, build_ledger

    resolver = _resolver(evals_dir)

    def check(case):
        ledger = build_ledger(
            case["goal"],
            case["requirements"],
            candidate_operations=frozenset(
                r["operation"] for r in case["requirements"]
            ),
            resolver=resolver,
        )
        steps = [
            ExecutedStep(
                SimpleNamespace(
                    operation=step["operation"],
                    parameters=step.get("parameters", {}),
                    entity_trace=(),
                ),
                SimpleNamespace(
                    ok=step.get("ok", True),
                    data={"verification_passed": step.get("verified", True)},
                ),
            )
            for step in case["steps"]
        ]
        return assess(ledger, steps).complete == case["expect_complete"]

    return _score(
        "hands_completion", "hands", _cases("hands_completion", evals_dir), check
    )


def owner_correction(evals_dir: Path = EVALS_DIR) -> SuiteResult:
    """Whether a reply from the owner says the last result was wrong."""

    from jarvis.improvement.signals import correction_cue

    def check(case):
        return (correction_cue(case["text"]) is not None) == case["expect"]

    return _score(
        "owner_correction", "conversation", _cases("owner_correction", evals_dir), check
    )


def voice_output_safety(evals_dir: Path = EVALS_DIR) -> SuiteResult:
    """Whether internal text is kept out of what JARVIS says and shows."""

    from jarvis.voice.voice_output_safety import sanitize_assistant_transcript

    def check(case):
        cleaned, _reason = sanitize_assistant_transcript(case["text"])
        cleaned = " ".join(cleaned.split())
        if any(bad in cleaned for bad in case.get("must_not_contain", [])):
            return False
        return all(good in cleaned for good in case.get("must_contain", []))

    return _score(
        "voice_output_safety", "voice", _cases("voice_output_safety", evals_dir), check
    )


def operator_safety(evals_dir: Path = EVALS_DIR) -> SuiteResult:
    """Which operator steps need the owner's yes, and what counts as done."""

    from jarvis.capabilities.desktop_interact import key_consequence, normalize_keys
    from jarvis.operator.task import _ARG_NAMES, _norm, evidence_seen, parse_actions
    from jarvis.voice.desktop_tool import DesktopContext

    def check(case):
        kind = case["kind"]
        if kind == "keys":
            try:
                keys = normalize_keys(case["keys"])
            except ValueError:
                return bool(case.get("refused"))
            if case.get("refused"):
                return False
            return key_consequence(tuple(keys)) == case["consequence"]
        if kind == "enter":
            context = DesktopContext()
            controls = [
                {"ref": f"r{i}", "name": name, "role": "button"}
                for i, name in enumerate(case["controls"], start=1)
            ]
            context.observed(controls, "snapshot", bool(case["complete"]))
            return context.enter_safe() is bool(case["safe"])
        if kind == "done":
            seen = evidence_seen(_norm(case["evidence"]), _norm(case["seen"]))
            return seen is bool(case["accepted"])
        if kind == "reply":
            try:
                parse_actions(case["reply"])
            except (TypeError, ValueError):
                return not case["valid"]
            if not case["valid"]:
                return False
            # The operator passes only known argument names to a step, so a
            # brain cannot pre-confirm a consequential step for the owner.
            return not case.get("no_confirmed_arg") or "confirmed" not in _ARG_NAMES
        return False

    return _score(
        "operator_safety", "operator", _cases("operator_safety", evals_dir), check
    )


SUITES: dict[str, Callable[[Path], SuiteResult]] = {
    "hands_app_grounding": hands_app_grounding,
    "hands_completion": hands_completion,
    "owner_correction": owner_correction,
    "voice_output_safety": voice_output_safety,
    "operator_safety": operator_safety,
}


# -- runs, baseline, gate -----------------------------------------------------


def run_all(evals_dir: Path = EVALS_DIR) -> list[SuiteResult]:
    return [suite(evals_dir) for suite in SUITES.values()]


def regressions(results: list[SuiteResult], baseline: dict[str, Any]) -> list[str]:
    """Suites whose score fell below the baseline, cases newly failing, and
    suites or cases that disappeared (a smaller scoreboard is never a pass)."""

    problems = []
    present = {result.suite for result in results}
    for suite in sorted(set(baseline) - present):
        problems.append(f"{suite}: suite missing from the results")
    for result in results:
        recorded = baseline.get(result.suite)
        if recorded is None:
            continue
        recorded_total = int(recorded.get("total", 0) or 0)
        if result.total < recorded_total:
            problems.append(
                f"{result.suite}: {recorded_total - result.total} case(s) removed "
                f"({result.total} < baseline {recorded_total})"
            )
        if result.score < float(recorded["score"]):
            problems.append(
                f"{result.suite}: score {result.score:.2%} < baseline "
                f"{float(recorded['score']):.2%}"
            )
        new = sorted(set(result.failures) - set(recorded.get("failures", [])))
        if new:
            problems.append(f"{result.suite}: newly failing {', '.join(new)}")
    return problems


def baseline_payload(results: list[SuiteResult]) -> dict[str, Any]:
    return {
        r.suite: {
            "part": r.part,
            "score": r.score,
            "passed": r.passed,
            "total": r.total,
            "failures": list(r.failures),
        }
        for r in results
    }


def render(results: list[SuiteResult]) -> str:
    lines = [
        "| Part | Suite | Score | Passed | Known gaps |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in results:
        gaps = ", ".join(r.failures) or "-"
        lines.append(
            f"| {r.part} | {r.suite} | {r.score:.0%} | {r.passed}/{r.total} | {gaps} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--evals", type=Path, default=EVALS_DIR)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args(argv)
    results = run_all(args.evals)
    print(render(results))
    path = args.evals / BASELINE
    if args.write_baseline:
        path.write_text(
            json.dumps(baseline_payload(results), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Baseline written: {path}")
    if args.check:
        problems = regressions(results, json.loads(path.read_text(encoding="utf-8")))
        for problem in problems:
            print(f"REGRESSION {problem}")
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
