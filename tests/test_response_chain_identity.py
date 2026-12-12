"""Causal request identity across realtime tool continuations.

LiveKit creates a fresh speech handle for every provider-initiated generation,
including the automatic continuation Gemini produces after tool results. That
handle must inherit the request of the response that issued the tool calls; it
must never acquire the authority of whatever USER activity is newest when it is
created. These tests drive the bridge with the installed SDK's own event types.
"""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace

import pytest
from google.genai import types as google_types
from livekit import rtc
from livekit.agents.llm import FunctionCall, FunctionCallOutput
from livekit.agents.voice.events import FunctionToolsExecutedEvent, SpeechCreatedEvent
from livekit.agents.voice.speech_handle import SpeechHandle
from livekit.plugins import google

from jarvis.capabilities.discovery import CapabilityResolver
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.config import DEFAULT_GEMINI_REALTIME_MODEL
from jarvis.conversation import (
    RESPONSE_CONTINUATION_TTL_SECONDS,
    ConversationRole,
    ConversationSession,
)
from jarvis.memory.live_context import LiveContext
from jarvis.voice.hands_goal_tools import HandsGoalAgentTools
from jarvis.voice.livekit_session import LiveKitConversationBridge
from jarvis.voice.request_binding import bind_invocation

# SpeechHandle futures need a running loop.
pytestmark = pytest.mark.asyncio

_calls = itertools.count(1)


class FakeLiveKitSession(rtc.EventEmitter):
    def __init__(self, model=None) -> None:
        super().__init__()
        self.llm = model


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def gemini(behavior=None):
    # The configured production model; the installed plugin declares its tools
    # NON_BLOCKING by default. No network connection is opened here.
    model = google.realtime.RealtimeModel(
        api_key="offline-test-key", model=DEFAULT_GEMINI_REALTIME_MODEL
    )
    if behavior is not None:
        model.update_options(tool_behavior=behavior)
    return model


def bridge_for(model=None):
    session = FakeLiveKitSession(model if model is not None else gemini())
    conversation = ConversationSession()
    conversation.start()
    clock = Clock()
    conversation._clock = clock
    bridge = LiveKitConversationBridge(
        session,  # type: ignore[arg-type]
        conversation,
        LiveContext(max_recent_turns=8),
        show_transcript=False,
    )
    return session, bridge, conversation, clock


def generation(session, *, user_initiated=False):
    handle = SpeechHandle.create()
    session.emit(
        "speech_created",
        SpeechCreatedEvent(
            speech_handle=handle, user_initiated=user_initiated, source="generate_reply"
        ),
    )
    return handle


def call_tool(session, handle, *, reply=True, mapped=True):
    """The SDK records the call on its handle before it executes the tool."""
    call = FunctionCall(
        call_id=f"call-{next(_calls)}", name="use_computer", arguments="{}"
    )
    if mapped:
        handle._item_added([call])
    session.emit(
        "function_tools_executed",
        FunctionToolsExecutedEvent(
            function_calls=[call],
            function_call_outputs=[
                FunctionCallOutput(
                    call_id=call.call_id,
                    name=call.name,
                    output="done",
                    is_error=False,
                    reply_required=reply,
                )
            ],
        ),
    )


def speak(conversation, text):
    conversation.begin_user_activity()
    return conversation.accept_turn(ConversationRole.USER, text)


def authority(conversation, handle):
    return bind_invocation(SimpleNamespace(speech_handle=handle), conversation)


async def test_valid_tool_continuation_retains_its_originating_authority():
    session, _bridge, conversation, _clock = bridge_for()
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first)
    follow_up = generation(session)
    invocation = authority(conversation, follow_up)
    assert invocation is not None
    request = conversation.response_request(follow_up.id)
    assert request.parent_speech_id == first.id
    assert (
        request.activity_epoch == conversation.response_request(first.id).activity_epoch
    )
    # A second tool call in the same chain continues it again.
    call_tool(session, follow_up)
    third = generation(session)
    assert authority(conversation, third) is not None
    assert conversation.response_request(third.id).parent_speech_id == follow_up.id


