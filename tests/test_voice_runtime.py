from __future__ import annotations

import asyncio
from collections import defaultdict
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import (
    CloseEvent,
    CloseReason,
    ConversationItemAddedEvent,
    RunContext,
    UserInputTranscribedEvent,
    llm,
)
from livekit.agents.llm import ChatMessage

from jarvis.config import JarvisConfig
from jarvis.conversation import (
    ConversationRole,
    ConversationSession,
    ConversationStatus,
)
from jarvis.identity.speaker_turn import InMemorySpeakerTurnCapture
from jarvis.memory.live_context import LiveContext
from jarvis.voice.audio import LocalAudioOutput
from jarvis.voice.livekit_session import LiveKitConversationBridge
from jarvis.voice.runtime import VoiceRuntimeController, VoiceRuntimeState


class FakeSessionInput:
    def __init__(self) -> None:
        self.audio = None
        self.audio_enabled = True

    def set_audio_enabled(self, enabled: bool) -> None:
        self.audio_enabled = enabled


class FakeSessionOutput:
    def __init__(self) -> None:
        self.audio = None
        self.audio_enabled = True

    def set_audio_enabled(self, enabled: bool) -> None:
        self.audio_enabled = enabled


class FakeSpeechHandle:
    def __init__(self, session: FakeSession) -> None:
        self._session = session
        self._done = False

    async def wait_for_playout(self) -> None:
        if not self._session.auto_finish_replies:
            await self._session.reply_release.wait()
        self._done = True

    def exception(self):
        if not self._done:
            raise asyncio.InvalidStateError("speech is not complete")
        return self._session.reply_error


class FakeSession:
    def __init__(
        self,
        *,
        start_error: Exception | None = None,
        reply_error: BaseException | None = None,
        auto_finish_replies: bool = True,
    ) -> None:
        self.handlers: dict[str, list] = defaultdict(list)
        self.input = FakeSessionInput()
        self.output = FakeSessionOutput()
        self.started = asyncio.Event()
        self.reply_started = asyncio.Event()
        self.reply_release = asyncio.Event()
        self.auto_finish_replies = auto_finish_replies
        self.reply_error = reply_error
        self.generated_replies: list[dict[str, Any]] = []
        self.closed = False
        self.start_error = start_error
        self.interrupt_calls: list[bool] = []
        self.agent: Any | None = None
        self._global_run_state = None

    def on(self, event: str, callback):
        self.handlers[event].append(callback)
        return callback

    def emit(self, event: str, value: Any) -> None:
        for callback in tuple(self.handlers[event]):
            callback(value)

    async def start(self, *, agent: Any) -> None:
        self.agent = agent
        self.started.set()
        if self.start_error is not None:
            raise self.start_error

    def interrupt(self, *, force: bool = False) -> asyncio.Future[None]:
        self.interrupt_calls.append(force)
        future = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future

    def generate_reply(self, **kwargs) -> FakeSpeechHandle:
        self.generated_replies.append(dict(kwargs))
        self.reply_started.set()
        return FakeSpeechHandle(self)

    async def aclose(self) -> None:
        self.closed = True
        self.emit("close", CloseEvent(reason=CloseReason.USER_INITIATED))


class FakeAudio:
    def __init__(self) -> None:
        self.output = LocalAudioOutput(output_device=None)
        self.activated = False
        self.deactivated = False
        self.pre_roll_after_monotonic: float | None = None

    def activate_session(
        self,
        session_input,
        *,
        pre_roll_after_monotonic: float | None = None,
    ) -> None:
        del session_input
        self.activated = True
        self.pre_roll_after_monotonic = pre_roll_after_monotonic

    def deactivate_session(self) -> None:
        self.deactivated = True


class FakeScriptedSpeech:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.spoken: list[str] = []
        self.max_provider_retries: list[int | None] = []
        self.closed = False

    async def speak(
        self,
        output: LocalAudioOutput,
        text: str,
        *,
        max_provider_retries: int | None = None,
    ) -> None:
        del output
        self.spoken.append(text)
        self.max_provider_retries.append(max_provider_retries)
        self.started.set()
        await self.release.wait()

    async def aclose(self) -> None:
        self.closed = True


class FakeLocalStatusSpeech:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.spoken: list[str] = []
        self.started = asyncio.Event()

    async def speak(self, output: LocalAudioOutput, text: str) -> None:
        del output
        self.spoken.append(text)
        self.started.set()
        if self.error is not None:
            raise self.error


def _bridge(
    session: FakeSession,
    conversation: ConversationSession,
) -> LiveKitConversationBridge:
    return LiveKitConversationBridge(
        session,  # type: ignore[arg-type]
        conversation,
        LiveContext(max_recent_turns=8),
        show_transcript=False,
    )


