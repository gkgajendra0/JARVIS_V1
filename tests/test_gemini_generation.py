"""A model-initiated Gemini generation must not cancel the tool that is executing.

Real LiveKit ``AgentSession``/``AgentActivity`` and the real
livekit-plugins-google 1.8.3 ``RealtimeSession``; only the Gemini websocket is
scripted. Physical evidence (7bcfc770): a model reply started while the current
Hands request was planning; with no user speech, the request was "superseded
during orchestration" (livekit/agents#8003).
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import types as pytypes

import pytest
from google.genai import types
from livekit.agents import Agent, AgentSession, RunContext, function_tool
from livekit.plugins import google
from livekit.plugins.google.realtime import realtime_api

from jarvis.voice import livekit_session as gemini_generation
from jarvis.voice.livekit_session import JarvisGeminiRealtimeModel


class ScriptedLive:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.tool_responses: list[str] = []

    async def send_client_content(self, **_kw) -> None:
        return None

    async def send_tool_response(self, **kw) -> None:
        self.tool_responses.extend(r.id for r in kw["function_responses"])

    async def send_realtime_input(self, **_kw) -> None:
        return None

    async def receive(self):
        while True:
            message = await self.inbox.get()
            if message is None:
                return
            yield message

    async def close(self) -> None:
        return None


@pytest.fixture
def scripted_gemini(monkeypatch):
    live = ScriptedLive()

    class Connect:
        async def __aenter__(self):
            return live

        async def __aexit__(self, *_exc):
            return False

    class Client:
        def __init__(self, *_a, **_k) -> None:
            self.aio = pytypes.SimpleNamespace(
                live=pytypes.SimpleNamespace(connect=lambda **_kw: Connect()),
                aclose=self._aclose,
            )

        async def _aclose(self) -> None:
            return None

    monkeypatch.setattr(realtime_api, "GenAIClient", Client)
    return live


def _tool_call(call_id: str) -> types.LiveServerMessage:
    return types.LiveServerMessage(
        tool_call=types.LiveServerToolCall(
            function_calls=[
                types.FunctionCall(id=call_id, name="use_computer", args={"goal": "x"})
            ]
        )
    )


def _content(**fields) -> types.LiveServerMessage:
    return types.LiveServerMessage(server_content=types.LiveServerContent(**fields))


async def _run(model_cls, live: ScriptedLive, trigger: types.LiveServerMessage):
    started = asyncio.Event()
    release = asyncio.Event()
    observed: dict[str, object] = {}

    class ComputerAgent(Agent):
        @function_tool()
        async def use_computer(self, context: RunContext, goal: str = "") -> str:
            """Run one computer goal."""
            observed["handle"] = context.speech_handle
            started.set()
            await release.wait()
            # What JARVIS's request lease checks before every step.
            observed["interrupted_at_completion"] = context.speech_handle.interrupted
            return "done"

    session = AgentSession(llm=model_cls(model="gemini-live-test", api_key="fictional"))
    await session.start(agent=ComputerAgent(instructions="test"))
    try:
        await asyncio.sleep(0.1)
        live.inbox.put_nowait(_tool_call("current-request"))
        await asyncio.wait_for(started.wait(), 5)
        await asyncio.sleep(0.3)  # the tool is executing in the background
        live.inbox.put_nowait(trigger)
        await asyncio.sleep(0.3)
        live.inbox.put_nowait(_content(generation_complete=True, turn_complete=True))
        await asyncio.sleep(0.3)
        release.set()
        for _ in range(50):
            if "current-request" in live.tool_responses:
                break
            await asyncio.sleep(0.05)
        return observed
    finally:
        await session.aclose()


MODEL_SPEECH = _content(
    output_transcription=types.Transcription(text="Nothing was changed.")
)


def test_plugin_version_is_the_one_the_override_was_validated_against() -> None:
    assert (
        importlib.metadata.version("livekit-plugins-google")
        == gemini_generation.VALIDATED_PLUGIN_VERSION
    )


@pytest.mark.asyncio
async def test_base_plugin_lets_model_speech_interrupt_the_executing_tool(
    scripted_gemini,
) -> None:
    """Reproduces the physical defect with the unmodified plugin session."""

    observed = await _run(google.realtime.RealtimeModel, scripted_gemini, MODEL_SPEECH)

    assert observed["interrupted_at_completion"] is True


@pytest.mark.asyncio
async def test_model_speech_no_longer_interrupts_the_executing_tool(
    scripted_gemini,
) -> None:
    observed = await _run(JarvisGeminiRealtimeModel, scripted_gemini, MODEL_SPEECH)

    assert observed["interrupted_at_completion"] is False
    assert "current-request" in scripted_gemini.tool_responses


@pytest.mark.asyncio
async def test_a_second_model_tool_call_no_longer_interrupts_the_executing_tool(
    scripted_gemini,
) -> None:
    observed = await _run(
        JarvisGeminiRealtimeModel, scripted_gemini, _tool_call("model-follow-up")
    )

    assert observed["interrupted_at_completion"] is False


@pytest.mark.asyncio
async def test_server_detected_user_speech_still_interrupts_the_tool(
    scripted_gemini,
) -> None:
    """Gemini's own VAD heard the user: cancellation is preserved."""

    observed = await _run(
        JarvisGeminiRealtimeModel, scripted_gemini, _content(interrupted=True)
    )

    assert observed["interrupted_at_completion"] is True


@pytest.mark.asyncio
async def test_new_user_input_transcription_still_interrupts_the_tool(
    scripted_gemini,
) -> None:
    observed = await _run(
        JarvisGeminiRealtimeModel,
        scripted_gemini,
        _content(input_transcription=types.Transcription(text="stop")),
    )

    assert observed["interrupted_at_completion"] is True
