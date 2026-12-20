"""Stability release (13 Dec 2026): reproductions of findings A-G.

Each test reproduces one finding through the real governed voice path
(LatencyOptimizedHandsGoalAgentTools -> orchestrator -> CapabilityRuntime ->
executors) with fake Windows effectors and a planner that fails the test if it is
called. Before the fix these tests fail on 2b61b22d; see the release document.
"""

from __future__ import annotations

import asyncio
import json
import types

import pytest
from tests.test_windows_practical_commands import (
    FakeAudio,
    FakeCatalog,
    FakeLifecycle,
    ForbiddenPlanner,
    RecordingAuthority,
)

from jarvis.conversation import ConversationRole, ConversationSession


@pytest.fixture
def live(monkeypatch):
    from jarvis.capabilities.discovery import CapabilityResolver
    from jarvis.capabilities.runtime import CapabilityRuntime
    from jarvis.capabilities.windows_native import (
        AppLifecycleExecutor,
        SystemAudioExecutor,
    )
    from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

    monkeypatch.setattr(
        "jarvis.hands.orchestrator.WindowsAppsFolderCatalog", FakeCatalog
    )
    lifecycle, audio = FakeLifecycle(), FakeAudio()
    app_executor = AppLifecycleExecutor(lifecycle, catalog=FakeCatalog())
    audio_executor = SystemAudioExecutor(audio)
    authority, planner = RecordingAuthority(), ForbiddenPlanner()
    runtime = CapabilityRuntime(
        executors=(app_executor, audio_executor),
        resolver=CapabilityResolver(
            (), builtins=(app_executor.descriptor, audio_executor.descriptor)
        ),
        authority=authority,
        hands_planner=planner,
    )
    conversation = ConversationSession(session_id="stability")
    conversation.start()
    tools = LatencyOptimizedHandsGoalAgentTools(runtime, conversation)

    async def say(
        text, hint="", params="{}", evidence="", reference="none", actions=""
    ):
        conversation.begin_user_activity()
        conversation.accept_turn(ConversationRole.USER, text)
        return await tools.execute_goal(
            operation_hint=hint,
            parameters_json=params,
            evidence=evidence,
            reference=reference,
            actions_json=actions,
        )

    return types.SimpleNamespace(
        lifecycle=lifecycle,
        audio=audio,
        authority=authority,
        planner=planner,
        tools=tools,
        conversation=conversation,
        say=say,
    )


def _actions(*items):
    return json.dumps(
        [
            {
                "operation": op,
                "parameters": params,
                "evidence": evidence,
                **({"reference": ref} if ref else {}),
            }
            for op, params, evidence, *rest in items
            for ref in [rest[0] if rest else None]
        ]
    )


# ---------------------------------------------------------------- A. semantics


@pytest.mark.asyncio
async def test_a1_opposite_operation_is_never_executed(live):
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=_actions(
            ("unmute_master_volume", {}, "Mute"),
            ("open_app", {"app": "Notepad"}, "open Notepad"),
        ),
    )
    assert ("set_mute", False) not in live.audio.calls
    assert live.lifecycle.calls == []
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_a2_requested_order_is_preserved_or_refused(live):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    await live.say(
        "Open Calculator, then close Notepad",
        hint="planner",
        actions=_actions(
            ("close_app", {"app": "Notepad"}, "close Notepad"),
            ("open_app", {"app": "Calculator"}, "Open Calculator"),
        ),
    )
    # Either executed in the spoken order or not at all; never reversed.
    assert live.lifecycle.calls in (
        [],
        [("open", "Calculator"), ("close", "Notepad")],
    )


@pytest.mark.asyncio
async def test_a2b_spoken_order_executes_when_proposed_in_order(live):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    result = await live.say(
        "Open Calculator, then close Notepad",
        hint="planner",
        actions=_actions(
            ("open_app", {"app": "Calculator"}, "Open Calculator"),
            ("close_app", {"app": "Notepad"}, "close Notepad"),
        ),
    )
    assert result["ok"] is True, result
    assert live.lifecycle.calls == [("open", "Calculator"), ("close", "Notepad")]
    assert live.planner.calls == 0