def runtime_with_session(
    *,
    initial_timeout: float = 1,
    start_error: Exception | None = None,
) -> tuple[
    VoiceRuntimeController,
    FakeSession,
    ConversationSession,
    FakeAudio,
    FakeScriptedSpeech,
]:
    session = FakeSession(start_error=start_error)
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    scripted_speech = FakeScriptedSpeech()
    config = JarvisConfig(initial_request_timeout_seconds=initial_timeout)
    runtime = VoiceRuntimeController(
        config,
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        scripted_speech=scripted_speech,
    )
    return runtime, session, conversation, audio, scripted_speech


@pytest.mark.asyncio
async def test_startup_greeting_waits_for_tracking_readiness() -> None:
    import threading

    class Detector:
        async def wait_for_detection(self):
            await asyncio.Event().wait()

    class StartupAudio(FakeAudio):
        def __init__(self) -> None:
            super().__init__()
            self.detector = Detector()
            self.started = asyncio.Event()

        def set_overflow_handler(self, handler) -> None:
            del handler

        async def start(self) -> None:
            self.started.set()

        async def resume_wake(self, *, cooldown_seconds: float) -> None:
            del cooldown_seconds

        async def aclose(self) -> None:
            return None

    audio = StartupAudio()
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    readiness = threading.Event()
    calls: list[float] = []

    def wait_for_ready(timeout_seconds: float) -> bool:
        calls.append(timeout_seconds)
        return readiness.wait(timeout_seconds)

    runtime = VoiceRuntimeController(
        JarvisConfig(),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        startup_readiness_waiter=wait_for_ready,
        startup_readiness_timeout_seconds=1.0,
    )
    task = asyncio.create_task(runtime.run())
    await asyncio.wait_for(audio.started.wait(), timeout=1)
    await asyncio.sleep(0.05)
    assert session.reply_started.is_set() is False

    readiness.set()
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)
    assert calls == [1.0]

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_dev_control_connects_before_audio_start_and_marks_ready_after_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jarvis.dev_control import DevControlClient

    class Detector:
        async def wait_for_detection(self):
            await asyncio.Event().wait()

    class FakeDevControl:
        def __init__(self) -> None:
            self.connected = asyncio.Event()
            self.ready = asyncio.Event()

        async def run(self, *, approval_handler, shutdown_handler) -> None:
            del approval_handler, shutdown_handler
            self.connected.set()
            await asyncio.Event().wait()

        def mark_ready(self) -> None:
            assert audio.started is True
            self.ready.set()

    class StartupAudio(FakeAudio):
        def __init__(self) -> None:
            super().__init__()
            self.detector = Detector()
            self.started = False

        def set_overflow_handler(self, handler) -> None:
            del handler

        async def start(self) -> None:
            await asyncio.wait_for(control.connected.wait(), timeout=1)
            self.started = True

        async def resume_wake(self, *, cooldown_seconds: float) -> None:
            del cooldown_seconds

        async def aclose(self) -> None:
            return None

    control = FakeDevControl()
    audio = StartupAudio()
    monkeypatch.setattr(
        DevControlClient,
        "from_environment",
        classmethod(lambda cls: control),
    )
    runtime = VoiceRuntimeController(
        JarvisConfig(startup_greeting_enabled=False),
        audio,  # type: ignore[arg-type]
    )

    task = asyncio.create_task(runtime.run())
    await asyncio.wait_for(control.ready.wait(), timeout=1)
    assert control.connected.is_set() is True
    assert audio.started is True

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_startup_readiness_timeout_skips_greeting() -> None:
    class Detector:
        async def wait_for_detection(self):
            await asyncio.Event().wait()

    class StartupAudio(FakeAudio):
        def __init__(self) -> None:
            super().__init__()
            self.detector = Detector()

        def set_overflow_handler(self, handler) -> None:
            del handler

        async def start(self) -> None:
            return None

        async def resume_wake(self, *, cooldown_seconds: float) -> None:
            del cooldown_seconds

        async def aclose(self) -> None:
            return None

    audio = StartupAudio()
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    runtime = VoiceRuntimeController(
        JarvisConfig(),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        startup_readiness_waiter=lambda _timeout: False,
        startup_readiness_timeout_seconds=0.01,
    )
    task = asyncio.create_task(runtime.run())
    await asyncio.sleep(0.05)
    assert session.reply_started.is_set() is False
    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_startup_greeting_uses_realtime_conversation_voice() -> None:
    class Detector:
        async def wait_for_detection(self):
            await asyncio.Event().wait()

    class StartupAudio(FakeAudio):
        def __init__(self) -> None:
            super().__init__()
            self.detector = Detector()

        def set_overflow_handler(self, handler) -> None:
            del handler

        async def start(self) -> None:
            return None

        async def resume_wake(self, *, cooldown_seconds: float) -> None:
            del cooldown_seconds

        async def aclose(self) -> None:
            return None

    audio = StartupAudio()
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    local_speech = FakeLocalStatusSpeech()
    runtime = VoiceRuntimeController(
        JarvisConfig(),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        local_status_speech=local_speech,  # type: ignore[arg-type]
        startup_greeting_factory=lambda: "Good evening, sir.",
    )
    task = asyncio.create_task(runtime.run())
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)

    assert len(session.generated_replies) == 1
    reply = session.generated_replies[0]
    assert "Good evening, sir." in reply["instructions"]
    assert "Vary the wording naturally" in reply["instructions"]
    assert reply["allow_interruptions"] is False
    assert reply["input_modality"] == "text"
    assert session.output.audio is audio.output
    assert session.input.audio_enabled is False
    assert local_speech.spoken == []

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_gemini_lifecycle_reply_allows_server_side_interruptions() -> None:
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    runtime = VoiceRuntimeController(
        JarvisConfig(ai_provider="gemini"),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
    )

    await runtime._speak_ephemeral_realtime_message(
        audio.output,
        instructions="Say ready.",
        label="test lifecycle",
    )

    assert session.generated_replies[0]["allow_interruptions"] is True
    assert session.generated_replies[0]["input_modality"] == "text"


