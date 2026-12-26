"""The operator: background goal loop over JARVIS's governed desktop steps.

Path under test: OperatorTask -> GovernedSteps -> DesktopSession -> the
capability runtime (Authority, permits, audit; real OPA in ``spoken``) ->
DesktopInteractExecutor -> HcuDesktopEngine -> fake HCU daemon. The brain is
scripted; no network.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, date, datetime

import pytest
from tests import test_desktop_engine_integration as desktop_world

from jarvis.operator.brain import (
    BrainError,
    BrainReply,
    GeminiOperatorBrain,
    SpendLedger,
    SpendLimitReached,
    cost_usd,
)
from jarvis.operator.service import OperatorService, operator_enabled
from jarvis.operator.steps import GovernedSteps
from jarvis.operator.task import OperatorTask, parse_actions
from jarvis.voice.desktop_tool import DesktopContext


@pytest.fixture
def world(monkeypatch):
    daemon = desktop_world.FakeHcuDaemon(
        desktop_world.notepad(),
        desktop_world.calculator(),
        desktop_world.chat(),
        desktop_world.lookalike(),
        active="w1",
    )
    return desktop_world._world(monkeypatch, daemon, desktop_world.RecordingAuthority())


@pytest.fixture(params=["spoken", "session"])
def spoken(request, monkeypatch, tmp_path):
    """Real Authority + OPA, hands-free: consequential steps need a spoken yes."""

    import types
    from pathlib import Path

    opa = os.environ.get("JARVIS_TEST_OPA_BINARY") or "/home/claude/opa"
    if not Path(opa).is_file():
        pytest.skip("real OPA binary not available")
    from jarvis.authority import verifier as verifier_module
    from jarvis.authority.session import AuthoritySession
    from jarvis.capabilities import authority_bridge

    def no_hello(*_args, **_kwargs):
        raise AssertionError("Windows Hello must not be used in spoken mode")

    monkeypatch.setenv("JARVIS_OWNER_VERIFICATION", request.param)
    monkeypatch.setenv("JARVIS_OPA_PATH", opa)
    monkeypatch.setenv("JARVIS_AUTHORITY_AUDIT_DB", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setattr(verifier_module.WindowsHelloVerifier, "verify", no_hello)
    session = AuthoritySession(
        session_id="wts:1",
        windows_session_id=1,
        windows_user_sid_hash="owner",
        active_unlocked=True,
        generation=0,
        created_at_monotonic=1.0,
    )
    broker = authority_bridge.CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(
            current_session=lambda: session, close=lambda: None
        )
    )
    daemon = desktop_world.FakeHcuDaemon(
        desktop_world.notepad(),
        desktop_world.calculator(),
        desktop_world.chat(),
        active="w1",
    )
    yield desktop_world._world(monkeypatch, daemon, broker)
    broker.close()


class ScriptedBrain:
    model = "gemini-3.8-flash"

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.images: list = []

    def ask(self, system, text, image):
        self.prompts.append(text)
        self.images.append(image)
        if not self.replies:
            return BrainReply(
                json.dumps({"actions": [{"action": "fail", "reason": "script over"}]})
            )
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply(text)
        return BrainReply(json.dumps(reply), 100, 10, 0.0, 0.001)


def _task(world, brain, goal="Type hello in Notepad", **kwargs):
    said: list[str] = []

    async def announce(text):
        said.append(text)

    steps = GovernedSteps(world.tools._runtime, goal)
    task = OperatorTask(goal, brain, steps, announce=announce, **kwargs)
    return task, said, steps


@pytest.mark.asyncio
async def test_operator_opens_types_and_finishes_with_evidence_on_screen(world):
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "open_app", "app": "Notepad"}]},
            {"actions": [{"action": "type", "element": "r2", "text": "hello"}]},
            {
                "actions": [
                    {"action": "done", "summary": "Typed hello.", "evidence": "hello"}
                ]
            },
        ]
    )
    task, said, _ = _task(world, brain)
    report = await task.run()
    assert report.state == "done", (report, brain.prompts[-1])
    assert said == ["Typed hello."]
    assert world.daemon.windows["w1"].elements[0]["value"] == "hello"
    # Each step went through Authority, and the brain saw the real controls.
    assert world.authority.events.count("authorize:desktop_interact") >= 3
    assert '"name": "Text editor"' in brain.prompts[1]
    assert report.brain_calls == 3 and report.cost_usd == pytest.approx(0.003)


@pytest.mark.asyncio
async def test_done_without_visible_evidence_is_not_accepted(world):
    claim = {
        "actions": [
            {"action": "done", "summary": "Sent it.", "evidence": "message delivered"}
        ]
    }
    brain = ScriptedBrain(
        [{"actions": [{"action": "open_app", "app": "Notepad"}]}, claim, claim, claim]
    )
    task, said, _ = _task(world, brain)
    report = await task.run()
    assert report.state == "unconfirmed"
    assert "could not confirm" in said[-1]
    assert "NOT ACCEPTED" in brain.prompts[2]


@pytest.mark.asyncio
async def test_owner_words_during_the_task_reach_the_next_decision(world):
    task = None

    def first(_text):
        task.steer("actually type bye instead")
        return {"actions": [{"action": "open_app", "app": "Notepad"}]}

    brain = ScriptedBrain(
        [
            first,
            {"actions": [{"action": "type", "element": "r2", "text": "bye"}]},
            {
                "actions": [
                    {"action": "done", "summary": "Typed bye.", "evidence": "bye"}
                ]
            },
        ]
    )
    task, _, _ = _task(world, brain)
    report = await task.run()
    assert "OWNER SAID: actually type bye instead" in brain.prompts[1]
    assert report.state == "done"


@pytest.mark.asyncio
async def test_stop_ends_the_goal_before_the_next_step(world):
    task = None

    def first(_text):
        task.stop()
        return {"actions": [{"action": "open_app", "app": "Notepad"}]}

    brain = ScriptedBrain([first])
    task, said, _ = _task(world, brain)
    report = await task.run()
    assert report.state != "done" and said == []
    assert world.daemon.inputs == []


@pytest.mark.asyncio
async def test_brain_outage_is_reported_once_not_retried_forever(world):
    brain = ScriptedBrain([BrainError("503 high demand")] * 3)
    task, said, _ = _task(world, brain)
    report = await task.run()
    assert report.state == "failed" and "not answering" in said[-1]


@pytest.mark.asyncio
async def test_spend_limit_stops_the_goal_and_says_why(world):
    brain = ScriptedBrain(
        [SpendLimitReached("today's operator limit of Rs 50 is used up")]
    )
    task, said, _ = _task(world, brain)
    report = await task.run()
    assert report.state == "failed" and "limit" in said[-1]


@pytest.mark.asyncio
async def test_enter_waits_for_the_owners_spoken_yes(spoken):
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "open_app", "app": "Fictional Chat"}]},
            {
                "thought": "Type the message and send it",
                "actions": [
                    {"action": "type", "element": "r20", "text": "see you"},
                    {"action": "press_keys", "keys": "ENTER"},
                ],
            },
            {
                "actions": [
                    {"action": "done", "summary": "Sent.", "evidence": "see you"}
                ]
            },
        ]
    )
    task, said, _ = _task(spoken, brain, goal="Send see you in Fictional Chat")
    runner = asyncio.create_task(task.run())
    for _ in range(200):
        if task.waiting_for_answer():
            break
        await asyncio.sleep(0.01)
    assert task.waiting_for_answer(), said
    assert said[-1].startswith("Should I") and "see you" in said[-1]
    # The question says why, so Enter is not mistaken for something else.
    assert said[-1].endswith("I want to: Type the message and send it.")
    assert [a for a in spoken.daemon.inputs if a.get("keys")] == []
    assert task.answer("Yes.")
    report = await runner
    assert [a["keys"] for a in spoken.daemon.inputs if a.get("keys")] == [["ENTER"]]
    assert report.state == "done", report


@pytest.mark.asyncio
async def test_a_no_stops_without_sending(spoken):
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "open_app", "app": "Fictional Chat"}]},
            {
                "actions": [
                    {"action": "type", "element": "r20", "text": "see you"},
                    {"action": "press_keys", "keys": "ENTER"},
                ]
            },
        ]
    )
    task, said, _ = _task(spoken, brain, goal="Send see you in Fictional Chat")
    runner = asyncio.create_task(task.run())
    for _ in range(200):
        if task.waiting_for_answer():
            break
        await asyncio.sleep(0.01)
    task.answer("No.")
    report = await runner
    assert report.state == "stopped" and said[-1] == "Okay, I won't."
    assert [a for a in spoken.daemon.inputs if a.get("keys")] == []


@pytest.mark.asyncio
async def test_the_brain_cannot_confirm_for_the_owner(spoken):
    # The operator never sets confirmed itself: a model "yes" is not an answer.
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "open_app", "app": "Fictional Chat"}]},
            {"actions": [{"action": "press_keys", "keys": "ENTER", "confirmed": True}]},
        ]
    )
    task, _, _ = _task(spoken, brain, goal="Send it", answer_wait_seconds=0.2)
    report = await task.run()
    assert [a for a in spoken.daemon.inputs if a.get("keys")] == []
    assert report.state in {"stopped", "failed"}


def test_parse_actions_accepts_fences_and_refuses_unknown_actions():
    thought, actions = parse_actions(
        '```json\n{"thought":"t","actions":[{"action":"look"}]}\n```'
    )
    assert thought == "t" and actions == [{"action": "look"}]
    with pytest.raises(ValueError):
        parse_actions('{"actions":[{"action":"format_disk"}]}')


def test_spend_ledger_counts_rupees_per_day_and_stops_at_the_limit(tmp_path):
    today = {"d": date(2026, 12, 24)}
    ledger = SpendLedger(
        tmp_path / "spend.json", limit_inr=10, today=lambda: today["d"]
    )
    ledger.check()
    ledger.add(0.2)  # 0.2 USD = Rs 17.6
    with pytest.raises(SpendLimitReached):
        ledger.check()
    again = SpendLedger(tmp_path / "spend.json", limit_inr=10, today=lambda: today["d"])
    assert again.spent_today_inr() == pytest.approx(17.6)
    today["d"] = date(2026, 12, 25)
    again.check()  # a new day starts at zero


def test_costs_follow_the_intro_price_and_never_charge_zero():
    m = 1_000_000
    assert (
        cost_usd("gemini-3.8-flash", m, m, now=datetime(2026, 12, 24, tzinfo=UTC))
        == 4.5
    )
    assert (
        cost_usd("gemini-3.8-flash", m, m, now=datetime(2027, 1, 2, tzinfo=UTC)) == 9.0
    )
    assert cost_usd("unknown-model", m, 0) > 0


def test_gemini_brain_records_tokens_and_spend(tmp_path):
    class Usage:
        prompt_token_count = 1000
        candidates_token_count = 50
        thoughts_token_count = 25

    class Response:
        text = '{"actions":[{"action":"look"}]}'
        usage_metadata = Usage()

    class Models:
        def generate_content(self, **kwargs):
            self.kwargs = kwargs
            return Response()

    client = type("Client", (), {"models": Models()})()
    ledger = SpendLedger(tmp_path / "s.json", limit_inr=50)
    brain = GeminiOperatorBrain(api_key="k", ledger=ledger, client=client)
    reply = brain.ask("sys", "goal", ("image/png", b"\x89PNG"))
    assert reply.input_tokens == 1000 and reply.output_tokens == 75
    assert ledger.spent_today_inr() > 0
    assert client.models.kwargs["model"] == "gemini-3.8-flash"


def test_enter_is_safe_only_in_a_well_seen_window_without_send_controls():
    context = DesktopContext()
    few = [{"ref": f"r{i}", "name": f"Item {i}"} for i in range(1, 4)]
    context.observed(few, "s", True)
    assert context.newline_safe() and not context.enter_safe()
    many = [{"ref": f"r{i}", "name": f"Item {i}"} for i in range(1, 8)]
    context.observed(many, "s", True)
    assert context.enter_safe()
    context.observed([*many, {"ref": "r9", "name": "Send"}], "s", True)
    assert not context.enter_safe()
    context.observed(many, "s", False)
    assert not context.enter_safe()


@pytest.mark.asyncio
async def test_service_runs_one_goal_and_keeps_messages_for_the_next_session(world):
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "open_app", "app": "Notepad"}]},
            {
                "actions": [
                    {
                        "action": "done",
                        "summary": "Notepad is open.",
                        "evidence": "Notepad",
                    }
                ]
            },
        ]
    )
    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: brain)
    assert service.start("Open Notepad")["status"] == "started"
    joined = service.start("Also open Calculator")
    assert joined["status"] == "added_to_current_task"
    assert "Also open Calculator" in service._task._owner_said
    await asyncio.wait_for(service._runner, 5)
    assert service.status()["status"] == "done"
    heard: list[str] = []

    async def speaker(text):
        heard.append(text)

    service.attach_speaker(speaker)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert heard == ["Notepad is open."]


def test_operator_is_off_unless_turned_on():
    assert not operator_enabled({})
    assert operator_enabled({"JARVIS_OPERATOR": "on"})


@pytest.mark.asyncio
async def test_voice_tools_pass_the_owners_own_words_and_return_at_once(world):
    from jarvis.operator.service import configure_operator
    from jarvis.voice.operator_tools import OperatorAgentTools

    gate = asyncio.Event()

    def slow(_text):
        return {"actions": [{"action": "pause", "seconds": 0.2}]}

    brain = ScriptedBrain([slow] * 50)
    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: brain)
    configure_operator(service)
    try:
        tools = OperatorAgentTools(world.conversation)
        ctx = world.utter("Open Notepad and type hello")
        started = await tools.operator_start(ctx, goal="type hello in Notepad")
        assert started["status"] == "started"
        assert service.busy()
        assert service._task.goal.startswith("Open Notepad and type hello")
        assert "JARVIS understood this as: type hello in Notepad" in service._task.goal
        ctx = world.utter("no, type bye")
        steered = await tools.operator_steer(ctx)
        assert steered["status"] == "steered"
        assert service._task._owner_said[-1] == "no, type bye"
        ctx = world.utter("stop it")
        assert (await tools.operator_stop(ctx))["status"] == "stopping"
        await asyncio.wait_for(service._runner, 5)
        assert not service.busy()
        gate.set()
    finally:
        configure_operator(None)


@pytest.mark.asyncio
async def test_an_answer_reaches_the_operator_from_the_transcript_itself(world):
    from jarvis.conversation import ConversationRole

    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: None)
    task, _, _ = _task(world, ScriptedBrain([]))
    service._task = task
    service._runner = asyncio.get_running_loop().create_future()  # busy
    asker = asyncio.create_task(task._ask_owner("Which Akash?"))
    await asyncio.sleep(0)
    world.conversation.begin_user_activity()
    world.conversation.end_user_activity()
    turn = world.conversation.accept_turn(ConversationRole.USER, "Akash Singh Thakur")
    service.observe_turn(turn)
    assert await asyncio.wait_for(asker, 2) == "Akash Singh Thakur"
    service._runner.cancel()


def test_with_the_operator_on_live_gets_goal_tools_not_step_clicking(world):
    from jarvis.operator.service import configure_operator
    from jarvis.voice.agent import build_instructions
    from jarvis.voice.capability_tools import LocalReadAgentTools

    configure_operator(None)
    off = [
        t.__name__
        for t in LocalReadAgentTools(world.tools._runtime, world.conversation).tools
    ]
    assert "operate_app" in off and "operator_start" not in off
    configure_operator(
        OperatorService(runtime=world.tools._runtime, brain_factory=lambda: None)
    )
    try:
        on = [
            t.__name__
            for t in LocalReadAgentTools(world.tools._runtime, world.conversation).tools
        ]
        assert (
            "operator_start" in on
            and "operator_steer" in on
            and "operate_app" not in on
        )
        assert "Working on the computer" in build_instructions()
    finally:
        configure_operator(None)


def test_daily_defaults_turn_the_operator_on_only_with_engine_and_paid_key(tmp_path):
    from jarvis.voice.daily_defaults import apply_daily_defaults

    binary = tmp_path / "HCU" / "bin" / "computer-use.exe"
    binary.parent.mkdir(parents=True)
    binary.write_text("x")
    env = {"JARVIS_GEMINI_PAID_API_KEY": "k"}
    applied = apply_daily_defaults(environ=env, machine={}, home=tmp_path)
    assert applied.get("JARVIS_OPERATOR") == "on"
    env = {}
    assert "JARVIS_OPERATOR" not in apply_daily_defaults(
        environ=env, machine={}, home=tmp_path
    )
    env = {"JARVIS_GEMINI_PAID_API_KEY": "k", "JARVIS_OPERATOR": "off"}
    assert "JARVIS_OPERATOR" not in apply_daily_defaults(
        environ=env, machine={}, home=tmp_path
    )


@pytest.mark.asyncio
async def test_the_wake_stays_open_while_the_operator_works():
    """Owner PC test 24 Dec: the wake closed after 15 s while the operator was
    still typing, so its result was never spoken."""
    from types import SimpleNamespace

    from jarvis.operator.service import configure_operator
    from jarvis.voice.canonical_active_speaker_runtime import (
        CanonicalActiveSpeakerRuntimeController,
    )

    runtime = object.__new__(CanonicalActiveSpeakerRuntimeController)
    runtime._standby_requested = False
    runtime._session_ready_for_inactivity = True
    runtime._agent_state = "listening"
    runtime._user_is_speaking = False
    runtime._personal_context = None
    runtime._timeout_handle = None
    runtime._session_conversation = None
    runtime._project_turns = None
    runtime._active_end = asyncio.Event()
    busy = [True]
    configure_operator(SimpleNamespace(busy=lambda: busy[0]))
    try:
        runtime._arm_timeout(0.01)
        await asyncio.sleep(0.05)
        assert not runtime._active_end.is_set()
        busy[0] = False
        await asyncio.sleep(0.05)
        assert runtime._active_end.is_set()
    finally:
        configure_operator(None)


@pytest.mark.asyncio
async def test_what_the_owner_says_during_the_task_reaches_the_brain(world):
    """Owner PC test 24 Dec: "Now close WhatsApp" was done by the voice side
    while the operator, unaware, reopened WhatsApp to check its work."""
    from jarvis.conversation import ConversationRole

    service = None

    def first(_text):
        world.conversation.begin_user_activity()
        world.conversation.end_user_activity()
        turn = world.conversation.accept_turn(
            ConversationRole.USER, "Now close WhatsApp."
        )
        service.observe_turn(turn)
        return {"actions": [{"action": "open_app", "app": "Notepad"}]}

    brain = ScriptedBrain(
        [
            first,
            {"actions": [{"action": "done", "summary": "ok", "evidence": "Notepad"}]},
        ]
    )
    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: brain)
    service.start("Open Notepad")
    await asyncio.wait_for(service._runner, 5)
    assert (
        "OWNER SAID TO JARVIS (JARVIS may already be handling it): Now close WhatsApp."
        in (brain.prompts[1])
    )


def test_evidence_survives_an_ocr_slip_but_not_a_different_message():
    from jarvis.operator.task import _norm, evidence_seen

    seen = _norm("Akash Singh Thakur aur bhai kahan h0? 5:53 PM")
    assert evidence_seen(_norm("aur bhai kahan ho?"), seen)
    assert not evidence_seen(_norm("see you tomorrow at office"), seen)
    assert not evidence_seen(_norm("hi"), _norm("this"))


@pytest.mark.asyncio
async def test_stop_the_game_is_work_when_nothing_is_running(world, monkeypatch):
    """Owner PC, 26 Dec: "Stop the game in Vodka" was answered twice with "The
    background task has been stopped" while the game kept running."""

    from jarvis.operator.service import configure_operator
    from jarvis.voice.operator_tools import (
        OperatorAgentTools,
        names_something_to_stop,
    )

    for words in ("Stop it.", "okay cancel that task", "रुको", "stop working on it"):
        assert not names_something_to_stop(words), words
    for words in ("Stop the game in Vodka.", "Okay, then stop the game from Vodka."):
        assert names_something_to_stop(words), words

    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: None)
    started = []
    monkeypatch.setattr(
        service,
        "start",
        lambda goal: started.append(goal) or {"ok": True, "status": "started"},
    )
    configure_operator(service)
    try:
        tools = OperatorAgentTools(world.conversation)
        idle = await tools.operator_stop(world.utter("stop it"))
        assert (idle["ok"], idle["status"]) == (False, "nothing_running")
        result = await tools.operator_stop(world.utter("Stop the game in Vodka."))
        assert result["status"] == "started"
        assert "Nothing is stopped yet" in result["guidance"]
        assert started == ["Stop the game in Vodka."]
    finally:
        configure_operator(None)


