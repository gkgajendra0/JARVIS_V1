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
    service, task = _bound_service(world)
    asker = asyncio.create_task(task._ask_owner("Which Arjun?"))
    await asyncio.sleep(0)
    turn = _say_now(world, "Arjun Mehra")
    service.observe_turn(turn, world.conversation)
    assert await asyncio.wait_for(asker, 2) == "Arjun Mehra"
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

    seen = _norm("Arjun Mehra aur bhai kahan h0? 5:53 PM")
    assert evidence_seen(_norm("aur bhai kahan ho?"), seen)
    assert not evidence_seen(_norm("see you tomorrow at office"), seen)
    assert not evidence_seen(_norm("hi"), _norm("this"))


def test_the_brain_client_is_made_once_with_the_shared_tls_context(monkeypatch):
    """Owner PC log 24 Dec: a new client per goal stalled the event loop ~1 s."""
    from google import genai

    from jarvis.operator import brain as brain_module
    from jarvis.voice.gemini_tls import shared_ssl_context

    made = []

    class Client:
        def __init__(self, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr(genai, "Client", Client)
    monkeypatch.setattr(brain_module, "_CLIENTS", {})
    ledger = SpendLedger(None, limit_inr=50)
    GeminiOperatorBrain(api_key="k1", ledger=ledger)
    GeminiOperatorBrain(api_key="k1", ledger=ledger)
    assert len(made) == 1
    options = made[0]["http_options"]
    assert options.client_args["verify"] is shared_ssl_context()
    assert options.async_client_args["ssl"] is shared_ssl_context()


def _bound_service(world, brain=None, speaker=None):
    service = OperatorService(runtime=world.tools._runtime, brain_factory=lambda: None)
    said: list[str] = []

    async def default_speaker(text):
        said.append(text)

    service.attach_speaker(speaker or default_speaker, world.conversation)
    task = OperatorTask(
        "goal",
        brain or ScriptedBrain([]),
        GovernedSteps(world.tools._runtime, "goal"),
        announce=service._say,
        on_question=service._mark_question,
        speech_position=service._speech_position,
    )
    service._task = task
    service._runner = asyncio.get_running_loop().create_future()  # busy
    service.said = said
    return service, task


def _say_now(world, text):
    from jarvis.conversation import ConversationRole

    world.conversation.begin_user_activity()
    world.conversation.end_user_activity()
    return world.conversation.accept_turn(ConversationRole.USER, text)


@pytest.mark.asyncio
async def test_a_yes_begun_before_the_question_never_answers_it(world):
    """Review 25 Dec: a "yes" whose speech began before the question (even if
    its transcript is accepted after it) must not confirm the step."""
    from jarvis.conversation import ConversationRole

    service, task = _bound_service(world)
    world.conversation.begin_user_activity()  # owner starts saying "yes"
    asker = asyncio.create_task(task._ask_owner("Should I press Enter?"))
    await asyncio.sleep(0)
    assert task.waiting_for_answer()
    world.conversation.end_user_activity()
    early = world.conversation.accept_turn(ConversationRole.USER, "yes")
    service.observe_turn(early, world.conversation)
    assert task.waiting_for_answer()
    assert "yes" in task._heard
    # The tool path is bound the same way.
    assert (
        service.steer(
            "yes", conversation=world.conversation, epoch=early.user_activity_epoch
        )["status"]
        == "steered"
    )
    assert task.waiting_for_answer()
    later = _say_now(world, "yes, send it")
    service.observe_turn(later, world.conversation)
    assert await asyncio.wait_for(asker, 2) == "yes, send it"
    service._runner.cancel()


@pytest.mark.asyncio
async def test_an_answer_binds_to_its_own_question_only(world):
    service, task = _bound_service(world)
    first = asyncio.create_task(task._ask_owner("Which Arjun?"))
    await asyncio.sleep(0)
    reply = _say_now(world, "Arjun Mehra")
    second = asyncio.create_task(asyncio.sleep(0))
    service.observe_turn(reply, world.conversation)
    assert await asyncio.wait_for(first, 2) == "Arjun Mehra"
    await second
    asker = asyncio.create_task(task._ask_owner("Should I press Enter?"))
    await asyncio.sleep(0)
    # The earlier reply arriving again (late observer) is not a yes here.
    service.observe_turn(reply, world.conversation)
    assert task.waiting_for_answer()
    asker.cancel()
    service._runner.cancel()


@pytest.mark.asyncio
async def test_unknown_origin_or_other_conversation_never_answers(world):
    from jarvis.conversation import ConversationSession

    service, task = _bound_service(world)
    asker = asyncio.create_task(task._ask_owner("Should I press Enter?"))
    await asyncio.sleep(0)
    turn = _say_now(world, "yes")
    service.observe_turn(turn)  # no conversation: unprovable
    assert task.waiting_for_answer()
    stranger = ConversationSession()
    service.observe_turn(turn, stranger)  # never attached
    assert task.waiting_for_answer()
    assert service.answer("yes")["status"] == "said_before_the_question"
    asker.cancel()
    service._runner.cancel()


@pytest.mark.asyncio
async def test_a_kept_question_is_answerable_only_after_it_is_spoken(world):
    """Asked with no conversation open: the wake request of the next
    conversation is not an answer; speech after the question is."""
    from jarvis.conversation import ConversationRole, ConversationSession

    service, task = _bound_service(world)
    old = world.conversation
    service.detach_speaker(service._speaker)
    asker = asyncio.create_task(task._ask_owner("Which Arjun?"))
    await asyncio.sleep(0)
    assert task.question_mark is None
    fresh = ConversationSession()
    fresh.start()
    spoken = []

    async def speaker(text):
        spoken.append(text)

    fresh.begin_user_activity()  # the wake request, before the kept question
    wake = fresh.accept_turn(ConversationRole.USER, "yes what's up")
    service.attach_speaker(speaker, fresh)
    service.observe_turn(wake, fresh)
    assert task.waiting_for_answer()
    for _ in range(5):
        await asyncio.sleep(0)
    assert spoken == ["Which Arjun?"]
    assert task.question_mark is not None
    service.observe_turn(wake, fresh)
    service.observe_turn(wake, old)  # a stale observer of the old conversation
    assert task.waiting_for_answer()
    fresh.begin_user_activity()
    turn = fresh.accept_turn(ConversationRole.USER, "the first one")
    service.observe_turn(turn, fresh)
    assert await asyncio.wait_for(asker, 2) == "the first one"
    service._runner.cancel()


@pytest.mark.asyncio
async def test_speaking_over_the_question_repeats_it_once(world):
    from jarvis.conversation import ConversationRole

    spoken = []

    async def barge_in_once(text):
        spoken.append(text)
        if len(spoken) == 1:
            world.conversation.begin_user_activity()  # owner talks over it
            world.conversation.end_user_activity()

    service, task = _bound_service(world, speaker=barge_in_once)
    asker = asyncio.create_task(task._ask_owner("Should I press Enter?"))
    await asyncio.sleep(0)
    over = world.conversation.accept_turn(ConversationRole.USER, "yes")
    service.observe_turn(over, world.conversation)
    for _ in range(5):
        await asyncio.sleep(0)
    assert task.waiting_for_answer()
    assert spoken == [
        "Should I press Enter?",
        "Please answer after the question. Should I press Enter?",
    ]
    service.observe_turn(over, world.conversation)  # no second repeat
    await asyncio.sleep(0)
    assert len(spoken) == 2
    answer = _say_now(world, "yes")
    service.observe_turn(answer, world.conversation)
    assert await asyncio.wait_for(asker, 2) == "yes"
    service._runner.cancel()


@pytest.mark.asyncio
async def test_review_case_yes_before_question_with_a_later_clock_is_ignored(world):
    """The reviewer's isolated case: "yes" at 99.7, question at 100.0. Without a
    speech position the turn cannot answer, whatever its timestamp says."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    service, task = _bound_service(world)
    asker = asyncio.create_task(task._ask_owner("Should I press Enter?"))
    await asyncio.sleep(0)
    for at in (99.7, 100.0, 100.3):
        service.observe_turn(
            SimpleNamespace(
                role="user",
                text="yes",
                accepted_at=datetime.fromtimestamp(at, UTC),
                user_activity_epoch=world.conversation.user_activity_epoch or None,
            ),
            world.conversation,
        )
    assert task.waiting_for_answer()
    asker.cancel()
    service._runner.cancel()


@pytest.mark.asyncio
async def test_a_later_conversation_still_needs_speech_evidence(world):
    """Review 25 Dec (second round): a turn from a newer conversation with no
    recorded speech start does not answer, whatever conversation it is."""
    from jarvis.conversation import ConversationRole, ConversationSession

    service, task = _bound_service(world)
    asker = asyncio.create_task(task._ask_owner("Should I press Enter?"))
    await asyncio.sleep(0)
    later = ConversationSession()
    later.start()

    async def speaker(_text):
        return None

    service.attach_speaker(speaker, later)
    typed = later.accept_turn(ConversationRole.USER, "yes")  # no speech start
    assert typed.user_activity_epoch is None
    service.observe_turn(typed, later)
    assert task.waiting_for_answer()
    assert service.answer("yes", conversation=later, epoch=0)["status"] != "answered"
    later.begin_user_activity()
    spoken = later.accept_turn(ConversationRole.USER, "yes")
    service.observe_turn(spoken, later)
    assert await asyncio.wait_for(asker, 2) == "yes"
    service._runner.cancel()


# -- review 25 Dec: operator reliability ------------------------------------------


def _screen(*lines):
    from jarvis.operator.task import Screen

    return Screen("", None, "", tuple(lines))


def test_done_evidence_must_be_real_new_proof():
    from jarvis.operator.task import evidence_lines

    def ok(evidence, screen, goal="Send hi to Arjun", baseline=None, typed=()):
        from jarvis.operator.task import _norm

        return evidence_lines(
            _norm(evidence), screen, goal=goal, baseline=baseline or {}, typed=typed
        )[0]

    # A failure line with the same words is not success.
    assert not ok(
        "your message was sent", _screen(("Your message was not sent. Retry", False))
    )
    assert not ok(
        "file saved successfully",
        _screen(("File could not be saved successfully", False)),
    )
    # Words scattered over the screen are not a phrase.
    assert not ok(
        "meeting invite sent",
        _screen(("Meeting", False), ("Invite", False), ("Sent items", False)),
    )
    # Text still waiting in the message box is not sent.
    assert not ok("on my way", _screen(("on my way", True), ("Message", False)))
    # Only the typed words, and JARVIS cannot see the boxes: unconfirmable.
    assert not ok("on my way", _screen(("on my way", False)), typed=("on my way",))
    # Already on screen before the task: proves nothing new.
    assert not ok(
        "on my way",
        _screen(("on my way", False), ("", True)),
        baseline={"on my way": 1},
        typed=("on my way",),
    )
    # A new sent line, the box empty: proof.
    assert ok(
        "on my way",
        _screen(("on my way", False), ("", True)),
        baseline={"on my way": 0},
        typed=("on my way",),
    )
    # One OCR misread in a 4+ word phrase is tolerated, an inserted word is not.
    assert ok(
        "report saved to documents",
        _screen(("Report saved to Dacuments", False)),
        goal="save the report",
    )
    assert not ok(
        "report saved to documents",
        _screen(("Report not saved to documents", False)),
        goal="save the report",
    )
    # Typing goals (not sending): the text in the editor is the result.
    assert ok("hello", _screen(("hello", True)), goal="Type hello in Notepad")


@pytest.mark.asyncio
async def test_a_stopped_task_always_ends_in_a_final_state(world, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="jarvis.operator.task")
    brain = ScriptedBrain([{"actions": [{"action": "pause", "seconds": 3}]}] * 3)
    task, said, _ = _task(world, brain)
    runner = asyncio.create_task(task.run())
    await asyncio.sleep(0.2)
    task.stop()
    report = await asyncio.wait_for(runner, 5)
    assert report.state == "stopped" and report.finished()
    assert said == []  # stopping is silent
    assert any("Operator finished | state=stopped" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_a_cancelled_task_is_recorded_as_stopped(world):
    brain = ScriptedBrain([{"actions": [{"action": "pause", "seconds": 5}]}])
    task, _, _ = _task(world, brain)
    runner = asyncio.create_task(task.run())
    await asyncio.sleep(0.2)
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner
    assert task.report.state == "stopped"


@pytest.mark.asyncio
async def test_actions_decided_before_a_correction_are_never_carried_out(world):
    holder = {}

    def corrected_while_deciding(_prompt):
        holder["task"].steer("no, open Calculator instead")
        return {
            "actions": [
                {"action": "open_app", "app": "Notepad"},
                {"action": "type", "element": "r2", "text": "hello"},
            ]
        }

    brain = ScriptedBrain([{"actions": [{"action": "look"}]}, corrected_while_deciding])
    task, _, _ = _task(world, brain)
    holder["task"] = task
    report = await task.run()
    assert world.daemon.inputs == []  # nothing typed from the stale decision
    assert any("OWNER CORRECTED YOU" in p for p in brain.prompts)
    assert any("OWNER SAID: no, open Calculator instead" in p for p in brain.prompts)
    assert report.finished()


@pytest.mark.asyncio
async def test_a_step_with_an_unknown_outcome_is_not_repeated_blindly(world):
    calls = []
    unknown = {"ok": False, "status": "outcome_unknown", "execution_outcome": "unknown"}
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "type", "element": "r2", "text": "hi"}]},
            {"actions": [{"action": "type", "element": "r2", "text": "hi"}]},
            {
                "actions": [
                    {
                        "action": "type",
                        "element": "r2",
                        "text": "hi",
                        "retry_after_unknown": "true",
                    }
                ]
            },
        ]
    )
    task, _, steps = _task(world, brain)

    async def step(args):
        if args["action"] == "type":
            calls.append(args)
            return unknown if len(calls) == 1 else {"ok": True, "status": "succeeded"}
        return {"ok": False, "status": "failed"}

    steps.step = step
    await task.run()
    # First attempt unknown; the blind repeat was refused; the explicit retry ran.
    assert len(calls) == 2
    assert any("UNKNOWN outcome" in p for p in brain.prompts)


def test_spend_ledger_fails_closed_and_survives_crashes(tmp_path):
    from datetime import date

    from jarvis.operator.brain import SpendLedger, SpendLimitReached

    path = tmp_path / "operator_spend.json"
    path.write_text("{not json")
    ledger = SpendLedger(path, limit_inr=50, today=lambda: date(2026, 12, 25))
    with pytest.raises(SpendLimitReached):
        ledger.check()  # unreadable never means "nothing spent"
    assert list(tmp_path.glob("operator_spend.json.unreadable-*"))
    tomorrow = SpendLedger(path, limit_inr=50, today=lambda: date(2026, 12, 26))
    tomorrow.check()  # a new day starts from zero as usual
    tomorrow.add(0.01)
    data = json.loads(path.read_text())
    assert data["day"] == "2026-12-26" and data["spent_inr"] > 0
    assert not list(tmp_path.glob("*.tmp"))  # written whole, then swapped in
    again = SpendLedger(path, limit_inr=50, today=lambda: date(2026, 12, 26))
    assert again.spent_today_inr() == data["spent_inr"]