@pytest.mark.asyncio
async def test_startup_realtime_failure_does_not_use_local_voice() -> None:
    class Detector:
        async def wait_for_detection(self):
            await asyncio.Event().wait()

    class StartupAudio(FakeAudio):
        def __init__(self) -> None:
            super().__init__()
            self.detector = Detector()

        def set_overflow_handler(self, handler) -> None:
            del handler

        async def start(self) -> None:
            return None

        async def resume_wake(self, *, cooldown_seconds: float) -> None:
            del cooldown_seconds

        async def aclose(self) -> None:
            return None

    audio = StartupAudio()
    session = FakeSession(reply_error=RuntimeError("realtime voice failed"))
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    local_speech = FakeLocalStatusSpeech()
    runtime = VoiceRuntimeController(
        JarvisConfig(),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        local_status_speech=local_speech,  # type: ignore[arg-type]
    )

    task = asyncio.create_task(runtime.run())
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)
    await asyncio.sleep(0)

    assert local_speech.spoken == []
    assert runtime.state is VoiceRuntimeState.IDLE

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


def test_repeated_zero_turn_wakes_publish_degraded_then_recover() -> None:
    observations: list[tuple[str, str, dict[str, object]]] = []

    def observe(
        state: str,
        reason_code: str,
        summary: str,
        metadata: dict[str, object],
    ) -> None:
        del summary
        observations.append((state, reason_code, metadata))

    runtime, _, _, _, _ = runtime_with_session()
    runtime._voice_behavior_observer = observe

    runtime._note_wake_session_without_user_turn()
    runtime._note_wake_session_without_user_turn()
    assert observations == []

    runtime._note_wake_session_without_user_turn()
    assert observations[-1][0:2] == (
        "degraded",
        "voice_repeated_wake_without_user_turn",
    )
    assert observations[-1][2]["consecutive_zero_turn_sessions"] == 3

    runtime._note_committed_user_turn()
    assert observations[-1][0:2] == (
        "healthy",
        "voice_user_turn_recovered",
    )


def test_zero_turn_streak_resets_before_degradation() -> None:
    observations: list[tuple[str, str]] = []

    def observe(
        state: str,
        reason_code: str,
        summary: str,
        metadata: dict[str, object],
    ) -> None:
        del summary, metadata
        observations.append((state, reason_code))

    runtime, _, _, _, _ = runtime_with_session()
    runtime._voice_behavior_observer = observe

    runtime._note_wake_session_without_user_turn()
    runtime._note_wake_session_without_user_turn()
    runtime._note_committed_user_turn()
    runtime._note_wake_session_without_user_turn()
    runtime._note_wake_session_without_user_turn()

    assert observations == []


