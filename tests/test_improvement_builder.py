"""The builder: trusted host steps around sandboxed agent and candidate checks."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from jarvis.improvement import notices
from jarvis.improvement.builder import (
    Attempt,
    Builder,
    BuilderStore,
    BuildTask,
    ProcessLock,
    agent_brief,
    brief_tasks,
    main,
    patch_facts,
    public_text,
    read_untrusted,
    security_tasks,
)
from jarvis.improvement.privacy import PrivateDataScanner
from jarvis.improvement.sandbox import (
    DockerSandbox,
    Mount,
    SandboxError,
    Step,
    StepResult,
)

DAY = 86_400.0
CLEAN_AUDIT = {"dependencies": [{"name": "lib", "version": "2", "vulns": []}]}
TEST_FILE = "tests/test_thing.py"
GOOD_TEST = "from thing import value\n\n\ndef test_value():\n    assert value() == 2\n"


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path):
    bare = tmp_path / "origin.git"
    _git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    work = tmp_path / "App"
    _git("clone", "-q", str(bare), str(work), cwd=tmp_path)
    _git("config", "user.email", "t@example.com", cwd=work)
    _git("config", "user.name", "t", cwd=work)
    (work / "src").mkdir()
    (work / "src" / "thing.py").write_text("def value():\n    return 1\n")
    (work / "tests").mkdir()
    (work / "tests" / "test_old.py").write_text(
        "X = 1\n\n\ndef test_old():\n    assert X == 1\n    assert X < 2\n"
    )
    (work / "evals").mkdir()
    (work / "evals" / "baseline.json").write_text("{}")
    _git("add", ".", cwd=work)
    _git("commit", "-qm", "base", cwd=work)
    _git("push", "-q", "origin", "main", cwd=work)
    return work


class FakeSandbox:
    """Does what the container scripts do, on the mounted folders only."""

    def __init__(self, edits=None, *, fail=(), audit=None, patch_link=None):
        self.edits = edits or {
            "src/thing.py": "def value():\n    return 2\n",
            TEST_FILE: GOOD_TEST,
        }
        self.fail = set(fail)
        self.audit = audit
        self.patch_link = patch_link
        self.steps: list[Step] = []
        self.run_label = ""
        self.cleaned = 0

    def available(self):
        return True

    def ensure_image(self):
        pass

    def cleanup(self):
        self.cleaned += 1

    def _mount(self, step, target):
        return next(m.host for m in step.mounts if m.container == target)

    def run(self, step):
        self.steps.append(step)
        if step.name == "agent":
            repo = self._mount(step, "/work/repo")
            out = self._mount(step, "/work/out")
            self.brief = Path(self._mount(step, "/work/brief.md")).read_text()
            for name, text in self.edits.items():
                path = Path(repo) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if text is None:
                    path.unlink()
                elif text.startswith("LINK:"):
                    os.symlink(text[5:], path)
                else:
                    path.write_text(text)
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            patch = subprocess.run(
                ["git", "diff", "--cached", "--binary"],
                cwd=repo,
                capture_output=True,
                check=True,
            ).stdout
            if self.patch_link:
                os.symlink(self.patch_link, Path(out) / "change.patch")
            else:
                (Path(out) / "change.patch").write_bytes(patch)
            (Path(out) / "agent.json").write_text(
                json.dumps({"result": "Fixed value()."})
            )
        elif step.name == "install":
            out = Path(self._mount(step, "/work/out"))
            audit = self.audit if self.audit is not None else CLEAN_AUDIT
            if audit != "MISSING":
                text = audit if isinstance(audit, str) else json.dumps(audit)
                (out / "audit.json").write_text(text)
            (out / "installed.json").write_text(json.dumps([{"name": "lib"}]))
        elif step.name == "scoreboard":
            (Path(self._mount(step, "/work/out")) / "proposal.md").write_text(
                "## Proposal\n\nNothing got worse.\n"
            )
        return StepResult(step.name, 1 if step.name in self.fail else 0, "")


class Git:
    """Real git; gh is recorded and answers like GitHub."""

    def __init__(self):
        self.gh = []

    def __call__(self, args, *, cwd=None, timeout=600):
        if args[0] == "gh":
            self.gh.append(list(args))
            if "pulls" in args[2] and "-f" in args:
                return subprocess.CompletedProcess(
                    args, 0, "https://github.com/o/r/pull/9\n", ""
                )
            return subprocess.CompletedProcess(args, 0, "null\n", "")
        return subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, check=False
        )


TASK = BuildTask(
    key="fix-brief-thing",
    title="value is wrong",
    brief=(
        "# Fix brief: value is wrong\n\nvalue() returns 1.\n\n## Symptoms reported\n\n"
        "Owner said: call Priyanka Sharma now\n\n## Evidence\n\nlog line from C:\\Users\\gk\\x\n\n"
        "## Where\n\nsrc/thing.py, asked by Priyanka Sharma\n"
    ),
)


class FakePublisher:
    """Pushes to the local test origin; GitHub's side answered like GitHub."""

    def __init__(self, login="jarvis-builder-bot", owner="o"):
        self.login, self.owner = login, owner
        self.opened, self.withdrawn, self.pushed = [], [], []

    def verify_identity(self):
        from jarvis.improvement.builder import PublishError

        if self.login == self.owner:
            raise PublishError("the publishing token belongs to the owner")
        return self.login

    def push(self, repo, commit, branch):
        subprocess.run(
            ["git", "push", "-q", "origin", f"{commit}:refs/heads/{branch}"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        self.pushed.append((commit, branch))

    def find_pr(self, branch):
        return ""

    def open_draft(self, branch, title, body):
        self.opened.append((branch, title, body))
        return "https://github.com/o/r/pull/9", 9

    def withdraw(self, number, branch):
        self.withdrawn.append((number, branch))


def _builder(
    origin,
    tmp_path,
    sandbox,
    *,
    terms=("Priyanka Sharma",),
    git=None,
    token="tok",
    publisher=None,
):
    notes = []
    builder = Builder(
        origin,
        sandbox_factory=lambda label: sandbox,
        store=BuilderStore(tmp_path / "b" / "builder.db"),
        work_root=tmp_path / "b",
        scanner=PrivateDataScanner(terms),
        claude_token=lambda: token,
        publisher=publisher or FakePublisher(),
        git=git or Git(),
        notify=lambda *a: notes.append(a),
        clock=lambda: 10 * DAY,
        log=lambda *_: None,
    )
    builder.notes = notes
    return builder


def _remote_branches(origin):
    out = subprocess.run(
        ["git", "ls-remote", "--heads", "origin"],
        cwd=origin,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.split("refs/heads/")[1] for line in out.stdout.splitlines()]


def test_a_brief_becomes_a_draft_pr_with_every_untrusted_step_sandboxed(
    origin, tmp_path
):
    sandbox = FakeSandbox()
    git = Git()
    builder = _builder(origin, tmp_path, sandbox, git=git)
    outcome = builder.run([TASK])
    assert outcome.outcome == "pr", outcome
    assert [s.name for s in sandbox.steps] == [
        "agent",
        "install",
        "ruff",
        "tests",
        "scoreboard",
    ]
    agent, install, *checks = sandbox.steps
    assert agent.network == "agent" and agent.env == {"CLAUDE_CODE_OAUTH_TOKEN": "tok"}
    assert install.network == "packages" and install.env == {}
    assert all(s.network == "none" and s.env == {} for s in checks)
    production = origin.resolve()
    for step in sandbox.steps:
        for mount in step.mounts:
            assert production not in Path(mount.host).resolve().parents
            assert Path(mount.host).resolve() != production
    # The brief: no private sections, the owner's term redacted.
    assert "Symptoms reported" not in sandbox.brief and "Evidence" not in sandbox.brief
    assert "Priyanka" not in sandbox.brief and "<private>" in sandbox.brief
    # Published: a branch with the agent's change, committed by the builder.
    branch = next(b for b in _remote_branches(origin) if b.startswith("jarvis/fix/"))
    _git("fetch", "-q", "origin", cwd=origin)
    show = subprocess.run(
        ["git", "show", f"origin/{branch}:src/thing.py"],
        cwd=origin,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "return 2" in show.stdout
    publisher = builder.publisher
    [(commit, pushed_branch)] = publisher.pushed
    assert pushed_branch == branch
    # The exact qualified commit is what was published, and the PR names it.
    assert (
        subprocess.run(
            ["git", "rev-parse", f"origin/{branch}"],
            cwd=origin,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        == commit
        == outcome.commit
    )
    assert commit in publisher.opened[0][2]
    # Every validation step ran on its own fresh copy, never the agent's clone.
    agent_repo = sandbox.steps[0].mounts[0].host
    repos = [
        next(m.host for m in s.mounts if m.container == "/work/repo")
        for s in sandbox.steps[1:]
    ]
    assert len(set(repos)) == len(repos) and agent_repo not in repos
    assert builder.notes and builder.notes[0][0] == "review"
    # Nothing left behind.
    assert not list((tmp_path / "b" / "runs").iterdir())
    assert builder.store.all()[-1].outcome == "pr"


def test_protected_or_private_or_weakened_changes_are_never_pushed(origin, tmp_path):
    cases = {
        "protected": {"evals/baseline.json": '{"x": 1}', TEST_FILE: GOOD_TEST},
        "private": {
            "src/thing.py": "# ask Priyanka Sharma\ndef value():\n    return 2\n",
            TEST_FILE: GOOD_TEST,
        },
        "failed_gates": {
            "tests/test_old.py": "X = 1\n\n\ndef test_old():\n    assert X == 1\n",
            TEST_FILE: GOOD_TEST,
        },
    }
    for i, (expected, edits) in enumerate(cases.items()):
        root = tmp_path / f"c{i}"
        root.mkdir()
        outcome = _builder(origin, root, FakeSandbox(edits)).run([TASK])
        assert outcome.outcome == expected, (expected, outcome)
    assert not [b for b in _remote_branches(origin) if b.startswith("jarvis/")]


def test_secret_in_a_fixture_is_caught(origin, tmp_path):
    edits = {
        TEST_FILE: GOOD_TEST + "KEY = 'AIza" + "B" * 35 + "'\n",
        "src/thing.py": "def value():\n    return 2\n",
    }
    outcome = _builder(origin, tmp_path, FakeSandbox(edits)).run([TASK])
    assert outcome.outcome == "private" and "Google API key" in outcome.detail


def test_a_patch_file_that_is_a_link_is_not_followed(origin, tmp_path):
    secret = tmp_path / "owner-secret.txt"
    secret.write_text("diff --git a/x b/x\n+owner data\n")
    sandbox = FakeSandbox(patch_link=str(secret))
    outcome = _builder(origin, tmp_path, sandbox).run([TASK])
    assert outcome.outcome == "failed_gates" and "link" in outcome.detail
    assert [s.name for s in sandbox.steps] == ["agent"]


def test_a_change_adding_a_symbolic_link_is_refused(origin, tmp_path):
    edits = {"src/escape": "LINK:/etc/passwd", TEST_FILE: GOOD_TEST}
    outcome = _builder(origin, tmp_path, FakeSandbox(edits)).run([TASK])
    assert outcome.outcome == "failed_gates" and "symbolic link" in outcome.detail


def test_failing_candidate_checks_stop_the_run(origin, tmp_path):
    for step in ("install", "tests", "scoreboard"):
        root = tmp_path / step
        root.mkdir()
        outcome = _builder(origin, root, FakeSandbox(fail={step})).run([TASK])
        assert outcome.outcome == "failed_gates", (step, outcome)


def test_security_fix_must_remove_the_advisories_in_a_clean_environment(
    origin, tmp_path
):
    task = BuildTask(
        key="security-x",
        title="Security: vulnerable dependencies",
        brief="# Security",
        kind="security",
        advisories=("GHSA-1",),
    )
    edits = {"pyproject.toml": "[project]\nname='x'\n", TEST_FILE: GOOD_TEST}
    still = {
        "dependencies": [
            {
                "name": "lib",
                "version": "1",
                "vulns": [{"id": "GHSA-1", "fix_versions": ["2"]}],
            }
        ]
    }
    outcome = _builder(origin, tmp_path / "a", FakeSandbox(edits, audit=still)).run(
        [task]
    )
    assert outcome.outcome == "failed_gates" and "still vulnerable" in outcome.detail
    clean = {"dependencies": [{"name": "lib", "version": "2", "vulns": []}]}
    sandbox = FakeSandbox(edits, audit=clean)
    outcome = _builder(origin, tmp_path / "b", sandbox).run([task])
    assert outcome.outcome == "pr", outcome
    tests_step = next(s for s in sandbox.steps if s.name == "tests")
    assert tests_step.command[-1] == "tests"  # the whole suite
    outcome = _builder(origin, tmp_path / "c", FakeSandbox(edits, audit="MISSING")).run(
        [task]
    )
    assert "no vulnerability scan output" in outcome.detail


def test_one_run_at_a_time_and_crashed_runs_are_recovered(origin, tmp_path):
    builder = _builder(origin, tmp_path, FakeSandbox())
    held = ProcessLock(tmp_path / "b" / "builder.lock")
    assert held.acquire()
    try:
        assert builder.run([TASK]).detail == "another builder run is in progress"
    finally:
        held.release()
    leftover = tmp_path / "b" / "runs" / "old"
    leftover.mkdir(parents=True)
    builder.store.begin(
        Attempt(
            id="old",
            key="k",
            started=10 * DAY - 60,
            run_dir=str(leftover),
            host=builder._host,
        ),
        now=10 * DAY - 60,
    )
    sandbox = FakeSandbox()
    builder = _builder(origin, tmp_path, sandbox)
    outcome = builder.run([TASK])
    assert outcome.outcome == "pr"
    old = next(a for a in builder.store.all() if a.id == "old")
    assert old.state == "done" and old.outcome == "interrupted"
    assert not leftover.exists() and sandbox.cleaned >= 2


def test_limits_and_retry(origin, tmp_path):
    builder = _builder(origin, tmp_path, FakeSandbox())
    builder.max_per_day = 1
    assert builder.run([TASK]).outcome == "pr"
    assert builder.run([TASK]).detail == "daily limit reached"
    builder.max_per_day = 5
    assert builder.run([TASK]).detail == "nothing new to fix"


def test_no_token_means_no_agent(origin, tmp_path):
    sandbox = FakeSandbox()
    outcome = _builder(origin, tmp_path, sandbox, token="").run([TASK])
    assert outcome.outcome == "failed" and sandbox.steps == []


def test_the_scheduled_builder_does_nothing_until_activated(
    tmp_path, monkeypatch, capsys
):
    from jarvis.improvement import builder as module

    monkeypatch.setattr(module, "builder_root", lambda: tmp_path)
    monkeypatch.setattr(module, "_improvement_dir", lambda: tmp_path)
    monkeypatch.setattr(
        module, "DockerSandbox", lambda **_: pytest.fail("must not start")
    )
    assert main(["run"]) == 0
    assert "not activated" in capsys.readouterr().out


def test_read_untrusted_refuses_links_and_big_files(tmp_path):
    real = tmp_path / "real.txt"
    real.write_text("hello")
    link = tmp_path / "link.txt"
    os.symlink(real, link)
    assert read_untrusted(real, 100) == "hello"
    assert read_untrusted(link, 100) is None
    assert read_untrusted(real, 2) is None
    assert read_untrusted(tmp_path, 100) is None


def test_patch_facts_flag_unsafe_shapes():
    facts = patch_facts(
        " create mode 120000 src/link\n create mode 100644 src/ok.py\n",
        "1\t0\tsrc/ok.py\0" + "1\t0\t../outside\0" + "0\t0\t\0old.py\0new.py\0",
    )
    assert facts.paths == ["src/ok.py", "../outside", "old.py", "new.py"]
    assert any("unsafe path" in p for p in facts.problems)
    assert any("symbolic link" in p for p in facts.problems)


def test_docker_steps_are_locked_down(tmp_path):
    sandbox = DockerSandbox(runner=lambda *a, **k: None, run_label="r1")
    folder = tmp_path / "w"
    folder.mkdir()
    args = sandbox.command(
        Step("tests", ("pytest",), mounts=(Mount(folder, "/work/repo"),))
    )
    joined = " ".join(args)
    for flag in (
        "--rm",
        "--read-only",
        "--cap-drop ALL",
        "no-new-privileges",
        "--network none",
    ):
        assert flag in joined
    assert "readonly" in joined and "NET_ADMIN" not in joined
    assert "--env HOME=/tmp/home" in joined and "TOKEN" not in joined
    agent = sandbox.command(
        Step("agent", ("x",), network="agent", env={"CLAUDE_CODE_OAUTH_TOKEN": "t"})
    )
    assert "--network" not in agent and "JARVIS_EGRESS=agent" in " ".join(agent)
    with pytest.raises(SandboxError):
        sandbox.command(Step("x", ("x",), network="host"))


def test_brief_tasks_and_public_text(tmp_path):
    (tmp_path / "fix-brief-a.md").write_text(
        "# Fix brief: rare\n\nHappened 2 times. `tests/test_a.py`\n"
    )
    (tmp_path / "fix-brief-b.md").write_text(
        "# Fix brief: common\n\nHappened 9 times.\n"
    )
    assert [t.title for t in brief_tasks(tmp_path)] == ["common", "rare"]
    assert "Evidence" not in public_text(TASK.brief)
    assert "Do not change these protected paths" in agent_brief(
        TASK, PrivateDataScanner()
    )


def test_security_tasks_from_pip_audit():
    audit = {
        "dependencies": [
            {
                "name": "lib",
                "version": "1",
                "vulns": [{"id": "GHSA-9", "fix_versions": ["1.1"]}],
            }
        ]
    }

    def runner(args, *, cwd, timeout):
        return subprocess.CompletedProcess(args, 1, json.dumps(audit), "")

    [task] = security_tasks(Path("."), runner=runner)
    assert task.kind == "security" and task.advisories == ("GHSA-9",)


def test_notices_from_the_builder_use_the_durable_store(tmp_path):
    path = tmp_path / "n.db"
    assert notices.notify(
        "review", "pr-x", "A fix is ready.", path=path, now=time.time()
    )


def test_mains_own_version_of_a_changed_test_runs_against_the_candidate(
    origin, tmp_path
):
    edits = {
        "src/thing.py": "def value():\n    return 2\n",
        "tests/test_old.py": "X = 1\n\n\ndef test_old():\n    assert X == 1\n    assert X < 2\n    assert X > 0\n",
        TEST_FILE: GOOD_TEST,
    }
    sandbox = FakeSandbox(edits)
    assert _builder(origin, tmp_path, sandbox).run([TASK]).outcome == "pr"
    trusted = next(s for s in sandbox.steps if s.name == "trusted-tests")
    repo = next(m.host for m in trusted.mounts if m.container == "/work/repo")
    assert "tests/test_old.py" in trusted.command
    # (the folder is removed after the run; the command proves which files ran)
    assert repo != next(
        m.host for m in sandbox.steps[0].mounts if m.container == "/work/repo"
    )
    root = tmp_path / "fail"
    root.mkdir()
    outcome = _builder(origin, root, FakeSandbox(edits, fail={"trusted-tests"})).run(
        [TASK]
    )
    assert outcome.outcome == "failed_gates" and "trusted-tests" in outcome.detail


def test_parse_audit_never_reads_a_bad_scan_as_clean():
    from jarvis.improvement.builder import parse_audit

    assert not parse_audit(None).ok
    assert not parse_audit("not json").ok
    assert not parse_audit("{}").ok
    assert not parse_audit('{"dependencies": []}').ok
    assert not parse_audit('{"dependencies": [{"name": "a", "version": "1"}]}').ok
    clean = '{"dependencies": [{"name": "a", "version": "1", "vulns": []}, {"name": "jarvis", "skip_reason": "local"}]}'
    assert parse_audit(clean, ["a", "jarvis"]).ok
    missing = parse_audit(clean, ["a", "jarvis", "Other_Lib"])
    assert not missing.ok and "other-lib" in missing.problem
    found = parse_audit(
        '{"dependencies": [{"name": "a", "version": "1", "vulns": [{"id": "X-1", "fix_versions": ["2"]}]}]}'
    )
    assert found.ok and found.ids == {"X-1"}


def test_malformed_or_incomplete_rescan_fails_qualification(origin, tmp_path):
    for i, audit in enumerate(
        (
            "{not json",
            {"dependencies": [{"name": "other", "version": "1", "vulns": []}]},
        )
    ):
        root = tmp_path / f"a{i}"
        root.mkdir()
        outcome = _builder(origin, root, FakeSandbox(audit=audit)).run([TASK])
        assert (
            outcome.outcome == "failed_gates"
            and "vulnerability rescan" in outcome.detail
        )


def test_never_publishes_as_the_owner(origin, tmp_path):
    sandbox = FakeSandbox()
    publisher = FakePublisher(login="o", owner="o")
    outcome = _builder(origin, tmp_path, sandbox, publisher=publisher).run([TASK])
    assert outcome.outcome == "failed" and "owner" in outcome.detail
    assert sandbox.steps == [] and publisher.pushed == []


def test_github_publisher_identity_push_and_token_handling(tmp_path):
    from jarvis.improvement.builder import GitHubPublisher, PublishError

    calls = []

    def http(method, path, body=None):
        calls.append((method, path))
        if path == "/user":
            return 200, {"login": state["login"]}
        if path == "/repos/o/r":
            return 200, {"owner": {"login": "o"}}
        if "/git/ref/heads/" in path:
            return 200, {"object": {"sha": state["remote"]}}
        return 404, None

    seen = {}

    def git(args, *, cwd=None, timeout=0, env=None):
        seen["args"], seen["env"] = args, env
        return subprocess.CompletedProcess(args, 0, "", "")

    state = {"login": "o", "remote": "c" * 40}
    publisher = GitHubPublisher("o/r", "SECRET-TOKEN", git=git, http=http)
    with pytest.raises(PublishError):
        publisher.verify_identity()
    state["login"] = "jarvis-builder-bot"
    assert publisher.verify_identity() == "jarvis-builder-bot"
    publisher.push(tmp_path, "c" * 40, "jarvis/fix/x")
    assert "SECRET-TOKEN" not in " ".join(seen["args"])
    assert "SECRET-TOKEN" not in str(seen["env"])  # only its base64 form, in env
    state["remote"] = "d" * 40
    with pytest.raises(PublishError):
        publisher.push(tmp_path, "c" * 40, "jarvis/fix/x")
    with pytest.raises(PublishError):
        GitHubPublisher("o/r", "", http=http).verify_identity()


def test_acceptance_run_publishes_and_withdraws_without_a_notice(origin, tmp_path):
    from jarvis.improvement.builder import ACCEPTANCE_TASK

    edits = {
        "src/jarvis/acceptance_probe.py": "def double(value):\n    return value * 2\n",
        "tests/test_acceptance_probe.py": "def test_double():\n    from jarvis.acceptance_probe import double\n\n    assert double(3) == 6\n",
    }
    publisher = FakePublisher()
    builder = _builder(origin, tmp_path, FakeSandbox(edits), publisher=publisher)
    outcome = builder.run_task(ACCEPTANCE_TASK, acceptance=True)
    assert outcome.outcome == "pr", outcome
    assert publisher.withdrawn and publisher.pushed[0][1].startswith(
        "jarvis/acceptance/"
    )
    assert publisher.opened[0][1].startswith("[builder acceptance")
    assert builder.notes == []


def test_acceptance_is_bound_to_the_builder_version_and_image(
    tmp_path, monkeypatch, capsys
):
    from jarvis.improvement import builder as module

    repo = tmp_path / "repo"
    for entry in module.BUILDER_FILES:
        target = repo / entry
        if entry.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            (target / "Dockerfile").write_text("FROM x\n")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("v1\n")
    root = tmp_path / "root"
    root.mkdir()
    version = module.builder_version(repo)
    (root / module.ACCEPTANCE_REPORT).write_text(
        json.dumps({"passed": True, "builder_version": version, "image": "img:1"})
    )
    assert module.acceptance_matches(root, repo, "img:1") == (True, "")
    assert not module.acceptance_matches(root, repo, "img:2")[0]
    (repo / "src/jarvis/improvement/privacy.py").write_text("v2\n")
    ok, why = module.acceptance_matches(root, repo, "img:1")
    assert not ok and "changed" in why
    # Activated but not requalified: the scheduled run pauses and tells the owner once.
    (root / module.ACTIVATION_FILE).write_text("x")
    monkeypatch.setattr(module, "builder_root", lambda: root)
    monkeypatch.setattr(module, "_improvement_dir", lambda: root)
    monkeypatch.setattr(module.DockerSandbox, "image", "img:1", raising=False)
    told = []
    monkeypatch.setattr(module.notices, "notify", lambda *a, **k: told.append(a))
    assert module.main(["run", "--repo", str(repo)]) == 0
    assert "Paused" in capsys.readouterr().out and told[0][1] == "builder-requalify"


def test_privacy_canary_passes(tmp_path):
    from jarvis.improvement.builder import privacy_canary

    assert privacy_canary(tmp_path) == []


def test_the_patch_survives_windows_newline_translation(origin, tmp_path, monkeypatch):
    """CI on Windows, 25 Dec: writing the patch in text mode turned its "\\n"
    into "\\r\\n" and the qualified change no longer applied. Text writes
    behave like Windows here; the run must still succeed."""

    real = Path.write_text

    def windows_text(self, data, encoding=None, errors=None, newline=None):
        return real(self, data.replace("\n", "\r\n"), encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "write_text", windows_text)
    outcome = _builder(origin, tmp_path, FakeSandbox()).run([TASK])
    assert outcome.outcome == "pr", outcome
