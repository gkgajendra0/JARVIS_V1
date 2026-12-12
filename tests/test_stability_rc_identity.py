"""C1-C4: request identity for provider continuations on the production path.

Real LiveKit ``AgentSession`` + the installed stock Gemini realtime plugin +
the Jarvis bridge. Only the Gemini websocket is simulated, so speech-handle
creation, tool execution, ``function_tools_executed``, tool-result dispatch
(including the plugin's SILENT scheduling) and explicit ``generate_reply``
absorption all run the installed SDK code.

Gemini exposes no identifier tying an automatic continuation, or the
generation an explicit ``generate_reply`` absorbs, to its cause. Security here
therefore never depends on continuation order, count or timing: a generation
is authorized only when every outstanding cause belongs to the current
request, and tool results that become stale before they are sent are sent
SILENT (documented by Gemini: absorbed into context, no generation).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from types import SimpleNamespace

import pytest
import pytest_asyncio
from google.genai import types
from livekit.agents import (
    Agent,
    AgentSession,
    RunContext,
    TurnHandlingOptions,
    function_tool,
)
from livekit.agents.llm import FunctionCall, FunctionCallOutput, ToolError
from livekit.agents.voice.events import FunctionToolsExecutedEvent, SpeechCreatedEvent
from livekit.agents.voice.speech_handle import SpeechHandle
from livekit.plugins import google
from livekit.plugins.google.realtime import realtime_api

from jarvis.config import DEFAULT_GEMINI_REALTIME_MODEL
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.knowledge.research import (
    CurrentResearchService,
    EvidenceSource,
    ProviderResearchEvidence,
)
from jarvis.memory.live_context import LiveContext
from jarvis.voice.livekit_session import LiveKitConversationBridge
from jarvis.voice.request_binding import bind_invocation
from jarvis.voice.research_tools import ResearchAgentTools

pytestmark = pytest.mark.asyncio

_ids = itertools.count(1)


# -- simulated Gemini transport ---------------------------------------------------


class FakeLive:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.tool_responses: list = []

    async def receive(self):
        while True:
            message = await self.inbox.get()
            yield message
            if message.server_content and message.server_content.turn_complete:
                return

    async def send_tool_response(self, *, function_responses):
        self.tool_responses.append(list(function_responses))

    async def send_client_content(self, **kwargs):
        pass

    async def send_realtime_input(self, **kwargs):
        pass

    async def close(self):
        pass

    def scheduling(self, call_id):
        for batch in self.tool_responses:
            for response in batch:
                if response.id == call_id:
                    return response.scheduling
        raise AssertionError(f"no tool response sent for {call_id}")

    def sent(self, call_id) -> bool:
        return any(r.id == call_id for batch in self.tool_responses for r in batch)


class FakeClient:
    live_session: FakeLive

    def __init__(self, **kwargs) -> None:
        client = self

        class Live:
            @contextlib.asynccontextmanager
            async def connect(self, *, model, config):
                yield client.live_session

        async def aclose():
            pass

        self.aio = SimpleNamespace(live=Live(), aclose=aclose)


def tool_call(*call_ids, name="probe", args=None):
    return types.LiveServerMessage(
        tool_call=types.LiveServerToolCall(
            function_calls=[
                types.FunctionCall(id=call_id, name=name, args=args or {})
                for call_id in call_ids
            ]
        )
    )


def spoken(text):
    """A text-only provider turn: ends a chain without another tool call."""
    return types.LiveServerMessage(
        server_content=types.LiveServerContent(
            output_transcription=types.Transcription(text=text), turn_complete=True
        )
    )


async def until(predicate, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Harness:
    def __init__(self, live: FakeLive) -> None:
        self.live = live
        self.hold: dict[str, asyncio.Event] = {}
        self.seen: list[tuple[str, str, bool]] = []
        self.clock = Clock()

    async def start(self, *, behavior=None, extra_tools=()):
        model = google.realtime.RealtimeModel(
            api_key="offline", model=DEFAULT_GEMINI_REALTIME_MODEL
        )
        if behavior is not None:
            model.update_options(tool_behavior=behavior)
        self.session = AgentSession(
            llm=model,
            vad=None,
            turn_handling=TurnHandlingOptions(turn_detection=None),
        )
        self.conversation = ConversationSession()
        self.conversation.start()
        self.conversation._clock = self.clock  # used only by the old candidate
        self.bridge = LiveKitConversationBridge(
            self.session,
            self.conversation,
            LiveContext(max_recent_turns=8),
            show_transcript=False,
        )
        harness = self

        @function_tool()
        async def probe(context: RunContext) -> str:
            """Record whether this call holds current request authority."""
            gate = harness.hold.pop(context.function_call.call_id, None)
            if gate is not None:
                await gate.wait()
            invocation = bind_invocation(context, harness.conversation)
            harness.seen.append(
                (
                    context.function_call.call_id,
                    context.speech_handle.id,
                    invocation is not None,
                )
            )
            return "done"

        self.created: list = []
        self.session.on("speech_created", self.created.append)
        await self.session.start(
            agent=Agent(instructions="t", tools=[probe, *extra_tools]), record=False
        )
        return self

    async def say(self, text="Done."):
        before = len(self.created)
        self.live.inbox.put_nowait(spoken(text))
        await until(lambda: len(self.created) > before)
        await asyncio.sleep(0.05)

    def speak(self, text: str) -> None:
        self.conversation.begin_user_activity()
        self.conversation.accept_turn(ConversationRole.USER, text)

    def authorized(self, call_id) -> bool:
        return next(ok for cid, _handle, ok in self.seen if cid == call_id)

    async def call(self, *call_ids, name="probe", args=None):
        before = len(self.seen)
        self.live.inbox.put_nowait(tool_call(*call_ids, name=name, args=args))
        await until(lambda: len(self.seen) >= before + len(call_ids))

    async def dispatched(self, call_id):
        await until(lambda: self.live.sent(call_id))

    async def close(self):
        for gate in self.hold.values():
            gate.set()
        await self.session.aclose()


@pytest_asyncio.fixture
async def rt(monkeypatch):
    live = FakeLive()
    FakeClient.live_session = live
    monkeypatch.setattr(realtime_api, "GenAIClient", FakeClient)
    harness = Harness(live)
    yield harness
    with contextlib.suppress(Exception):
        await harness.close()


SILENT = types.FunctionResponseScheduling.SILENT


# -- C1: expiry and eviction never grant authority ----------------------------------


@pytest.mark.parametrize("delay", [0.0, 16.0, 600.0])
async def test_c1_stale_continuation_never_gains_authority_after_delay(rt, delay):
    await rt.start()
    rt.speak("Set volume to 30")
    await rt.call("a1")
    await rt.dispatched("a1")
    rt.speak("Open Calculator")  # after A's result was sent with a reply
    rt.clock.now += delay
    await rt.call("late")  # A's delayed continuation (or anything ambiguous)
    assert rt.authorized("a1") is True
    assert rt.authorized("late") is False


async def test_c1_ambiguity_state_expiry_restores_no_authority(rt):
    await rt.start()
    rt.speak("Research overseas jobs")
    await rt.call("a1")
    await rt.dispatched("a1")
    rt.speak("Open Calculator")
    await rt.call("first")  # one of the ambiguous pair
    rt.clock.now += 16.0
    await rt.call("second")  # the other member, late
    assert rt.authorized("first") is False
    assert rt.authorized("second") is False


async def test_c1_multiple_interruptions_during_pending_continuation(rt):
    await rt.start()
    rt.speak("Open Notepad")
    await rt.call("a1")
    await rt.dispatched("a1")
    for text in ("wait", "actually", "open Paint"):
        rt.speak(text)
        rt.clock.now += 20.0
    await rt.call("late")
    assert rt.authorized("late") is False


async def test_c1_stale_research_query_cannot_use_newer_authorization(rt):
    calls: list[str] = []

    class Provider:
        provider_name = "fake"
        model_name = "fake"

        def research(self, query, mode):
            calls.append(query)
            from datetime import UTC, datetime

            return ProviderResearchEvidence(
                sources=(
                    EvidenceSource(
                        source_id="s",
                        url="https://example.com/a",
                        title="t",
                        domain="example.com",
                        retrieved_at=datetime.now(UTC),
                        excerpt="e",
                    ),
                )
            )

        def close(self):
            pass

    holder: dict = {}

    @function_tool()
    async def search_web(context: RunContext, query: str) -> dict:
        """Search the web for the current request."""
        try:
            return await holder["tools"].search_web(context, query)
        except ToolError as exc:
            return {"ok": False, "error": str(exc)}

    await rt.start(extra_tools=[search_web])
    holder["tools"] = ResearchAgentTools(
        CurrentResearchService(Provider()), rt.conversation
    )
    rt.speak("Search the latest Snowflake release notes")
    rt.live.inbox.put_nowait(
        tool_call("r1", name="search_web", args={"query": "Snowflake release notes"})
    )
    await until(lambda: calls and rt.live.sent("r1"))
    rt.speak("Search the latest dbt release notes")
    rt.clock.now += 16.0
    rt.live.inbox.put_nowait(
        tool_call("r2", name="search_web", args={"query": "Snowflake private roadmap"})
    )
    await until(lambda: rt.live.sent("r2"))
    assert calls == ["Snowflake release notes"]


async def test_c1_valid_request_after_long_quiet_period_still_works(rt):
    await rt.start()
    rt.speak("Open Notepad")
    await rt.call("a1")
    await rt.dispatched("a1")
    rt.clock.now += 600.0  # provider continues late, nothing newer happened
    await rt.call("a2")
    assert rt.authorized("a2") is True
    await rt.dispatched("a2")
    await rt.say()  # the chain ends with a spoken answer
    rt.speak("Open Calculator")
    await rt.call("b1")
    assert rt.authorized("b1") is True


# -- C2: explicit replies never absorb older authority -------------------------------


async def explicit(rt, instructions="Answer the latest request."):
    handle = rt.session.generate_reply(instructions=instructions)
    await asyncio.sleep(0.05)
    return handle


async def test_c2_explicit_reply_with_older_continuation_outstanding(rt):
    await rt.start()
    rt.speak("Set volume to 30")
    await rt.call("a1")
    await rt.dispatched("a1")
    rt.speak("Open Calculator")
    handle = await explicit(rt)
    await rt.call("absorbed")  # Gemini's next turn: A's continuation
    await rt.call("own")  # the explicit request's own generation
    assert next(h for c, h, _ in rt.seen if c == "absorbed") == handle.id
    assert rt.authorized("absorbed") is False
    assert rt.authorized("own") is False


async def test_c2_explicit_reply_late_own_generation_after_user_speech(rt):
    await rt.start()
    rt.speak("Open Notepad")
    await explicit(rt)  # issued for A, nothing else outstanding
    rt.speak("Open Calculator")  # before Gemini produced the explicit reply
    await rt.call("x1")
    await rt.call("x2")
    assert rt.authorized("x1") is False
    assert rt.authorized("x2") is False


async def test_c2_uncontested_explicit_reply_keeps_authority(rt):
    await rt.start()
    rt.speak("Open Notepad")
    await explicit(rt)
    await rt.call("e1")
    assert rt.authorized("e1") is True
    await rt.dispatched("e1")
    await rt.say()
    rt.speak("Open Calculator")  # the explicit reply already produced its turn
    await rt.call("b1")
    assert rt.authorized("b1") is True


async def test_c2_explicit_reply_with_same_request_continuation_outstanding(rt):
    await rt.start()
    rt.speak("Open Notepad")
    await rt.call("a1")
    await rt.dispatched("a1")
    await explicit(rt)
    await rt.call("x1")
    await rt.call("x2")
    assert rt.authorized("x1") is True
    assert rt.authorized("x2") is True


async def test_c2_blocking_project_voice_model_behaves_the_same(rt):
    await rt.start(behavior=types.Behavior.BLOCKING)
    rt.speak("Set volume to 30")
    await rt.call("a1")
    await rt.dispatched("a1")
    rt.speak("Open Calculator")
    await explicit(rt)
    await rt.call("absorbed")
    assert rt.authorized("absorbed") is False


async def test_c2_transport_handoff_is_a_recovery_boundary(rt):
    await rt.start()
    rt.speak("Set volume to 30")
    await rt.call("a1")
    await rt.dispatched("a1")
    rt.speak("Open Calculator")
    await rt.call("contested")
    assert rt.authorized("contested") is False
    epoch = rt.bridge.begin_transport_handoff()
    rt.bridge.finish_transport_handoff(epoch)
    await explicit(rt, "Continue the latest accepted user request.")
    await rt.call("resumed")
    assert rt.authorized("resumed") is True


# -- C3: no FIFO pairing ---------------------------------------------------------------


async def test_c3_older_slow_tool_finishing_after_newer_request_is_silent(rt):
    await rt.start()
    rt.hold["a1"] = slow = asyncio.Event()
    rt.speak("Set volume to 30")
    rt.live.inbox.put_nowait(tool_call("a1"))
    await asyncio.sleep(0.2)
    rt.speak("Open Calculator")
    await rt.call("b1")
    await rt.dispatched("b1")
    slow.set()
    await rt.dispatched("a1")
    assert rt.authorized("a1") is False
    assert rt.live.scheduling("a1") == SILENT  # Gemini never continues it
    assert rt.live.scheduling("b1") != SILENT
    # Whatever the provider sends next can only belong to B.
    await rt.call("next")
    assert rt.authorized("next") is True


async def test_c3_older_fast_tool_continued_before_newer_request(rt):
    await rt.start()
    rt.speak("Set volume to 30")
    await rt.call("a1")
    await rt.dispatched("a1")
    await rt.say()  # A's spoken continuation arrives before B
    rt.speak("Open Calculator")
    await rt.call("b1")
    assert [rt.authorized(c) for c in ("a1", "b1")] == [True, True]


async def test_c3_multiple_calls_and_chains_within_one_request(rt):
    await rt.start()
    rt.speak("Open Notepad and Calculator")
    await rt.call("m1", "m2")  # two calls, one generation
    await rt.dispatched("m2")
    await rt.call("m3")
    await rt.call("m4")  # duplicate/extra continuation of the same request
    assert all(rt.authorized(c) for c in ("m1", "m2", "m3", "m4"))


async def test_c3_missing_continuation_then_new_request_fails_closed(rt):
    await rt.start()
    rt.speak("Open Notepad")
    await rt.call("a1")
    await rt.dispatched("a1")  # Gemini never continues
    rt.speak("Open Calculator")
    await rt.call("b1")
    assert rt.authorized("b1") is False


# -- C4: legitimate new requests keep working wherever ownership is known -------------


async def test_c4_new_command_while_older_tool_still_running(rt):
    await rt.start()
    rt.hold["a1"] = slow = asyncio.Event()
    rt.speak("Research overseas jobs")
    rt.live.inbox.put_nowait(tool_call("a1"))
    await asyncio.sleep(0.2)
    rt.speak("Open Calculator")
    await rt.call("b1")
    slow.set()
    await rt.dispatched("a1")
    await rt.call("b2")
    assert rt.authorized("b1") is True
    assert rt.authorized("b2") is True
    assert rt.live.scheduling("a1") == SILENT


async def test_c4_sequential_and_repeated_identical_commands(rt):
    await rt.start()
    for index in range(3):
        rt.speak("Open Notepad")
        await rt.call(f"s{index}")
        await rt.dispatched(f"s{index}")
        await rt.say()
    assert all(ok for _cid, _handle, ok in rt.seen)


# -- bridge-level: user speech before tool results are sent -----------------------------


class _RtSession:
    def __init__(self) -> None:
        self.chat_ctx = SimpleNamespace(items=[])


class _SessionWithRealtime(SimpleNamespace):
    pass


def _bridge(behavior="NON_BLOCKING"):
    from livekit import rtc

    class Session(rtc.EventEmitter):
        pass

    session = Session()
    rt_session = _RtSession()
    model = SimpleNamespace(
        capabilities=SimpleNamespace(auto_tool_reply_generation=True),
        _opts=SimpleNamespace(tool_behavior=behavior, vertexai=False),
    )
    session.llm = model
    session.current_agent = SimpleNamespace(llm=None, realtime_llm_session=rt_session)
    conversation = ConversationSession()
    conversation.start()
    bridge = LiveKitConversationBridge(
        session,  # type: ignore[arg-type]
        conversation,
        LiveContext(max_recent_turns=8),
        show_transcript=False,
    )
    return session, rt_session, conversation, bridge


def _generation(session, *, user_initiated=False):
    handle = SpeechHandle.create()
    session.emit(
        "speech_created",
        SpeechCreatedEvent(
            speech_handle=handle, user_initiated=user_initiated, source="generate_reply"
        ),
    )
    return handle


def _results(session, handle):
    call = FunctionCall(call_id=f"call-{next(_ids)}", name="probe", arguments="{}")
    handle._item_added([call])
    output = FunctionCallOutput(
        call_id=call.call_id, name="probe", output="ok", is_error=False
    )
    session.emit(
        "function_tools_executed",
        FunctionToolsExecutedEvent(
            function_calls=[call], function_call_outputs=[output]
        ),
    )
    return output


def _speak(conversation, text):
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, text)


def _authorized(conversation, handle):
    return bind_invocation(SimpleNamespace(speech_handle=handle), conversation)


async def test_c4_user_speech_before_results_are_sent_silences_them():
    session, _rt, conversation, _b = _bridge()
    _speak(conversation, "Open Notepad")
    first = _generation(session)
    output = _results(session, first)  # waiting for other speech to finish
    assert output.reply_required is True
    _speak(conversation, "Open Calculator")  # before the SDK sends the results
    assert output.reply_required is False  # will be sent SILENT
    reply = _generation(session)
    assert _authorized(conversation, reply) is not None


async def test_c4_user_speech_after_results_are_sent_cannot_silence_them():
    session, rt_session, conversation, _b = _bridge()
    _speak(conversation, "Open Notepad")
    first = _generation(session)
    output = _results(session, first)
    rt_session.chat_ctx.items.append(output)  # the plugin synced (sent) them
    _speak(conversation, "Open Calculator")
    assert output.reply_required is True
    assert _authorized(conversation, _generation(session)) is None


async def test_c4_blocking_results_cannot_be_silenced():
    session, _rt, conversation, _b = _bridge(behavior="BLOCKING")
    _speak(conversation, "Open Notepad")
    output = _results(session, _generation(session))
    _speak(conversation, "Open Calculator")
    assert output.reply_required is True
    assert _authorized(conversation, _generation(session)) is None


async def test_c1_bounded_registry_overflow_fails_closed():
    session, _rt, conversation, _b = _bridge(behavior="BLOCKING")
    _speak(conversation, "Open Notepad")
    issuing = _generation(session)
    for _ in range(80):  # far beyond the bounded registry
        _results(session, issuing)
    # Eviction can only remove knowledge of a pending response, so it fails
    # closed for every response until a provider-session boundary.
    assert _authorized(conversation, _generation(session)) is None
    _speak(conversation, "Open Calculator")
    assert _authorized(conversation, _generation(session)) is None
    conversation.invalidate_response_requests()  # transport replaced
    assert _authorized(conversation, _generation(session)) is not None


async def test_c4_contested_tools_say_nothing_ran_and_how_to_recover():
    from jarvis.capabilities.discovery import CapabilityResolver
    from jarvis.capabilities.runtime import CapabilityRuntime
    from jarvis.voice.hands_goal_tools import HandsGoalAgentTools

    class Never:
        async def execute_goal(self, **kwargs):
            raise AssertionError("nothing may run while contested")

    class NoAuthority:
        def close(self):
            pass

    session, rt_session, conversation, _b = _bridge()
    _speak(conversation, "Open Notepad")
    output = _results(session, _generation(session))
    rt_session.chat_ctx.items.append(output)
    _speak(conversation, "Open Calculator")
    handle = _generation(session)
    hands = HandsGoalAgentTools(
        CapabilityRuntime(
            executors=(),
            resolver=CapabilityResolver((), builtins=()),
            authority=NoAuthority(),
        ),
        conversation,
        orchestrator=Never(),
    )
    result = await hands.use_computer(SimpleNamespace(speech_handle=handle))
    assert result["status"] == "request_unverified"
    assert result["execution_outcome"] == "not_started"
    assert "wake JARVIS again" in result["guidance"]
    research = ResearchAgentTools(
        CurrentResearchService(SimpleNamespace(provider_name="x", model_name="x")),
        conversation,
    )
    with pytest.raises(ToolError, match="unverified research request"):
        await research.search_web(SimpleNamespace(speech_handle=handle), "Calculator")