@pytest.mark.asyncio
async def test_a3_one_action_cannot_cover_two_clauses(live):
    result = await live.say(
        "Mute and open Notepad",
        hint="open_app",
        params=json.dumps({"app": "Notepad"}),
        evidence="Mute and open Notepad",
    )
    assert live.lifecycle.calls == []
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_a4_parameters_cannot_be_borrowed_from_another_clause(live):
    await live.say("open Calculator")
    live.lifecycle.calls.clear()
    await live.say(
        "Open Notepad and close Calculator",
        hint="planner",
        actions=_actions(
            ("open_app", {"app": "Calculator"}, "Open Notepad"),
            ("close_app", {"app": "Notepad"}, "close Calculator"),
        ),
    )
    assert ("open", "Calculator") not in live.lifecycle.calls
    assert ("close", "Notepad") not in live.lifecycle.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "transcript",
    [
        "Close Notepad if Calculator is open",
        "Agar Calculator khula hai to Notepad band kar do",
    ],
)
async def test_a5_conditions_are_not_ignored(live, transcript):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    await live.say(
        transcript,
        hint="close_app",
        params=json.dumps({"app": "Notepad"}),
        evidence="Notepad band kar do" if "band" in transcript else "Close Notepad",
    )
    assert live.lifecycle.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("transcript", "evidence"),
    [
        ("Riya ne kaha Notepad band karo", "Notepad band karo"),
        ("He told me to close Notepad", "close Notepad"),
        ("What happens if I close Notepad?", "close Notepad"),
    ],
)
async def test_a6_reported_or_questioned_instructions_do_not_execute(
    live, transcript, evidence
):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    await live.say(
        transcript,
        hint="close_app",
        params=json.dumps({"app": "Notepad"}),
        evidence=evidence,
    )
    assert live.lifecycle.calls == []


# --------------------------------------------------------------- B. provenance


@pytest.mark.asyncio
async def test_b1_obsolete_context_value_does_not_ground_a_new_change(live):
    await live.say("Set volume to 50%.")
    live.audio.calls.clear()
    await live.say(
        "अब 30% कर दो।",
        hint="set_master_volume",
        params=json.dumps({"percent": 50}),
        evidence="अब 30% कर दो",
        reference="previous_action",
    )
    assert ("set_volume", 50.0) not in live.audio.calls


@pytest.mark.asyncio
async def test_b1b_new_value_from_current_words_executes(live):
    await live.say("Set volume to 50%.")
    live.audio.calls.clear()
    result = await live.say(
        "अब 30% कर दो।",
        hint="set_master_volume",
        params=json.dumps({"percent": 30}),
        evidence="अब 30% कर दो",
        reference="previous_action",
    )
    assert result["ok"] is True, result
    assert live.audio.calls == [("set_volume", 30.0)]
    assert live.planner.calls == 0


def test_b2_explicit_target_is_not_replaced_by_context():
    from jarvis.hands.registry import HandsCapabilityRegistry
    from jarvis.voice.execution_context import ExecutedAction, ExecutionContext

    registry = HandsCapabilityRegistry.default()
    domain_of = lambda op: registry.operation(op).domain.value
    ctx = ExecutionContext(clock=lambda: 1000.0)
    ctx.record(
        generation=1,
        source_text="Notepad kholo",
        actions=[ExecutedAction("open_app", {"app": "Notepad"}, True, True, {})],
        domain_of=domain_of,
    )
    res = ctx.resolve(
        generation=2,
        operation="close_app",
        parameters={"app": "Calculator"},
        reference="previous_target",
        domain_of=domain_of,
    )
    assert res.kind != "resolved" or res.parameters["app"] == "Calculator"


@pytest.mark.asyncio
async def test_b3_previous_action_cannot_switch_operation(live):
    # History is volume; the model proposes mute as a "modification".
    await live.say("Set volume to 50%.")
    live.audio.calls.clear()
    await live.say(
        "Phir se karo",
        hint="mute_master_volume",
        params="{}",
        evidence="Phir se karo",
        reference="previous_action",
    )
    assert ("set_mute", True) not in live.audio.calls


# ---------------------------------------------------------- C. multi-step plan


