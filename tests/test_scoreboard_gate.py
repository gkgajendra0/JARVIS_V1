"""The scoreboard gate: no change may lower a score or break a passing case.

Runs the locked suites in evals/ against the code under test and compares with
evals/baseline.json. This is the check every self-fix and self-upgrade must
pass (self-improvement stage 1).
"""

import json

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


def test_suites_hold_no_owner_names():
    text = " ".join(
        path.read_text(encoding="utf-8") for path in EVALS_DIR.glob("*.jsonl")
    )
    for real_contact in ("Arpit", "Purwar", "Akash", "Gajendra"):
        assert real_contact not in text
