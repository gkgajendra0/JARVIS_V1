"""Three-day watch, objective rollback with safeguards, and owner notices."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from jarvis.improvement import notices
from jarvis.improvement.deployments import Deployments
from jarvis.improvement.guard import ProductionGuard
from jarvis.improvement.watch import evaluate

DAY = 86_400.0


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Repo:
    def __init__(self, sha, clean=True, fail_reset=False):
        self.sha, self.clean, self.fail_reset = sha, clean, fail_reset
        self.resets = []

    def local_sha(self):
        return self.sha

    def is_clean(self):
        return self.clean

    def reset_hard(self, sha):
        if self.fail_reset:
            raise subprocess.CalledProcessError(1, "git")
        self.resets.append(sha)
        self.sha = sha


def _guard(tmp_path, repo, clock, *, scoreboard=lambda _root: True):
    said = []

    def notify(kind, key, text):
        said.append((kind, key, text))
        return True

    deployments = Deployments(tmp_path / "deployments.json", clock=clock)
    guard = ProductionGuard(
        repo,
        tmp_path,
        deployments=deployments,
        scoreboard=scoreboard,
        notify=notify,
        log=lambda *_: None,
    )
    return guard, said


def _run_version(guard, repo, sha):
    repo.sha = sha
    rolled = guard.before_start()
    if not rolled:
        guard.started()
    return rolled


def test_a_version_failing_its_scoreboard_rolls_back_to_the_working_one(tmp_path):
    clock, repo = Clock(), Repo("good")
    guard, said = _guard(tmp_path, repo, clock)
    assert _run_version(guard, repo, "good") == ""
    clock.now += 3600
    guard._scoreboard = lambda _root: False
    assert _run_version(guard, repo, "bad") == "good"
    assert repo.resets == ["good"]
    assert said[-1][0] == "critical" and "rolled JARVIS back" in said[-1][2]
    state = json.loads((tmp_path / "deployments.json").read_text())
    assert state["current"] == "good"
    assert {v["sha"]: v["status"] for v in state["versions"]}["bad"] == "rolled_back"


def test_a_crash_loop_rolls_back_once_and_never_twice(tmp_path):
    clock, repo = Clock(), Repo("good")
    guard, said = _guard(tmp_path, repo, clock)
    _run_version(guard, repo, "good")
    clock.now += 3600
    _run_version(guard, repo, "bad")
    assert guard.exited() == "" and guard.exited() == ""
    clock.now += 60
    assert guard.exited() == "good"
    # The owner updates to the same version again; it crashes again: reported, not rolled back.
    _run_version(guard, repo, "bad")
    for _ in range(3):
        clock.now += 10
        rolled = guard.exited()
    assert rolled == "" and repo.resets == ["good"]
    assert "rolled it back once already" in said[-1][2]


def test_three_failed_starts_roll_back(tmp_path):
    clock, repo = Clock(), Repo("good")
    guard, _ = _guard(tmp_path, repo, clock)
    _run_version(guard, repo, "good")
    repo.sha = "bad"
    for _ in range(3):
        assert guard.before_start() == ""
        guard.start_failed()
    assert guard.before_start() == "good"


def test_safeguards_no_rollback_outside_the_window_without_a_target_or_with_local_changes(
    tmp_path,
):
    clock, repo = Clock(), Repo("first")
    guard, said = _guard(tmp_path, repo, clock, scoreboard=lambda _root: False)
    # No earlier working version.
    assert _run_version(guard, repo, "first") == ""
    assert "no earlier working version" in said[-1][2]

    clock2, repo2 = Clock(), Repo("good")
    guard2, said2 = _guard(tmp_path / "b", repo2, clock2)
    _run_version(guard2, repo2, "good")
    clock2.now += 60
    repo2.clean = False
    guard2._scoreboard = lambda _root: False
    assert _run_version(guard2, repo2, "bad") == ""
    assert "uncommitted changes" in said2[-1][2] and repo2.resets == []

    clock3, repo3 = Clock(), Repo("good")
    guard3, said3 = _guard(tmp_path / "c", repo3, clock3)
    _run_version(guard3, repo3, "good")
    _run_version(guard3, repo3, "new")
    clock3.now += 3.5 * DAY  # past the watch
    for _ in range(3):
        clock3.now += 1
        assert guard3.exited() == ""
    assert "past its watch period" in said3[-1][2]


def test_an_unknown_scoreboard_result_never_rolls_back(tmp_path):
    clock, repo = Clock(), Repo("good")
    guard, said = _guard(tmp_path, repo, clock)
    _run_version(guard, repo, "good")
    guard._scoreboard = lambda _root: None  # crashed or timed out: not proof
    assert _run_version(guard, repo, "new") == "" and said == []


def test_the_scoreboard_runs_once_per_version(tmp_path):
    runs = []
    clock, repo = Clock(), Repo("v1")
    guard, _ = _guard(
        tmp_path, repo, clock, scoreboard=lambda root: runs.append(root) or True
    )
    _run_version(guard, repo, "v1")
    _run_version(guard, repo, "v1")
    assert len(runs) == 1


def test_the_watch_reports_regressions_and_tells_the_owner_once_at_the_end(tmp_path):
    from jarvis.improvement.deployments import Version

    start = 10 * DAY
    version = Version(sha="abc1234def", first_seen=start)

    def incident(title, times):
        return SimpleNamespace(
            title=title,
            created_at_epoch=times[0],
            evidence=[
                SimpleNamespace(occurred_at_epoch=t, reference="x") for t in times
            ],
        )

    incidents = [
        incident("Hands task failed", [start - 3 * DAY]),
        incident("Operator goal failed", [start + h * 3600 for h in range(1, 7)]),
    ]
    log = tmp_path / "jarvis.jsonl"
    rows = []
    for i in range(12):
        rows.append(
            {
                "timestamp": start - DAY + i,
                "event": f"Perf stages | scope=voice_turn | total_ms={2000 + i}",
            }
        )
        rows.append(
            {
                "timestamp": start + DAY + i,
                "event": f"Perf stages | scope=voice_turn | total_ms={3000 + i}",
            }
        )
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    report = evaluate(version, incidents, log, now=start + 3 * DAY + 60)
    text = " | ".join(report.findings)
    assert "new recurring problem: Operator goal failed (6 times)" in text
    assert "spoken replies got slower" in text
    assert report.complete and "Findings:" in report.markdown()

    clock, repo = Clock(start + 3 * DAY + 60), Repo("abc1234def")
    guard, said = _guard(tmp_path / "g", repo, clock)
    guard.deployments.versions[version.sha] = version
    guard.sha = version.sha
    guard.refresh_watch(incidents, tmp_path / "out", log)
    guard.refresh_watch(incidents, tmp_path / "out", log)
    assert [k for k, *_ in said] == ["intervention"]
    assert (tmp_path / "out" / "watch.md").is_file()


def test_a_quiet_version_is_not_worse():
    from jarvis.improvement.deployments import Version

    report = evaluate(Version(sha="x", first_seen=100 * DAY), [], None, now=101 * DAY)
    assert not report.worse


def test_notices_are_few_deduplicated_and_critical_first(tmp_path):
    path = tmp_path / "notices.json"
    assert notices.notify("review", "fix-a", "A fix is ready.", path=path, now=1)
    assert not notices.notify("review", "fix-a", "A fix is ready.", path=path, now=2)
    notices.notify("intervention", "need-label", "I need your label.", path=path, now=3)
    notices.notify("critical", "rolled", "I rolled back.", path=path, now=4)
    with pytest.raises(ValueError):
        notices.notify("chatty", "x", "hello", path=path)
    first = notices.take_for_wake(path=path, now=10)
    assert [n.kind for n in first] == ["critical", "intervention"]
    assert [n.kind for n in notices.take_for_wake(path=path, now=11)] == ["review"]
    assert notices.take_for_wake(path=path, now=12) == []
    # Delivered recently: not repeated; after a week it may come back.
    assert not notices.notify("review", "fix-a", "again", path=path, now=13)
    assert notices.notify("review", "fix-a", "again", path=path, now=13 + 8 * DAY)
    assert notices.spoken_text(first).startswith("Before we start")


@pytest.mark.asyncio
async def test_notices_are_spoken_only_after_the_first_answer(tmp_path, monkeypatch):
    import asyncio

    from jarvis.conversation import ConversationRole, ConversationSession
    from jarvis.voice.runtime import _deliver_improvement_notices

    path = tmp_path / "notices.json"
    monkeypatch.setattr(notices, "default_notices_path", lambda: path)
    notices.notify("review", "fix-b", "A fix is ready for review.", path=path)
    conversation = ConversationSession()
    conversation.start()
    spoken = []

    async def speak(text):
        spoken.append(text)

    end = asyncio.Event()
    task = asyncio.create_task(_deliver_improvement_notices(conversation, speak, end))
    await asyncio.sleep(0.7)
    assert spoken == []
    conversation.begin_user_activity()
    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "open notepad")
    conversation.accept_turn(ConversationRole.ASSISTANT, "Done.")
    await asyncio.wait_for(task, 5)
    assert spoken and "A fix is ready for review." in spoken[0]
    assert notices.pending(path=path) == []


def test_the_supervisor_consults_the_guard_and_restarts_the_previous_version(
    tmp_path, monkeypatch
):
    from jarvis import dev_supervisor as sup

    calls = []

    class Guard:
        def __init__(self):
            self.exits = iter(["prev1234", ""])

        def before_start(self):
            calls.append("before_start")
            return ""

        def started(self):
            calls.append("started")

        def start_failed(self):
            calls.append("start_failed")

        def exited(self):
            calls.append("exited")
            return next(self.exits)

        def refresh_watch(self, *a):
            return "watch"

    class Process:
        returncode = 3

        def poll(self):
            return 3  # exits at once

    class Control:
        def wait_for_child_ready(self, **_kwargs):
            return None

        def close(self):
            return None

    class Repo:
        def __init__(self, *_a):
            pass

        def current_branch(self):
            return "main"

        def is_clean(self):
            return True

    started = []
    monkeypatch.setattr(sup, "_find_repo_root", lambda: tmp_path)
    monkeypatch.setattr(sup, "GitRepo", Repo)
    monkeypatch.setattr(sup, "VoiceControlServer", Control)
    monkeypatch.setattr(sup, "load_active_release_for_startup", lambda: None)
    monkeypatch.setattr(
        sup, "_build_supervisor_repair_controller", lambda _c: (None, None)
    )
    monkeypatch.setattr(
        sup, "_resume_pending_phase7_deployment", lambda *a: (None, None, None)
    )
    monkeypatch.setattr(
        sup, "_start_jarvis", lambda *a, **k: started.append(a) or Process()
    )
    monkeypatch.setattr(sup, "_stop_jarvis", lambda *a, **k: None)
    guard = Guard()
    monkeypatch.setattr(sup, "_production_guard", lambda repo, root: guard)
    config = sup.DevSupervisorConfig(git_updates_enabled=False, poll_seconds=0.01)
    assert sup.run_supervisor(config) == 0
    # Checked before the start, recorded the start, a crash rolled back and the
    # previous version was started and recorded; the next crash with no
    # rollback fell through to the normal handling.
    assert calls == ["before_start", "started", "exited", "started", "exited"]
    assert len(started) == 2