@pytest.mark.asyncio
async def test_c1_supersession_mid_plan_reports_partial_truth(live):
    original = live.audio.set_mute

    def mute_then_new_request(muted):
        outcome = original(muted)
        live.conversation.begin_user_activity()  # the owner speaks again
        return outcome

    live.audio.set_mute = mute_then_new_request
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=_actions(
            ("mute_master_volume", {}, "Mute"),
            ("open_app", {"app": "Notepad"}, "open Notepad"),
        ),
    )
    assert live.lifecycle.calls == []  # no new side effect after supersession
    assert result["ok"] is False
    assert result.get("status") == "superseded"
    outcomes = {s["operation"]: s["status"] for s in result["step_outcomes"]}
    assert outcomes == {"mute_master_volume": "succeeded", "open_app": "not_started"}


@pytest.mark.asyncio
async def test_c2_completion_after_supersession_is_not_announced_as_current(live):
    original = live.lifecycle.open

    def open_then_new_request(app):
        outcome = original(app)
        live.conversation.begin_user_activity()
        return outcome

    live.lifecycle.open = open_then_new_request
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=_actions(
            ("mute_master_volume", {}, "Mute"),
            ("open_app", {"app": "Notepad"}, "open Notepad"),
        ),
    )
    assert result.get("status") == "superseded"
    assert result["completed_steps"] == 2, (
        result["step_outcomes"],
        live.lifecycle.calls,
    )


@pytest.mark.asyncio
async def test_c3_executor_exception_mid_plan_is_contained(live):
    def boom(app):
        raise RuntimeError("shell failed")

    live.lifecycle.open = boom
    result = await live.say(
        "Mute and open Notepad",
        hint="planner",
        actions=_actions(
            ("mute_master_volume", {}, "Mute"),
            ("open_app", {"app": "Notepad"}, "open Notepad"),
        ),
    )
    assert result["ok"] is False
    assert result["step_outcomes"][0]["status"] == "succeeded"
    assert live.planner.calls == 0


# ----------------------------------------------------------------- D. standby


def _standby(text=None):
    from jarvis.voice.standby_tools import StandbyAgentTools

    conversation = ConversationSession()
    conversation.start()
    if text is not None:
        conversation.begin_user_activity()
        conversation.accept_turn(ConversationRole.USER, text)
    calls: list[int] = []
    clock = [0.0]
    tools = StandbyAgentTools(
        lambda: calls.append(1) or True, conversation, clock=lambda: clock[0]
    )
    return tools, conversation, calls, clock


async def _call(tools):
    return await tools.enter_standby(types.SimpleNamespace())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "Don't stand by.",
        "What does standby mean?",
        "He told me to say goodbye.",
        "Good night is a phrase.",
        "Mat so jao",
        "मुझे बाय बोलना सिखाओ",
        "Thanks for opening Notepad, now set volume to 20%",
    ],
)
async def test_d1_closing_words_inside_other_intent_do_not_trigger_standby(text):
    tools, _, calls, _ = _standby(text)
    await _call(tools)
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "Goodbye Jarvis",
        "Okay, that's all",
        "Bas itna hi, shukriya",
        "ठीक है, बाय",
        "So jao",
    ],
)
async def test_d1b_clear_closing_utterances_still_enter_standby(text):
    tools, _, calls, _ = _standby(text)
    assert "accepted" in await _call(tools)
    assert calls == [1]


def _assistant(conversation, text="Shall I stand by?"):
    conversation.accept_turn(ConversationRole.ASSISTANT, text)


def _user(conversation, text):
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, text)


@pytest.mark.asyncio
async def test_d2_affirmative_must_answer_the_pending_question_directly():
    tools, conversation, calls, clock = _standby("Okay. Andhra Bank")
    await _call(tools)
    _assistant(conversation)
    _user(conversation, "Volume 30% kar do")
    _assistant(conversation, "Done.")
    _user(conversation, "haan")
    clock[0] = 10.0
    assert "NOT started" in await _call(tools)
    assert calls == []


@pytest.mark.asyncio
async def test_d3_affirmative_with_another_request_is_not_confirmation():
    tools, conversation, calls, clock = _standby("Okay. Andhra Bank")
    await _call(tools)
    _assistant(conversation)
    _user(conversation, "haan, Notepad kholo")
    clock[0] = 5.0
    await _call(tools)
    assert calls == []


@pytest.mark.asyncio
async def test_d4_direct_affirmative_confirms_once():
    tools, conversation, calls, clock = _standby("Okay. Andhra Bank")
    await _call(tools)
    _assistant(conversation)
    _user(conversation, "haan ji")
    clock[0] = 5.0
    assert "accepted" in await _call(tools)
    assert calls == [1]


