"""The builder: brief -> worktree -> agent -> JARVIS's own gates -> draft PR."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jarvis.improvement.builder import (
    Attempt,
    Builder,
    BuilderState,
    BuildTask,
    ExecutorResult,
    agent_environment,
    brief_tasks,
    public_text,
    security_tasks,
)

DAY = 86_400.0


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    _git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    work = tmp_path / "App"
    _git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    _git("config", "user.email", "t@example.com", cwd=work)
    _git("config", "user.name", "t", cwd=work)
    (work / "src").mkdir()
    (work / "src" / "thing.py").write_text("def value():\n    return 1\n")
    (work / "tests").mkdir()
    (work / "evals").mkdir()
    (work / "evals" / "baseline.json").write_text("{}")
    _git("add", ".", cwd=work)
    _git("commit", "-qm", "base", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    return work


class Agent:
    name = "fake-agent"

    def __init__(self, files):
        self.files = files
        self.seen = []

    def run(self, task, workdir):
        self.seen.append((task.key, workdir))
        for name, text in self.files.items():
            path = Path(workdir) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return ExecutorResult(True, "Fixed value() and added a test.")


class Runner:
    """Real git; recorded fakes for ruff, pytest, the proposal and gh."""

    def __init__(self, *, tests_pass=True, proposal_ok=True):
        self.calls = []
        self.tests_pass, self.proposal_ok = tests_pass, proposal_ok

    def __call__(self, args, *, cwd, timeout=600, env=None):
        self.calls.append(list(args))
        if args[0] == "git":
            return subprocess.run(
                args, cwd=cwd, capture_output=True, text=True, check=False
            )
        joined = " ".join(map(str, args))
        ok = lambda out="": subprocess.CompletedProcess(args, 0, out, "")
        bad = lambda out: subprocess.CompletedProcess(args, 1, out, "")
        if "pytest" in joined:
            return ok("1 passed") if self.tests_pass else bad("1 failed")
        if "jarvis.improvement.proposal" in joined:
            text = "## Proposal\n\nI have a change ready: no score changed. Nothing got worse. Should I add it to main?\n"
            return ok(text) if self.proposal_ok else bad("REGRESSION x")
        if args[0] == "gh":
            return ok("https://github.com/o/r/pull/412\n")
        return ok()


def _builder(repo, tmp_path, agent, runner, **kwargs):
    said = []
    builder = Builder(
        repo,
        executor=agent,
        state_path=tmp_path / "builder.json",
        work_root=tmp_path / "worktrees",
        runner=runner,
        notify=lambda kind, key, text: said.append((kind, key, text)) or True,
        log=lambda *_: None,
        **kwargs,
    )
    return builder, said


TASK = BuildTask(
    key="fix-brief-hands-task-failed",
    title="hands: task failed",
    brief="# Fix brief: hands: task failed\n",
)


def test_a_green_fix_becomes_a_draft_pull_request_and_one_review_notice(repo, tmp_path):
    agent = Agent(
        {
            "src/thing.py": "def value():\n    return 2\n",
            "tests/test_thing.py": "def test_v():\n    assert True\n",
        }
    )
    runner = Runner()
    builder, said = _builder(repo, tmp_path, agent, runner)
    outcome = builder.run([TASK])
    assert outcome.outcome == "pr" and outcome.pr.endswith("/pull/412")
    gh = next(c for c in runner.calls if c[0] == "gh")
    assert "--draft" in gh and gh[gh.index("--base") + 1] == "main"
    branch = gh[gh.index("--head") + 1]
    assert branch.startswith("jarvis/fix/hands-task-failed-")
    # The branch reached origin; main did not change; the worktree is gone.
    remote = subprocess.run(
        ["git", "ls-remote", "origin"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    assert branch in remote
    assert (repo / "src" / "thing.py").read_text() == "def value():\n    return 1\n"
    assert not any((tmp_path / "worktrees").iterdir())
    # The new test ran; the owner gets exactly one review notice.
    assert any(
        "tests/test_thing.py" in c
        for c in runner.calls
        if "pytest" in " ".join(map(str, c))
    )
    assert [k for k, *_ in said] == ["review"] and "pull request 412" in said[0][2]


def test_touching_the_protected_core_is_never_proposed(repo, tmp_path):
    agent = Agent(
        {
            "evals/baseline.json": '{"x": 1}',
            "tests/test_x.py": "def test_x():\n    pass\n",
        }
    )
    runner = Runner()
    builder, said = _builder(repo, tmp_path, agent, runner)
    assert builder.run([TASK]).outcome == "protected"
    assert not [c for c in runner.calls if c[0] == "gh"] and said == []
    assert not [c for c in runner.calls if c[:2] == ["git", "push"]]


@pytest.mark.parametrize(
    "runner", [Runner(tests_pass=False), Runner(proposal_ok=False)]
)
def test_failing_tests_or_scoreboard_stop_before_push(repo, tmp_path, runner):
    agent = Agent(
        {
            "src/thing.py": "def value():\n    return 3\n",
            "tests/test_thing.py": "def test_v():\n    pass\n",
        }
    )
    builder, said = _builder(repo, tmp_path, agent, runner)
    assert builder.run([TASK]).outcome == "failed_gates"
    assert not [c for c in runner.calls if c[:2] == ["git", "push"]] and said == []


def test_a_change_without_a_test_is_not_proposed(repo, tmp_path):
    agent = Agent({"src/thing.py": "def value():\n    return 4\n"})
    builder, _ = _builder(repo, tmp_path, agent, Runner())
    outcome = builder.run([TASK])
    assert outcome.outcome == "failed_gates" and "no test" in outcome.detail


def test_daily_limit_and_one_attempt_per_brief_a_week(repo, tmp_path):
    clock = [10 * DAY]
    builder, _ = _builder(
        repo, tmp_path, Agent({}), Runner(), max_per_day=1, clock=lambda: clock[0]
    )
    assert builder.run([TASK]).outcome == "no_change"
    assert builder.run([TASK]).detail == "daily limit reached"
    clock[0] += DAY
    assert builder.run([TASK]).detail == "nothing new to fix"
    clock[0] += 7 * DAY
    assert builder.run([TASK]).outcome == "no_change"


def test_the_agent_gets_no_keys_or_tokens():
    env = agent_environment(
        {
            "PATH": "x",
            "GOOGLE_API_KEY": "a",
            "ANTHROPIC_API_KEY": "b",
            "GH_TOKEN": "c",
            "DB_PASSWORD": "d",
            "HOME": "h",
        }
    )
    assert env == {"PATH": "x", "HOME": "h"}


def test_only_the_public_part_of_a_brief_reaches_the_public_repository():
    brief = (
        "# Fix brief: hands: task failed\n\nSeen 4 times\n\n## Where it belongs\n\n- Component hands\n\n"
        "## Symptoms reported\n\n- chat with Test Person failed\n\n## Evidence (newest last)\n\n"
        "- error in C:\\Users\\someone\\App\n\n## Protected paths\n\n- `evals/`\n"
    )
    text = public_text(brief)
    assert (
        "Test Person" not in text and "someone" not in text and "Seen 4 times" in text
    )


def test_briefs_are_taken_most_frequent_first(tmp_path):
    (tmp_path / "fix-brief-a.md").write_text(
        "# Fix brief: rare\n\nSeen 3 times in the window\n"
    )
    (tmp_path / "fix-brief-b.md").write_text(
        "# Fix brief: common\n\nSeen 9 times in the window\n\n- Tests: `tests/test_operator.py`\n"
    )
    tasks = brief_tasks(tmp_path)
    assert [t.title for t in tasks] == ["common", "rare"]
    assert tasks[0].tests == ("tests/test_operator.py",)


def test_security_advisories_become_one_task(tmp_path):
    report = {
        "dependencies": [
            {
                "name": "pyjwt",
                "version": "2.10.0",
                "vulns": [{"id": "GHSA-1", "fix_versions": ["2.15.1"]}],
            },
            {"name": "safe", "version": "1.0", "vulns": []},
        ]
    }

    def runner(args, *, cwd, timeout=600, env=None):
        return subprocess.CompletedProcess(args, 1, json.dumps(report), "")

    tasks = security_tasks(tmp_path, runner=runner)
    assert len(tasks) == 1 and tasks[0].kind == "security"
    assert "pyjwt 2.10.0: GHSA-1 (fixed in 2.15.1)" in tasks[0].brief


def test_state_survives_restarts(tmp_path):
    state = BuilderState([Attempt("k", 5.0, "pr", pr="u")])
    state.save(tmp_path / "s.json")
    assert BuilderState.load(tmp_path / "s.json").attempts[0].pr == "u"
