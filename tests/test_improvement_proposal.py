"""Stage 2 proposals: scoreboard before/after, protected core, owner sentence."""

from __future__ import annotations

import subprocess

from jarvis.improvement.proposal import compare, main
from jarvis.improvement.scoreboard import SuiteResult

BASELINE = {
    "hands_app_grounding": {
        "part": "hands",
        "score": 0.9091,
        "passed": 20,
        "total": 22,
        "failures": ["ओपन-paint", "short-chrome"],
    },
    "voice_output_safety": {
        "part": "voice",
        "score": 1.0,
        "passed": 10,
        "total": 10,
        "failures": [],
    },
}


def test_a_fix_with_nothing_worse_is_ready_and_said_plainly():
    results = [
        SuiteResult("hands_app_grounding", "hands", 22, 22, ()),
        SuiteResult("voice_output_safety", "voice", 10, 10, ()),
    ]
    proposal = compare(results, BASELINE, ["src/jarvis/hands/entities.py"])
    assert proposal.ready
    sentence = proposal.sentence()
    assert "hands_app_grounding: 22 of 22 now pass (was 20)" in sentence
    assert sentence.endswith("Should I add it to main?")
    text = proposal.markdown()
    assert "short-chrome, ओपन-paint" in text and "untouched" in text


def test_a_change_that_breaks_a_case_is_not_proposed():
    results = [
        SuiteResult("hands_app_grounding", "hands", 22, 22, ()),
        SuiteResult("voice_output_safety", "voice", 9, 10, ("persona-leak",)),
    ]
    proposal = compare(results, BASELINE, ["src/jarvis/voice/agent.py"])
    assert not proposal.ready
    assert proposal.sentence().startswith(
        "I tried a change but it made something worse"
    )
    assert "persona-leak" in proposal.markdown()


def test_touching_the_protected_core_needs_the_owners_label():
    results = [
        SuiteResult("hands_app_grounding", "hands", 22, 22, ()),
        SuiteResult("voice_output_safety", "voice", 10, 10, ()),
    ]
    proposal = compare(results, BASELINE, ["evals/baseline.json", "src/jarvis/x.py"])
    assert not proposal.ready
    assert proposal.protected == ("evals/baseline.json",)
    assert "needs your label" in proposal.sentence()


def test_a_new_suite_is_shown_as_new(tmp_path):
    results = [SuiteResult("operator_safety", "operator", 21, 21, ())]
    proposal = compare(results, {}, [])
    assert "new suite" in proposal.markdown() and proposal.ready


def test_cli_compares_with_the_baseline_on_the_base_branch(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (repo / "evals").mkdir()
    import json

    (repo / "evals" / "baseline.json").write_text(json.dumps(BASELINE))
    git("add", ".")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "candidate")
    (repo / "fix.py").write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "fix")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        "jarvis.improvement.proposal.run_all",
        lambda _evals: [
            SuiteResult("hands_app_grounding", "hands", 22, 22, ()),
            SuiteResult("voice_output_safety", "voice", 10, 10, ()),
        ],
    )
    assert main(["--base", "main"]) == 0
    out = capsys.readouterr().out
    assert "20/22 | 22/22" in out and "Files changed: 1" in out


def test_a_missing_suite_or_removed_cases_are_regressions():
    from jarvis.improvement.scoreboard import SuiteResult, regressions

    baseline = {
        "a": {"score": 1.0, "passed": 3, "total": 3, "failures": []},
        "b": {"score": 1.0, "passed": 2, "total": 2, "failures": []},
    }
    smaller = SuiteResult(suite="a", part="x", passed=2, total=2, failures=())
    problems = regressions([smaller], baseline)
    assert "b: suite missing from the results" in problems
    assert any(p.startswith("a: 1 case(s) removed") for p in problems)


def test_removed_skipped_or_weaker_tests_block_the_proposal():
    from jarvis.improvement.proposal import compare, weakened_tests

    base = {
        "tests/test_x.py": (
            "import pytest\n"
            "def test_kept():\n    assert x\n    assert y\n"
            "def test_gone():\n    assert x\n"
            "def test_skipped():\n    assert x\n"
            "class TestC:\n    def test_raises(self):\n"
            "        with pytest.raises(ValueError):\n            int('x')\n"
        )
    }
    head = {
        "tests/test_x.py": (
            "import pytest\n"
            "def test_kept():\n    assert x\n"
            "@pytest.mark.skip\ndef test_skipped():\n    assert x\n"
            "class TestC:\n    def test_raises(self):\n        int('1')\n"
            "def test_new():\n    assert x\n"
        )
    }
    problems = weakened_tests(base, head)
    assert problems == [
        "tests/test_x.py::TestC::test_raises has fewer checks (0 < 1)",
        "tests/test_x.py::test_gone removed",
        "tests/test_x.py::test_kept has fewer checks (1 < 2)",
        "tests/test_x.py::test_skipped now skipped",
    ]
    assert weakened_tests(base, {"tests/test_x.py": None})  # file deleted
    assert weakened_tests(base, base) == []
    proposal = compare([], {}, ["tests/test_x.py"], problems)
    assert not proposal.ready
    assert "weakened an existing test" in proposal.sentence()
    assert "REMOVED OR WEAKENED" in proposal.markdown()


def test_assert_true_is_not_a_check():
    from jarvis.improvement.proposal import weakened_tests

    base = {"tests/t.py": "def test_a():\n    assert compute() == 3\n"}
    head = {"tests/t.py": "def test_a():\n    assert True\n"}
    assert weakened_tests(base, head) == ["tests/t.py::test_a has fewer checks (0 < 1)"]