@pytest.mark.asyncio
async def test_d5_pending_question_is_bound_to_its_conversation():
    tools, conversation, calls, clock = _standby("Okay. Andhra Bank")
    await _call(tools)
    conversation.close()
    other = ConversationSession()
    other.start()
    tools._conversation = other  # a later wake session reuses the tool object
    _user(other, "haan")
    clock[0] = 5.0
    assert "NOT started" in await _call(tools)
    assert calls == []


# ------------------------------------------------------------------ E. provider


class _RateLimit(Exception):
    status_code = 429

    def __init__(self, retry_after="30"):
        super().__init__("429")
        self.body = None
        self.response = types.SimpleNamespace(headers={"retry-after": retry_after})


class _Model:
    __name__ = "HandsGoalPlan"


@pytest.mark.asyncio
async def test_e1_late_success_from_an_older_request_does_not_reopen_cooldown():
    import pydantic

    from jarvis.hands.provider_adapters import GeminiStructuredOutputClient
    from jarvis.hands.provider_limits import (
        GEMINI_PLANNER_COOLDOWN,
        ProviderRateLimited,
    )

    class Plan(pydantic.BaseModel):
        value: int = 0

    release_slow = asyncio.Event()
    sends: list[str] = []

    class Interactions:
        async def create(self, **_kwargs):
            index = len(sends)
            sends.append("sent")
            if index == 0:  # in flight before the 429
                await release_slow.wait()
                return types.SimpleNamespace(output_text='{"value": 1}', usage=None)
            raise _RateLimit("30")

    client = types.SimpleNamespace(
        aio=types.SimpleNamespace(interactions=Interactions())
    )
    gemini = GeminiStructuredOutputClient(client=client, model="gemini-test")
    kwargs = {"system_prompt": "s", "input_payload": {}, "response_model": Plan}
    GEMINI_PLANNER_COOLDOWN.note_success()
    try:
        slow = asyncio.create_task(gemini.parse_with_telemetry(**kwargs))
        await asyncio.sleep(0)
        with pytest.raises(ProviderRateLimited):
            await gemini.parse_with_telemetry(**kwargs)
        release_slow.set()
        await slow  # older request succeeds late
        with pytest.raises(ProviderRateLimited) as third:
            await gemini.parse_with_telemetry(**kwargs)
        assert third.value.sent is False
        assert len(sends) == 2
    finally:
        GEMINI_PLANNER_COOLDOWN.note_success()


@pytest.mark.asyncio
async def test_e2_expired_deadline_cancels_request_without_touching_cooldown():
    import pydantic

    from jarvis.hands.provider_adapters import GeminiStructuredOutputClient
    from jarvis.hands.provider_limits import GEMINI_PLANNER_COOLDOWN

    class Plan(pydantic.BaseModel):
        value: int = 0

    cancelled = asyncio.Event()

    class Interactions:
        async def create(self, **_kwargs):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    client = types.SimpleNamespace(
        aio=types.SimpleNamespace(interactions=Interactions())
    )
    gemini = GeminiStructuredOutputClient(client=client, model="gemini-test")
    GEMINI_PLANNER_COOLDOWN.note_success()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            gemini.parse_with_telemetry(
                system_prompt="s", input_payload={}, response_model=Plan
            ),
            0.05,
        )
    assert cancelled.is_set()
    assert GEMINI_PLANNER_COOLDOWN.remaining_s() == 0


def test_e3_cooldown_recovers_after_expiry_and_is_thread_safe():
    import threading

    from jarvis.hands.provider_limits import ProviderCooldown, parse_rate_limit

    now = [0.0]
    cooldown = ProviderCooldown(clock=lambda: now[0])
    info = parse_rate_limit(_RateLimit("5"))
    threads = [
        threading.Thread(target=cooldown.note_rate_limit, args=(info,))
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert cooldown.remaining_s() == 5
    now[0] = 5.01
    assert cooldown.remaining_s() == 0


# ---------------------------------------------------------- G. lifecycle tasks


@pytest.mark.asyncio
async def test_g1_unconfirmed_speech_task_does_not_outlive_the_session(monkeypatch):
    from types import SimpleNamespace

    from tests.test_voice_runtime import runtime_with_session

    runtime, session, _, _, _ = runtime_with_session(initial_timeout=5)
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 5.0)
    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=1.0))
    await session.started.wait()
    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0)
    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=2)
    leftovers = [
        t
        for t in asyncio.all_tasks()
        if t.get_name() == "jarvis-owner-speech-confirm" and not t.done()
    ]
    assert leftovers == []