async def test_old_tool_result_continuation_never_acquires_newer_answered_authority():
    session, _bridge, conversation, _clock = bridge_for()
    speak(conversation, "Set volume to 30")
    old = generation(session)
    speak(conversation, "Set brightness to 30")
    newer = generation(session)  # Gemini answered the newer request first
    call_tool(session, old)  # the older call's result is dispatched afterwards
    continuation = generation(session)
    assert authority(conversation, continuation) is None
    assert conversation.response_request(continuation.id).parent_speech_id == old.id
    assert authority(conversation, newer) is not None


@pytest.mark.parametrize("continuation_first", [True, False])
async def test_continuation_indistinguishable_from_newer_reply_fails_closed(
    continuation_first,
):
    """Order between the old chain's continuation and the reply to unanswered
    newer activity is not observable, so neither receives authority."""
    session, _bridge, conversation, clock = bridge_for()
    speak(conversation, "Search the latest Snowflake release")
    old = generation(session)
    call_tool(session, old)
    speak(conversation, "Open Calculator")  # before the provider continued
    first = generation(session)
    second = generation(session)
    del continuation_first  # both orders are bound identically
    assert authority(conversation, first) is None
    assert authority(conversation, second) is None
    assert conversation.response_request(first.id).ambiguous
    assert conversation.response_request(second.id).ambiguous
    # The ambiguity is resolved: the next response is bound normally.
    after = generation(session)
    assert authority(conversation, after) is not None
    del clock


async def test_unresolved_ambiguity_expires_and_does_not_deny_indefinitely():
    session, _bridge, conversation, clock = bridge_for()
    speak(conversation, "Research overseas jobs")
    old = generation(session)
    call_tool(session, old)
    speak(conversation, "noise")  # false VAD: no reply will ever come
    stale = generation(session)
    assert authority(conversation, stale) is None
    clock.now += RESPONSE_CONTINUATION_TTL_SECONDS + 0.1
    speak(conversation, "Open Notepad")
    fresh = generation(session)
    assert authority(conversation, fresh) is not None


async def test_unmapped_tool_call_continuation_has_no_authority():
    session, _bridge, conversation, _clock = bridge_for()
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first, mapped=False)
    continuation = generation(session)
    assert authority(conversation, continuation) is None
    assert authority(conversation, first) is not None


async def test_silent_non_blocking_results_expect_no_continuation():
    model = gemini()
    assert model._opts.tool_behavior == google_types.Behavior.NON_BLOCKING
    session, _bridge, conversation, _clock = bridge_for(model)
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first, reply=False)  # sent SILENT: Gemini does not answer
    speak(conversation, "Open Calculator")
    reply = generation(session)
    assert authority(conversation, reply) is not None


async def test_guarded_production_model_is_unwrapped_for_tool_behaviour():
    from jarvis.voice.gemini_transport import (
        GeminiTransportState,
        GuardedGeminiRealtimeModel,
    )

    guarded = GuardedGeminiRealtimeModel(
        gemini(), GeminiTransportState(epoch=1, current_epoch=lambda: 1)
    )
    session, _bridge, conversation, _clock = bridge_for(guarded)
    speak(conversation, "Open Notepad")
    call_tool(session, generation(session), reply=False)
    speak(conversation, "Open Calculator")
    assert authority(conversation, generation(session)) is not None
    guarded.update_options(tool_behavior=google_types.Behavior.BLOCKING)
    call_tool(session, generation(session), reply=False)
    speak(conversation, "Open Paint")
    assert authority(conversation, generation(session)) is None


async def test_blocking_results_are_answered_even_without_reply_and_stay_bound():
    session, _bridge, conversation, _clock = bridge_for(
        gemini(google_types.Behavior.BLOCKING)
    )
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first, reply=False)  # interrupted output: answered anyway
    speak(conversation, "Open Calculator")
    candidate = generation(session)
    assert authority(conversation, candidate) is None


async def test_model_that_reuses_its_handle_registers_no_continuation():
    model = SimpleNamespace(
        capabilities=SimpleNamespace(auto_tool_reply_generation=False)
    )
    session, _bridge, conversation, _clock = bridge_for(model)
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first)
    speak(conversation, "Open Calculator")
    reply = generation(session)
    assert authority(conversation, reply) is not None