@pytest.mark.asyncio
async def test_proactive_prompt_suspends_initial_request_timeout_until_playout() -> (
    None
):
    session = FakeSession(auto_finish_replies=False)
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=0.03),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
    )

    task = asyncio.create_task(
        runtime._run_one_session(
            initial_instructions=(
                "Ask the owner which TV platform is in use and wait for the answer."
            ),
            initial_prompt_label="owner input prompt",
        )
    )
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)

    # The proactive question itself may be longer than the normal wake-flow
    # first-request timeout. It must not close the interaction while JARVIS is
    # still speaking the question.
    await asyncio.sleep(0.08)
    assert task.done() is False

    session.reply_release.set()
    await asyncio.sleep(0)
    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_wake_only_pause_gets_one_brief_realtime_acknowledgement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, session, _, audio, _ = runtime_with_session(initial_timeout=1)
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)

    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=42.0))
    await session.started.wait()
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)

    assert audio.pre_roll_after_monotonic == 42.0
    assert len(session.generated_replies) == 1
    reply = session.generated_replies[0]
    assert "invoked you and then paused" in reply["instructions"]
    assert "exactly one very short, natural acknowledgement" in reply["instructions"]
    assert "do not use or imitate a fixed phrase list" in reply["instructions"]
    assert reply["allow_interruptions"] is True
    assert reply["input_modality"] == "text"

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_immediate_owner_speech_suppresses_wake_acknowledgement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, session, _, _, _ = runtime_with_session(initial_timeout=1)
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.05)

    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=42.0))
    await session.started.wait()

    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0.08)

    assert session.generated_replies == []

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_owner_speech_uses_native_barge_in_after_acknowledgement_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession(auto_finish_replies=False)
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=1),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
    )
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)

    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=42.0))
    await session.started.wait()
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)

    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0)

    # Server-side Gemini/LiveKit activity handling owns the interruption. JARVIS
    # must not issue a second programmatic interrupt that can cancel the real turn.
    assert session.interrupt_calls == []

    session.reply_release.set()
    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


# -- wake acknowledgement races (live qualification at 8155df0d) ---------------
#
# The owner began speaking just as the acknowledgement was requested. Its
# generate_reply was still pending, so the owner's real response was bound to
# it ("generate_reply timed out waiting for generation_created"), the runtime
# logged the acknowledgement as played although no audio played, and its text
# transcript later reached scripted-TTS recovery.


class AckHandle(FakeSpeechHandle):
    """A LiveKit SpeechHandle: interruptible, with completion state."""

    def __init__(self, session: FakeSession) -> None:
        super().__init__(session)
        self.interrupted = False
        self.interrupt_calls = 0

    def done(self) -> bool:
        return self._done

    def interrupt(self, *, force: bool = False):
        del force
        self.interrupt_calls += 1
        self.interrupted = True
        self._session.reply_release.set()  # LiveKit ends the interrupted speech
        return self


class AckSession(FakeSession):
    def __init__(self) -> None:
        super().__init__(auto_finish_replies=False)
        self.handles: list[AckHandle] = []

    def generate_reply(self, **kwargs) -> AckHandle:
        self.generated_replies.append(dict(kwargs))
        handle = AckHandle(self)
        self.handles.append(handle)
        self.reply_started.set()
        return handle


def ack_runtime():
    session = AckSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    # The physical output's count of playback segments started so far.
    audio.output.started_segment_sequence = 0  # type: ignore[attr-defined]
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=1),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
    )
    return runtime, session, audio