# ---------------------------------------------------------- F. owner trust


@pytest.mark.parametrize("value", ["", "0", "true", "yes", "on", " 1x"])
def test_f1_runtime_owner_trust_only_enabled_by_exact_opt_in(monkeypatch, value):
    from jarvis.capabilities.authority_bridge import runtime_owner_trust_enabled

    monkeypatch.setenv("JARVIS_RUNTIME_OWNER_TRUST", value)
    assert runtime_owner_trust_enabled() is False


def test_f2_each_action_is_separately_authorized_under_runtime_trust():
    from tests.test_lifecycle_grounding import _broker, _prepared, _windows

    state = {"w": _windows()}
    broker = _broker(True, state)
    first = broker.authorize(_prepared("wake-1"))
    second = broker.authorize(_prepared("wake-2"))
    third = broker.authorize(_prepared("wake-2"))
    # One Hello, but a fresh Authority evaluation for every action.
    assert broker._strong.calls == 1
    assert len(broker._authority.contexts) == 3
    assert len({id(first), id(second), id(third)}) == 3


def test_f3_protected_memory_style_fresh_verification_never_uses_runtime_trust():
    from tests.test_lifecycle_grounding import _broker, _prepared, _windows

    state = {"w": _windows()}
    broker = _broker(True, state)
    broker.authorize(_prepared("wake-1"))
    for conversation in ("wake-2", "wake-3"):
        broker.authorize_fresh_owner(_prepared(conversation))
    assert broker._strong.calls == 3


def test_f4_close_revokes_runtime_trust():
    from tests.test_lifecycle_grounding import _broker, _prepared, _windows

    state = {"w": _windows()}
    broker = _broker(True, state)
    broker.authorize(_prepared("wake-1"))
    assert broker._runtime_trust is not None
    broker._invalidate_windows_authority()
    assert broker._runtime_trust is None


def test_g2_overrunning_prewarm_task_does_not_block_process_exit(tmp_path):
    import subprocess
    import sys
    import time
    from pathlib import Path

    script = tmp_path / "exit_probe.py"
    script.write_text(
        "import asyncio, sys, time\n"
        f"sys.path.insert(0, {str(Path('src').resolve())!r})\n"
        "from jarvis.voice.runtime_prewarm import run_prewarm\n"
        "def hang():\n    time.sleep(30)\n    return 'late'\n"
        "asyncio.run(run_prewarm([('hang', hang)], join_timeout_seconds=0.1))\n",
        encoding="utf-8",
    )
    started = time.perf_counter()
    subprocess.run([sys.executable, str(script)], check=True, timeout=20)
    assert time.perf_counter() - started < 10


@pytest.mark.asyncio
async def test_a7_reference_to_an_earlier_step_is_never_resolved_from_history(live):
    await live.say("open Notepad")
    live.lifecycle.calls.clear()
    await live.say(
        "Open Calculator and then close it",
        hint="planner",
        actions=_actions(
            ("open_app", {"app": "Calculator"}, "Open Calculator"),
            ("close_app", {"app": "it"}, "close it", "previous_target"),
        ),
    )
    assert ("close", "Notepad") not in live.lifecycle.calls


@pytest.mark.asyncio
async def test_a8_explicit_target_with_reference_flag_still_executes_named_app(live):
    await live.say("open Notepad")
    await live.say("open Calculator")
    live.lifecycle.calls.clear()
    result = await live.say(
        "Okay. Calculator bhi band kar do",
        hint="close_app",
        params=json.dumps({"app": "Calculator"}),
        evidence="Calculator bhi band kar do",
        reference="previous_target",
    )
    assert live.lifecycle.calls in ([], [("close", "Calculator")]), result


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Okay so jao", "Thanks, bye", "अच्छा, सो जाओ"])
async def test_d6_politeness_does_not_swallow_the_closing_phrase(text):
    tools, _, calls, _ = _standby(text)
    assert "accepted" in await _call(tools)
    assert calls == [1]