@pytest.mark.asyncio
async def test_words_before_the_question_was_heard_do_not_answer_it(world):
    from jarvis.conversation import ConversationRole

    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: None)
    task, _, _ = _task(world, ScriptedBrain([]))
    task._announce = service._say
    service._task = task
    service._runner = asyncio.get_running_loop().create_future()  # busy
    heard = asyncio.Event()

    async def speaker(_text):
        await heard.wait()
        return True

    def owner(words):
        world.conversation.begin_user_activity()
        world.conversation.end_user_activity()
        service.observe_turn(
            world.conversation.accept_turn(ConversationRole.USER, words)
        )

    service.attach_speaker(speaker)
    asker = asyncio.create_task(task._ask_owner("Which game?"))
    await asyncio.sleep(0.01)
    owner("are you working on something?")
    await asyncio.sleep(0.01)
    assert not asker.done()
    assert task._heard == ["are you working on something?"]
    heard.set()
    await asyncio.sleep(0.01)
    owner("GTSX")
    assert await asyncio.wait_for(asker, 2) == "GTSX"
    service._runner.cancel()


@pytest.mark.asyncio
async def test_a_plain_command_does_not_wait_for_the_operator(world, monkeypatch):
    from jarvis.operator.service import configure_operator
    from jarvis.voice import hands_goal_tools
    from jarvis.voice.operator_tools import OperatorAgentTools

    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: None)
    started, ran, answer = [], [], ["Done."]
    monkeypatch.setattr(
        service, "start", lambda goal: started.append(goal) or {"ok": True}
    )

    async def plain(turn):
        ran.append(turn.text)
        return answer[0]

    monkeypatch.setattr(hands_goal_tools, "plain_command_for", lambda _sid: plain)
    configure_operator(service)
    try:
        tools = OperatorAgentTools(world.conversation)
        done = await tools.operator_start(world.utter("close Notepad"), "close it")
        assert (done["status"], ran, started) == ("done", ["close Notepad"], [])
        # Not possible that way, or not a plain command: the operator's work.
        answer[0] = "I couldn't do that: no window."
        await tools.operator_start(world.utter("close Notepad"), "close Notepad")
        await tools.operator_start(world.utter("open Notepad"), "open Notepad")
        await tools.operator_start(world.utter("play some music for me"), "music")
        assert len(started) == 3 and len(ran) == 2
    finally:
        configure_operator(None)