@pytest.mark.asyncio
async def test_owner_speech_before_ack_audio_cancels_only_the_acknowledgement(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="jarvis.voice.runtime")
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)
    runtime, session, _ = ack_runtime()
    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=1.0))
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)
    (ack,) = session.handles

    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0.01)

    # Only the acknowledgement's own handle is cancelled (which releases its
    # pending generation); the session and the owner's turn are untouched.
    assert ack.interrupt_calls == 1
    assert session.interrupt_calls == []
    assert len(session.generated_replies) == 1  # no competing generation
    text = caplog.text
    assert "acknowledgement cancelled" in text
    assert "wake acknowledgement finished playing" not in text

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_owner_speech_after_ack_audio_started_keeps_native_barge_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)
    runtime, session, audio = ack_runtime()
    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=1.0))
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)
    (ack,) = session.handles
    audio.output.started_segment_sequence += 1  # its audio is playing

    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0)

    assert ack.interrupt_calls == 0  # provider-native barge-in owns it
    assert session.interrupt_calls == []

    session.reply_release.set()
    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_ack_without_audio_is_not_reported_as_played(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="jarvis.voice.runtime")
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)
    runtime, session, _ = ack_runtime()
    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=1.0))
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)

    session.reply_release.set()  # the generation ends with no playback segment
    await asyncio.sleep(0.01)

    assert "acknowledgement produced no audio; not reported as played" in caplog.text
    assert "wake acknowledgement finished playing" not in caplog.text

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_silent_owner_still_gets_one_played_acknowledgement_each_wake(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="jarvis.voice.runtime")
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)
    sessions: list[AckSession] = []

    def factory(_):
        session = AckSession()
        sessions.append(session)
        return session, _bridge(session, ConversationSession())

    audio = FakeAudio()
    audio.output.started_segment_sequence = 0  # type: ignore[attr-defined]
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=1),
        audio,  # type: ignore[arg-type]
        session_factory=factory,  # type: ignore[arg-type]
    )
    for cycle in range(3):  # repeated wake/sleep cycles on one runtime
        task = asyncio.create_task(
            runtime._run_one_session(pre_roll_after_monotonic=float(cycle))
        )
        while len(sessions) <= cycle:
            await asyncio.sleep(0)
        session = sessions[cycle]
        await asyncio.wait_for(session.reply_started.wait(), timeout=1)
        audio.output.started_segment_sequence += 1  # type: ignore[attr-defined]
        session.reply_release.set()  # the acknowledgement played
        await asyncio.sleep(0.01)
        runtime.request_shutdown()
        await asyncio.wait_for(task, timeout=1)
        runtime._shutdown.clear()  # the runtime stays up for the next wake
    assert [len(s.handles) for s in sessions] == [1, 1, 1]
    assert all(s.handles[0].interrupt_calls == 0 for s in sessions)
    assert caplog.text.count("wake acknowledgement finished playing") == 3


@pytest.mark.asyncio
async def test_standby_times_out_silently_without_local_voice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    local_speech = FakeLocalStatusSpeech()
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=1),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        local_status_speech=local_speech,  # type: ignore[arg-type]
    )
    monkeypatch.setattr("jarvis.voice.runtime._STANDBY_ACK_TIMEOUT_SECONDS", 0.01)

    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()
    assert session.agent is not None

    # Standby now requires the owner's accepted words to close the conversation
    # (12 Dec acceptance: "Okay. Andhra Bank" ended a session). Justified change.
    conversation.accept_turn(ConversationRole.USER, "Goodbye, Jarvis")
    tool_ctx = llm.ToolContext(session.agent.tools)
    function_call = llm.FunctionCall(
        name="enter_standby",
        arguments="{}",
        call_id="standby-timeout-test",
    )
    call_ctx = RunContext(
        session=session,  # type: ignore[arg-type]
        speech_handle=SimpleNamespace(num_steps=1),  # type: ignore[arg-type]
        function_call=function_call,
    )
    result = await llm.execute_function_call(
        llm.FunctionToolCall(
            name="enter_standby",
            arguments="{}",
            call_id="standby-timeout-test",
        ),
        tool_ctx,
        call_ctx=call_ctx,
    )

    assert result.raw_exception is None
    assert "Standby transition accepted" in str(result.raw_output)
    session.emit("agent_state_changed", SimpleNamespace(new_state="thinking"))
    await asyncio.wait_for(task, timeout=1)

    assert local_speech.spoken == []
    assert session.input.audio_enabled is False
    assert session.output.audio_enabled is True
    assert session.closed is True
    assert conversation.status is ConversationStatus.CLOSED


@pytest.mark.asyncio
async def test_semantic_standby_keeps_realtime_output_until_ack_finishes() -> None:
    runtime, session, conversation, audio, _ = runtime_with_session()
    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()
    assert runtime.state is VoiceRuntimeState.ACTIVE
    assert session.agent is not None

    # Standby now requires the owner's accepted words to close the conversation
    # (12 Dec acceptance: "Okay. Andhra Bank" ended a session). Justified change.
    conversation.accept_turn(ConversationRole.USER, "Goodbye, Jarvis")
    tool_ctx = llm.ToolContext(session.agent.tools)
    assert tool_ctx.get_function_tool("enter_standby") is not None
    function_call = llm.FunctionCall(
        name="enter_standby",
        arguments="{}",
        call_id="standby-test",
    )
    call_ctx = RunContext(
        session=session,  # type: ignore[arg-type]
        speech_handle=SimpleNamespace(num_steps=1),  # type: ignore[arg-type]
        function_call=function_call,
    )
    result = await llm.execute_function_call(
        llm.FunctionToolCall(
            name="enter_standby",
            arguments="{}",
            call_id="standby-test",
        ),
        tool_ctx,
        call_ctx=call_ctx,
    )
    assert result.raw_exception is None
    assert "exactly one brief, natural acknowledgement" in str(result.raw_output)
    assert session.input.audio_enabled is False
    assert session.output.audio_enabled is True
    assert session.interrupt_calls == []
    assert task.done() is False
    assert session.closed is False
    assert audio.deactivated is True

    # A late/in-flight user turn after standby acceptance must not extend the
    # conversation or trigger another response path.
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="late-user",
                role="user",
                content=["You up?"],
            )
        ),
    )

    # LiveKit may surface playback completion before the committed assistant
    # conversation item. Either event order must finish standby exactly once.
    audio.output.emit("playback_finished", object())
    assert task.done() is False

    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="standby-ack",
                role="assistant",
                content=["Very well, sir. I'll be standing by."],
            )
        ),
    )

    await asyncio.wait_for(task, timeout=1)

    assert audio.activated is True
    assert audio.deactivated is True
    assert session.closed is True
    assert conversation.status is ConversationStatus.CLOSED