async def test_scripted_say_and_paused_transport_never_acquire_authority():
    session, bridge, conversation, _clock = bridge_for()
    speak(conversation, "Open Notepad")
    said = SpeechHandle.create()
    session.emit(
        "speech_created",
        SpeechCreatedEvent(speech_handle=said, user_initiated=True, source="say"),
    )
    assert authority(conversation, said) is None
    epoch = bridge.begin_transport_handoff()
    during = generation(session)
    assert authority(conversation, during) is None
    bridge.finish_transport_handoff(epoch)
    # Jarvis's own "continue the latest request" reply acts for that request.
    resumed = generation(session, user_initiated=True)
    assert authority(conversation, resumed) is not None


async def test_handoff_discards_pending_continuations_of_the_old_transport():
    session, bridge, conversation, _clock = bridge_for()
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first)
    epoch = bridge.begin_transport_handoff()
    bridge.finish_transport_handoff(epoch)
    assert authority(conversation, first) is None  # old requests invalidated
    resumed = generation(session, user_initiated=True)
    assert authority(conversation, resumed) is not None
    assert conversation.response_request(resumed.id).parent_speech_id is None


async def test_response_before_transcript_admits_only_its_first_transcript():
    session, _bridge, conversation, _clock = bridge_for()
    conversation.begin_user_activity()
    early = generation(session)  # Gemini answers before the final transcript
    invocation = authority(conversation, early)
    assert invocation is not None
    conversation.accept_turn(ConversationRole.USER, "Open Notepad")
    assert invocation.is_current()
    conversation.accept_turn(ConversationRole.USER, "Open Notepad")  # duplicate final
    assert not invocation.is_current()


async def test_repeated_identical_commands_are_distinct_requests():
    session, _bridge, conversation, _clock = bridge_for()
    speak(conversation, "Open Notepad")
    first = generation(session)
    speak(conversation, "Open Notepad")
    second = generation(session)
    assert authority(conversation, first) is None
    assert authority(conversation, second) is not None


class FakeOrchestrator:
    def __init__(self) -> None:
        self.goals: list[str] = []

    async def execute_goal(self, **kwargs):
        self.goals.append(kwargs["goal"])
        return {"ok": True, "status": "succeeded", "completed_steps": 1}


class NoAuthority:
    def authorize(self, prepared):
        raise AssertionError

    def consume(self, authorized):
        raise AssertionError

    def audit_result(self, **kwargs):
        raise AssertionError

    def close(self):
        pass


async def test_stale_continuation_cannot_consume_the_newer_hands_request():
    session, _bridge, conversation, _clock = bridge_for()
    speak(conversation, "Set volume to 30")
    old = generation(session)
    speak(conversation, "Open Calculator")
    newer = generation(session)
    call_tool(session, old)
    continuation = generation(session)
    orchestrator = FakeOrchestrator()
    tools = HandsGoalAgentTools(
        CapabilityRuntime(
            executors=(),
            resolver=CapabilityResolver((), builtins=()),
            authority=NoAuthority(),
        ),
        conversation,
        orchestrator=orchestrator,
    )
    stale = await tools.use_computer(SimpleNamespace(speech_handle=continuation))
    assert stale["status"] == "superseded"
    assert orchestrator.goals == []
    current = await tools.use_computer(SimpleNamespace(speech_handle=newer))
    assert current["ok"]
    assert orchestrator.goals == ["Open Calculator"]


async def test_continuation_expiry_starts_when_results_are_dispatched():
    session, _bridge, conversation, clock = bridge_for()
    speak(conversation, "Open Notepad")
    first = generation(session)
    call_tool(session, first)
    # Results wait while other speech plays out: no expiry before dispatch.
    clock.now += RESPONSE_CONTINUATION_TTL_SECONDS * 2
    first._mark_done()  # the SDK completes the handle after sending results
    await asyncio.sleep(0)
    follow_up = generation(session)
    assert conversation.response_request(follow_up.id).parent_speech_id == first.id
    call_tool(session, follow_up)
    follow_up._mark_done()
    await asyncio.sleep(0)
    clock.now += RESPONSE_CONTINUATION_TTL_SECONDS + 0.1  # never continued
    unrelated = generation(session)
    assert conversation.response_request(unrelated.id).parent_speech_id is None
    assert authority(conversation, unrelated) is not None
