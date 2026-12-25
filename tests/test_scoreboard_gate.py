"""The scoreboard gate: no change may lower a score or break a passing case.

Runs the locked suites in evals/ against the code under test and compares with
evals/baseline.json. This is the check every self-fix and self-upgrade must
pass (self-improvement stage 1).
"""

import json

import pytest

from jarvis.improvement.scoreboard import (
    EVALS_DIR,
    SuiteResult,
    baseline_payload,
    regressions,
    run_all,
)


def test_no_score_drops_below_the_baseline():
    baseline = json.loads((EVALS_DIR / "baseline.json").read_text(encoding="utf-8"))
    results = run_all()
    assert {r.suite for r in results} == set(baseline), "every suite has a baseline"
    assert regressions(results, baseline) == []


def test_a_drop_or_a_newly_failing_case_is_a_regression():
    before = [SuiteResult("s", "p", 3, 4, ("c4",))]
    after = [SuiteResult("s", "p", 3, 4, ("c1",))]
    problems = regressions(after, baseline_payload(before))
    assert problems == ["s: newly failing c1"]
    worse = [SuiteResult("s", "p", 2, 4, ("c1", "c4"))]
    assert len(regressions(worse, baseline_payload(before))) == 2


def test_an_improvement_is_not_a_regression():
    before = [SuiteResult("s", "p", 2, 4, ("c1", "c2"))]
    after = [SuiteResult("s", "p", 3, 4, ("c2",))]
    assert regressions(after, baseline_payload(before)) == []


def _private_terms() -> list[str]:
    """The owner's real names and contacts live only on the owner's PC (the
    builder's private-terms.txt), never in this public repository."""

    import os
    from pathlib import Path

    candidates = [os.environ.get("JARVIS_PRIVATE_TERMS_FILE", "")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(str(Path(local) / "JARVIS" / "builder" / "private-terms.txt"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            lines = Path(candidate).read_text(encoding="utf-8").splitlines()
            return [t.strip() for t in lines if t.strip() and not t.startswith("#")]
    return []


def test_suites_hold_no_owner_names():
    terms = _private_terms()
    if not terms:
        pytest.skip("no local private-terms list on this machine")
    text = " ".join(
        path.read_text(encoding="utf-8") for path in EVALS_DIR.glob("*.jsonl")
    ).casefold()
    for term in terms:
        assert term.casefold() not in text