@pytest.mark.asyncio
async def test_semantic_standby_deactivates_physical_microphone_immediately() -> None:
    runtime, session, conversation, audio, _ = runtime_with_session()
    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()
    assert session.agent is not None

    # Standby now requires the owner's accepted words to close the conversation
    # (12 Dec acceptance: "Okay. Andhra Bank" ended a session). Justified change.
    conversation.accept_turn(ConversationRole.USER, "Goodbye, Jarvis")
    tool_ctx = llm.ToolContext(session.agent.tools)
    call_ctx = RunContext(
        session=session,  # type: ignore[arg-type]
        speech_handle=SimpleNamespace(num_steps=1),  # type: ignore[arg-type]
        function_call=llm.FunctionCall(
            name="enter_standby",
            arguments="{}",
            call_id="standby-mic-cutoff",
        ),
    )
    result = await llm.execute_function_call(
        llm.FunctionToolCall(
            name="enter_standby",
            arguments="{}",
            call_id="standby-mic-cutoff",
        ),
        tool_ctx,
        call_ctx=call_ctx,
    )

    assert result.raw_exception is None
    assert session.input.audio_enabled is False
    assert audio.deactivated is True
    assert task.done() is False

    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="standby-ack-cutoff",
                role="assistant",
                content=["Standing by, sir."],
            )
        ),
    )
    audio.output.emit("playback_finished", object())
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_initial_timeout_ends_session_without_provider_activity() -> None:
    runtime, session, _, audio, _ = runtime_with_session(initial_timeout=0.01)

    await asyncio.wait_for(runtime._run_one_session(), timeout=1)

    assert session.closed is True
    assert audio.deactivated is True


@pytest.mark.asyncio
async def test_provider_start_failure_marks_conversation_failed_and_cleans_up() -> None:
    runtime, session, conversation, audio, _ = runtime_with_session(
        start_error=RuntimeError("provider unavailable")
    )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        await runtime._run_one_session()

    assert session.closed is True
    assert audio.deactivated is True
    assert conversation.status is ConversationStatus.FAILED


@pytest.mark.asyncio
async def test_speaker_shadow_submits_only_after_committed_user_item() -> None:
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    config = JarvisConfig(
        speaker_shadow_enabled=True,
        initial_request_timeout_seconds=1,
    )
    runtime = VoiceRuntimeController(
        config,
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
    )
    submitted = asyncio.Event()
    observed_turns = []

    async def inspect_shadow_turn(turn, *, audio_turn_id: str) -> None:
        del audio_turn_id
        observed_turns.append(turn)
        submitted.set()

    runtime._inspect_shadow_turn = inspect_shadow_turn  # type: ignore[method-assign]
    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()

    frame_samples = 1_000
    samples = np.full(frame_samples, 100, dtype=np.int16)
    assert session.input.audio.push_frame(
        rtc.AudioFrame(
            data=samples.tobytes(),
            sample_rate=1_000,
            num_channels=1,
            samples_per_channel=frame_samples,
        )
    )

    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    session.emit("user_state_changed", SimpleNamespace(new_state="listening"))
    await asyncio.sleep(0)
    assert observed_turns == []

    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(id="user-1", role="user", content=["Can you hear me?"])
        ),
    )
    await asyncio.wait_for(submitted.wait(), timeout=1)

    assert len(observed_turns) == 1
    assert observed_turns[0].duration_seconds == pytest.approx(1.0)
    np.testing.assert_array_equal(observed_turns[0].samples, samples)

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_real_user_assistant_turn_notifies_conversation_success() -> None:
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    observed: list[str] = []
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=1),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        conversation_success_observer=lambda: observed.append("success"),
    )

    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()

    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="user-success",
                role="user",
                content=["Can you hear me?"],
            )
        ),
    )
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="assistant-success",
                role="assistant",
                content=["Yes, I can hear you."],
            )
        ),
    )
    await asyncio.sleep(0)
    assert observed == []

    audio.output.emit(
        "playback_finished",
        SimpleNamespace(interrupted=False),
    )
    await asyncio.sleep(0)

    assert observed == ["success"]

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_interrupted_assistant_playback_does_not_accept_model_migration() -> None:
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    observed: list[str] = []
    runtime = VoiceRuntimeController(
        JarvisConfig(initial_request_timeout_seconds=1),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        conversation_success_observer=lambda: observed.append("success"),
    )

    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()

    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="user-interrupted",
                role="user",
                content=["Can you hear me?"],
            )
        ),
    )
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="assistant-interrupted",
                role="assistant",
                content=["Loud and clear."],
                interrupted=True,
            )
        ),
    )
    audio.output.emit(
        "playback_finished",
        SimpleNamespace(interrupted=True),
    )
    await asyncio.sleep(0)

    assert observed == []

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_active_speaker_shadow_uses_separate_paired_audio_window() -> None:
    session = FakeSession()
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    audio = FakeAudio()
    config = JarvisConfig(
        speaker_shadow_enabled=True,
        initial_request_timeout_seconds=1,
    )
    paired_capture = InMemorySpeakerTurnCapture(max_turn_seconds=2.0)
    runtime = VoiceRuntimeController(
        config,
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        active_speaker_audio_capture=paired_capture,
    )
    submitted = asyncio.Event()
    observed: list[tuple[object, object]] = []

    async def inspect_shadow_turn(
        turn,
        *,
        audio_turn_id: str,
        active_speaker_turn=None,
    ) -> None:
        del audio_turn_id
        observed.append((turn, active_speaker_turn))
        submitted.set()

    runtime._inspect_shadow_turn = inspect_shadow_turn  # type: ignore[method-assign]
    task = asyncio.create_task(runtime._run_one_session())
    await session.started.wait()

    canonical = np.full(1_000, 111, dtype=np.int16)
    paired = np.full(1_000, 222, dtype=np.int16)
    assert session.input.audio.push_frame(
        rtc.AudioFrame(
            data=canonical.tobytes(),
            sample_rate=1_000,
            num_channels=1,
            samples_per_channel=1_000,
        )
    )
    paired_capture.push_frame(
        paired.tobytes(),
        sample_rate=1_000,
        num_channels=1,
        samples_per_channel=1_000,
        observed_at_monotonic=50.0,
    )

    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="user-paired", role="user", content=["Testing paired audio"]
            )
        ),
    )
    await asyncio.wait_for(submitted.wait(), timeout=1)

    assert len(observed) == 1
    canonical_turn, paired_turn = observed[0]
    np.testing.assert_array_equal(canonical_turn.samples, canonical)
    assert paired_turn is not None
    np.testing.assert_array_equal(paired_turn.samples, paired)
    assert paired_turn.start_monotonic == pytest.approx(50.0)
    assert paired_turn.end_monotonic == pytest.approx(51.0)

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_update_approval_uses_realtime_voice_then_real_spoken_yes() -> None:
    runtime, session, _, audio, _ = runtime_with_session()
    task = asyncio.create_task(runtime._run_update_approval_session("a" * 40, "b" * 40))
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)

    assert len(session.generated_replies) == 1
    reply = session.generated_replies[0]
    assert (
        "A JARVIS software update is available. Shall I install it and restart now? "
        "Please answer yes or no."
    ) in reply["instructions"]
    assert reply["allow_interruptions"] is False
    assert reply["input_modality"] == "text"
    assert session.output.audio is audio.output

    # Let the runtime advance past prompt playout and enable decision capture.
    await asyncio.sleep(0)

    session.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(transcript="yes", is_final=True),
    )

    assert await asyncio.wait_for(task, timeout=1) is True
    assert audio.activated is True
    assert audio.deactivated is True
    assert session.closed is True


@pytest.mark.asyncio
async def test_startup_greeting_timeout_does_not_block_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Detector:
        async def wait_for_detection(self):
            await asyncio.Event().wait()

    class StartupAudio(FakeAudio):
        def __init__(self) -> None:
            super().__init__()
            self.detector = Detector()

        def set_overflow_handler(self, handler) -> None:
            del handler

        async def start(self) -> None:
            return None

        async def resume_wake(self, *, cooldown_seconds: float) -> None:
            del cooldown_seconds

        async def aclose(self) -> None:
            return None

    audio = StartupAudio()
    session = FakeSession(auto_finish_replies=False)
    conversation = ConversationSession()
    bridge = _bridge(session, conversation)
    runtime = VoiceRuntimeController(
        JarvisConfig(),
        audio,  # type: ignore[arg-type]
        session_factory=lambda _: (session, bridge),  # type: ignore[arg-type,return-value]
        startup_readiness_waiter=lambda _timeout: True,
    )
    monkeypatch.setattr(
        "jarvis.voice.runtime._REALTIME_LIFECYCLE_TIMEOUT_SECONDS",
        0.01,
    )

    task = asyncio.create_task(runtime.run())
    await asyncio.wait_for(session.reply_started.wait(), timeout=1)
    await asyncio.sleep(0.05)

    assert runtime.state is VoiceRuntimeState.IDLE

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)


# -- internal instruction text in assistant transcripts (live at 1b13dfb8) -------


def test_wake_ack_instructions_never_enter_the_conversation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Live 11:52:52Z: the ack's transcript was the wake-ack instructions
    followed by "Standing by." with 1.17 s of audio, i.e. only "Standing by."
    was spoken. Gemini transcribes the model-role instructions as part of its
    own turn; the bridge keeps only what was said to the owner."""
    from jarvis.voice.runtime import _WAKE_ACK_INSTRUCTIONS

    session = FakeSession()
    conversation = ConversationSession()
    conversation.start()
    _bridge(session, conversation)
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="ack",
                role="assistant",
                content=[_WAKE_ACK_INSTRUCTIONS + "Standing by."],
            )
        ),
    )
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(
                id="echo", role="assistant", content=[_WAKE_ACK_INSTRUCTIONS]
            )
        ),
    )
    assert [(t.role, t.text) for t in conversation.turns] == [
        (ConversationRole.ASSISTANT, "Standing by.")
    ]
    assert "contained internal text" in caplog.text
    assert _WAKE_ACK_INSTRUCTIONS not in caplog.text  # never logged either


def test_ordinary_assistant_transcripts_are_unchanged() -> None:
    session = FakeSession()
    conversation = ConversationSession()
    conversation.start()
    _bridge(session, conversation)
    reply = "The owner of the Yak and Yeti hotel is not known to me."
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(id="a", role="assistant", content=[reply])
        ),
    )
    assert [t.text for t in conversation.turns] == [reply]


def _assistant_item(session, item_id, text):
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=ChatMessage(id=item_id, role="assistant", content=[text])
        ),
    )


def test_an_echo_of_any_instruction_sent_on_the_session_is_removed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Formatted instructions (not registered prompts) are noted as they are
    sent through the bridged session, so their echo is recognised too."""
    session = FakeSession()
    conversation = ConversationSession()
    conversation.start()
    _bridge(session, conversation)
    said = "Correction: no project was created or switched. You are in Nepal trip."
    instructions = "Say only this, briefly: '" + said + "' Do not add anything else."
    session.generate_reply(instructions=instructions, allow_interruptions=True)
    assert session.generated_replies[-1]["instructions"] == instructions
    _assistant_item(session, "a", instructions + " " + said)
    _assistant_item(session, "b", said)
    assert [t.text for t in conversation.turns] == [said, said]


def test_reasoning_prose_never_becomes_an_assistant_turn_or_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from jarvis.voice.runtime import _WAKE_ACK_INSTRUCTIONS

    caplog.set_level("INFO")
    session = FakeSession()
    conversation = ConversationSession()
    conversation.start()
    _bridge(session, conversation)
    reasoning = (
        "The user has only said my wake word, so I should acknowledge briefly. "
        "Wait, let me re-read the instructions."
    )
    first = " ".join(_WAKE_ACK_INSTRUCTIONS.split()[:10])
    _assistant_item(session, "a", first + " " + reasoning)
    _assistant_item(session, "b", reasoning)
    assert list(conversation.turns) == []
    assert "turn dropped" in caplog.text
    assert "re-read" not in caplog.text and "invoked you" not in caplog.text


@pytest.mark.asyncio
async def test_vad_blip_after_wake_does_not_cancel_the_wake_acknowledgement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 12 Dec acceptance: a 9 ms "speaking" blip right after the wake word cancelled
    # the acknowledgement and the owner heard nothing until the 8 s timeout.
    runtime, session, _, _, _ = runtime_with_session(initial_timeout=1)
    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.05)

    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=42.0))
    await session.started.wait()

    session.emit("user_state_changed", SimpleNamespace(new_state="speaking"))
    await asyncio.sleep(0.01)
    session.emit("user_state_changed", SimpleNamespace(new_state="listening"))
    await asyncio.sleep(0.15)

    assert len(session.generated_replies) == 1

    runtime.request_shutdown()
    await asyncio.wait_for(task, timeout=1)
