"""One voice request through the real runtime, session and Gemini plugin.

Live voice test at ef19ef95 (1 Dec 2026, lab memory-v1-voice-gate-ef19ef95-
c5df6e9a6c1a401fbb5d4448584bd481): three of four wakes ended without a
committed user turn and a private follow-up timed out while held. The order
of events that caused it is reproduced here with synthetic network events
only; everything else is the production path:

- the runtime's real session loop (``_run_one_session_owned``) with its
  inactivity timer, wake guard, private output gate and reply settlement;
- a real LiveKit ``AgentSession`` running ``JarvisVoiceAgent`` and the stock
  ``livekit.plugins.google`` realtime session (only its network task is
  replaced; server content is fed to the plugin's own handler);
- the canonical conversation bridge and the speaker evidence book;
- real project voice memory over a real archive (encrypted store not needed).

Gemini behaviour reproduced (pinned plugin 1.8.3, _handle_server_content):
it creates a reply generation as soon as it hears the end of user speech,
streams its audio, closes the output on generation_complete, and publishes
the FINAL input transcript only with turn_complete, which it delays until it
estimates the reply has finished playing. Interim input transcripts arrive
with the audio.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
import pytest_asyncio
from google.genai import types
from livekit.agents import AgentSession
from livekit.agents import vad as lk_vad
from livekit.agents.voice.io import AudioOutput, AudioOutputCapabilities
from livekit.plugins.google.realtime import realtime_api
from test_project_voice import Wake, settle
from test_project_voice import lab as project_lab

from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.identity import speaker_turn
from jarvis.identity.speaker_turn import SpeakerTurnAudio
from jarvis.memory.live_context import LiveContext
from jarvis.voice import canonical_active_speaker_runtime as canonical
from jarvis.voice.canonical_active_speaker_runtime import (
    CanonicalActiveSpeakerRuntimeController,
)
from jarvis.voice.livekit_session import LiveKitConversationBridge

lab = project_lab

# Short wake windows make the race deterministic and fast; the provider's
# final input deliberately arrives after them, as it did live.
WINDOW = 1.2
PCM = b"\x10\x00" * 2400  # 0.1 s of 24 kHz mono audio per chunk


class Speaker(AudioOutput):
    """The device sink: records what would be heard, plays in real time."""

    def __init__(self):
        super().__init__(
            label="lifecycle-speaker",
            sample_rate=None,
            capabilities=AudioOutputCapabilities(pause=False),
        )
        self.heard: list[tuple[float, bytes]] = []
        self._pending = 0.0
        self._finish = None

    async def capture_frame(self, frame):
        await super().capture_frame(frame)
        if not self._pending:
            # Like the device output: the first frame of a segment is playing.
            self.on_playback_started(created_at=time.time())
        self.heard.append((time.monotonic(), bytes(frame.data)))
        self._pending += frame.duration

    def flush(self):
        super().flush()
        duration, self._pending = self._pending, 0.0
        if not duration:
            return
        loop = asyncio.get_running_loop()
        self._finish = loop.call_later(
            min(duration, 0.3),
            lambda: self.on_playback_finished(
                playback_position=duration, interrupted=False
            ),
        )

    def clear_buffer(self):
        duration, self._pending = self._pending, 0.0
        if self._finish is not None:
            self._finish.cancel()
            self._finish = None
        self.on_playback_finished(playback_position=duration, interrupted=True)


class LocalVAD(lk_vad.VAD):
    """Production runs an explicit local VAD (create_voice_session), so the
    provider's own speech events do not drive the user state; the test drives
    it the way local VAD does. No audio input exists, so this one is silent."""

    def __init__(self):
        super().__init__(capabilities=lk_vad.VADCapabilities(update_interval=0.032))

    def stream(self):
        return _SilentStream(self)


class _SilentStream(lk_vad.VADStream):
    async def _main_task(self):
        async for _ in self._input_ch:
            pass


class Audio:
    def __init__(self):
        self.output = Speaker()

    def activate_session(self, *_args, **_kwargs):
        return None

    def deactivate_session(self):
        return None


class Voices:
    """The enrolled-speaker scorer. Scores whatever the test says the most
    recent speech was (activity audio and accepted turns alike)."""

    def __init__(self):
        self.current = 0.72  # owner
        self.calls = 0

    def score(self, samples, sample_rate):
        del samples, sample_rate
        self.calls += 1
        return SimpleNamespace(
            max_reference_cosine=self.current,
            state="scored",
            embedding_ms=1.0,
            reason_codes=(),
        )


OWNER, OTHER = 900, 300  # PCM levels that stand for two voices
_RATE = 16_000
_FRAME = 320  # 20 ms


class HeardVoices:
    """Scores the audio it is actually given (real rolling capture): the
    owner when most speech samples are the owner's level."""

    def __init__(self):
        self.calls = 0

    def score(self, samples, sample_rate):
        del sample_rate
        self.calls += 1
        speech = samples[samples != 0]
        owner = np.count_nonzero(speech == OWNER) / max(1, speech.size)
        return SimpleNamespace(
            max_reference_cosine=0.72 if owner >= 0.5 else 0.2,
            state="scored",
            embedding_ms=1.0,
            reason_codes=(),
        )


def _heard_quality(samples, sample_rate):
    """Like the production segment gate: at least 1.5 s of speech."""
    speech = np.count_nonzero(samples)
    return SimpleNamespace(
        accepted=speech >= 1.5 * sample_rate,
        rms_dbfs=-20.0,
        reason_codes=()
        if speech >= 1.5 * sample_rate
        else ("speaker_segment_too_short",),
    )


class Harness:
    def __init__(
        self,
        voice_memory,
        monkeypatch,
        memory_service,
        real_capture=False,
        model_adapter=None,
    ):
        self.audio = Audio()
        self.real_capture = real_capture
        self.voices = HeardVoices() if real_capture else Voices()
        self.mic_level = 0
        self._mic = None
        self.model = None
        self.session = None
        self.bridge = None
        self.task = None
        monkeypatch.setattr(realtime_api.RealtimeSession, "_main_task", _offline)
        # Local desktop reads need a real capability runtime; not under test.
        monkeypatch.setattr(
            canonical,
            "LocalReadAgentTools",
            lambda *_a, **_k: SimpleNamespace(tools=[]),
        )
        monkeypatch.setattr(
            canonical,
            "assess_speaker_segment",
            _heard_quality
            if real_capture
            else lambda samples, sample_rate: SimpleNamespace(
                accepted=True, rms_dbfs=-20.0, reason_codes=()
            ),
        )

        def snapshot(capture, *, clear=True):
            del capture, clear
            now = time.monotonic()
            return SpeakerTurnAudio(
                samples=np.full(16_000 * 3, 900, dtype=np.int16),
                sample_rate=16_000,
                start_monotonic=now - 3.0,
                end_monotonic=now,
            )

        if not real_capture:
            monkeypatch.setattr(
                speaker_turn.InMemorySpeakerTurnCapture,
                "snapshot_recent_audio",
                snapshot,
            )
        else:
            original_init = speaker_turn.InMemorySpeakerTurnCapture.__init__
            harness = self

            def remember(capture, *args, **kwargs):
                original_init(capture, *args, **kwargs)
                harness.capture = capture  # the wake's real rolling capture

            monkeypatch.setattr(
                speaker_turn.InMemorySpeakerTurnCapture, "__init__", remember
            )
        self.capture = None
        config = replace(
            JarvisConfig(),
            speaker_evidence_enforcement=True,
            speaker_shadow_enabled=True,
            initial_request_timeout_seconds=WINDOW,
            follow_up_timeout_seconds=WINDOW,
        )

        def session_factory(_config):
            self.model = realtime_api.RealtimeModel(
                api_key="offline-test-only",
                input_audio_transcription={},
                output_audio_transcription={},
            )
            if model_adapter is not None:
                self.model = model_adapter(self.model)
            self.session = AgentSession(llm=self.model, vad=LocalVAD())
            conversation = ConversationSession()
            self.bridge = LiveKitConversationBridge(
                self.session,
                conversation,
                LiveContext(max_recent_turns=8),
                show_transcript=False,
            )
            return self.session, self.bridge

        self.runtime = CanonicalActiveSpeakerRuntimeController(
            config,
            self.audio,
            speaker_shadow_observer=self.voices,
            memory_runtime=SimpleNamespace(service=memory_service),
            capability_runtime=SimpleNamespace(),
            project_memory=voice_memory,
            session_factory=session_factory,
        )

    # --- the wake --------------------------------------------------------

    async def start(self, *, loop_sessions=False):
        run = (
            self.runtime._run_one_session
            if loop_sessions
            else self.runtime._run_one_session_owned
        )
        self.task = asyncio.create_task(run())
        for _ in range(300):
            if (
                self.model is not None
                and self.model._sessions
                and self.runtime._agent_state == "listening"
            ):
                await asyncio.sleep(0.3)  # wake setup (project catalog) settles
                if self.real_capture:
                    self._mic = asyncio.create_task(self._microphone())
                return
            await asyncio.sleep(0.01)
        raise AssertionError("session did not start")

    async def _microphone(self):
        """Real-time 16 kHz mono frames into the runtime's real rolling
        capture, at the level of whoever is speaking (0 = silence)."""
        next_frame = time.monotonic()
        while True:
            delay = next_frame - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.capture.push_frame(
                np.full(_FRAME, self.mic_level, dtype=np.int16).tobytes(),
                sample_rate=_RATE,
                num_channels=1,
                samples_per_channel=_FRAME,
                observed_at_monotonic=next_frame,
            )
            next_frame += _FRAME / _RATE
            # Windows timer granularity can make sleep(.02) take ~.031 s.
            # Catch up instead of labelling 20 ms of PCM as 31 ms of speech.
            await asyncio.sleep(0)

    async def say(self, voice, seconds):
        """Someone speaks: local VAD onset, audio, end of speech."""
        self.session._update_user_state("speaking")
        self.mic_level = voice
        await asyncio.sleep(seconds)
        self.mic_level = 0
        self.session._update_user_state("listening")

    @property
    def rt(self):
        return next(iter(self.model._sessions))

    @property
    def ended(self) -> bool:
        return self.task.done() or self.runtime._active_end.is_set()

    @property
    def conversation(self):
        return self.bridge.conversation

    def user_turns(self):
        return [
            t.text for t in self.conversation.turns if t.role is ConversationRole.USER
        ]

    async def speak(self, seconds=0.3):
        """Local VAD: speech starts and ends."""
        self.session._update_user_state("speaking")
        await asyncio.sleep(seconds)
        self.session._update_user_state("listening")

    def gemini_answers(self, heard: str, answer: str, *, chunks=3, input_finished=None):
        """Gemini's reply to that speech: interim input, audio, output text,
        generation_complete. No final input yet."""
        rt = self.rt
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text=heard, finished=input_finished
                ),
                output_transcription=types.Transcription(text=answer),
                model_turn=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            inline_data=types.Blob(data=PCM, mime_type="audio/pcm")
                        )
                        for _ in range(chunks)
                    ],
                ),
                generation_complete=True,
            )
        )

    def gemini_turn_complete(self):
        """Gemini's estimate of playback is over: final input transcript."""
        self.rt._handle_server_content(types.LiveServerContent(turn_complete=True))

    def gemini_prepare(self, question: str, identity="prepare"):
        """Native blocking tool boundary: input finalizes before execution."""
        self.rt._start_new_generation()
        self.rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text=question)
            )
        )
        self.rt._handle_tool_calls(
            types.LiveServerToolCall(
                function_calls=[
                    types.FunctionCall(
                        id=identity, name="prepare_project_turn", args={}
                    )
                ]
            )
        )

    def heard_since(self, moment: float) -> int:
        return sum(1 for at, _ in self.audio.output.heard if at >= moment)

    async def stop(self):
        if self._mic is not None:
            self._mic.cancel()
        if self.task is None:
            return
        if not self.task.done():
            self.runtime._active_end.set()
            try:
                await asyncio.wait_for(self.task, 15)
            except Exception:  # noqa: BLE001 - teardown only
                self.task.cancel()


async def _offline(_self):
    await asyncio.Event().wait()


async def _until(condition, seconds):
    for _ in range(int(seconds / 0.02)):
        if condition():
            return True
        await asyncio.sleep(0.02)
    return condition()


async def _prepared(wake, question):
    turns = wake.runtime._project_turns
    previous = turns.metrics.tool_path_turns
    wake.gemini_prepare(question)
    if not await _until(lambda: turns.metrics.tool_path_turns > previous, 3):
        # Diagnose the real generation boundary without relaxing authorization
        # or printing private request content. Keep the original success gate.
        binding = wake.runtime._reply_settlement
        pytest.fail(
            f"Project prepare did not complete: "
            f"activity={wake.conversation.user_activity_epoch}, "
            f"chain_epoch={binding._chain_epoch}, "
            f"speech_epoch={binding.speech_epoch()}, "
            f"chain_active={binding._chain_active}, "
            f"open_handles={binding._open}, "
            f"awaiting_transcript={binding._chain_pre_turn}, "
            f"latest_matches_chain={binding.latest_user() == binding._chain_request}, "
            f"wake_ended={wake.ended}"
        )


@pytest_asyncio.fixture
async def wake(lab, learning, monkeypatch):
    voice = await lab.runtime()
    harness = Harness(voice, monkeypatch, learning.service)
    try:
        yield harness
    finally:
        await harness.stop()


# --- first turn -------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_prepared_ordinary_answer_streams_before_answer_turn_complete(wake):
    """Canonical input is verified at the blocking tool boundary; ordinary
    answer audio no longer waits for its own turn-complete to be audible."""
    await wake.start()
    await wake.speak()
    await _prepared(wake, "What is the capital of Nepal?")
    started = time.monotonic()
    wake.gemini_answers("", "Kathmandu.")
    assert await _until(lambda: wake.heard_since(started) > 0, 1.0)
    await asyncio.sleep(WINDOW + 0.6)  # Gemini's estimate of playback
    assert not wake.ended
    wake.gemini_turn_complete()
    assert await _until(
        lambda: wake.user_turns() == ["What is the capital of Nepal?"], 2.0
    )
    project = wake.runtime._project_turns
    assert project.metrics.unprepared_responses_blocked == 0
    assert project.metrics.repairs == 0


@pytest.mark.asyncio
async def test_held_project_request_waits_for_the_late_final_input_and_answers_once(
    wake, lab
):
    """A request that needs project context is held back and repaired. The
    wake stays open while Gemini's final transcript is still coming (here
    after both the wake window and the old fixed 5 s + 3 s repair wait), then
    exactly one answer is requested and heard; no "didn't catch that"."""
    seed = Wake(wake.runtime._project_memory)
    await seed.ask("create project called Nepal trip", "Done.")
    await seed.ask("We will take the Jimny.", "Noted.")
    seed.close()
    await settle(wake.runtime._project_memory)
    await wake.start()
    await wake.speak()
    wake.gemini_answers("Which vehicle did we choose for the Nepal trip?", "Hmm.")
    project = wake.runtime._project_turns
    assert await _until(lambda: project.metrics.unprepared_responses_blocked == 1, 2)
    await asyncio.sleep(8.6)  # longer than INTERRUPTION_TIMEOUT 5 s + 3 s
    assert not wake.ended
    wake.gemini_turn_complete()
    assert await _until(lambda: project.metrics.repairs == 1, 3.0), (
        project.metrics.snapshot(),
        wake.user_turns(),
        dict(wake.runtime._awaiting_input),
    )
    assert project.metrics.fallbacks == 0
    replacement_at = time.monotonic()
    wake.gemini_answers("", "You chose the Jimny.")
    assert await _until(lambda: wake.heard_since(replacement_at) > 0, 3.0)
    assert not wake.ended


# --- private follow-up --------------------------------------------------------


async def _private_wake(wake, lab):
    """Owner's first prepared turn; private context is in the live model."""
    seed = Wake(wake.runtime._project_memory)
    await seed.ask("create project called Nepal trip", "Done.")
    await seed.ask("We will take the Jimny.", "Noted.")
    seed.close()
    await settle(wake.runtime._project_memory)
    await wake.start()
    await wake.speak()
    await _prepared(wake, "How is the weather?")
    project = wake.runtime._project_turns
    assert project.metrics.repairs == 0
    assert await _until(lambda: project.private_released, 3.0)
    heard = time.monotonic()
    wake.gemini_answers("", "Where are you?")
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.heard_since(heard) > 0, 3.0)
    assert await _until(lambda: wake.runtime._agent_state == "listening", 3.0)
    return project


@pytest.mark.asyncio
async def test_in_window_follow_up_keeps_eligibility_when_final_input_is_late(
    wake, lab
):
    wake.runtime.config = replace(wake.runtime.config, follow_up_window_bounded=True)
    await _private_wake(wake, lab)
    await wake.speak()
    # Provider begins the pending request promptly but its canonical input
    # arrives only at the later tool boundary.
    wake.rt._start_new_generation()
    wake.rt._handle_server_content(
        types.LiveServerContent(
            input_transcription=types.Transcription(text="Which places can I visit?")
        )
    )
    # Production uses a bounded window: final input can arrive after both its
    # deadline and transcript grace even though speech began inside it.
    await asyncio.sleep(4.0)
    assert not wake.ended
    started = time.monotonic()
    previous = wake.runtime._project_turns.metrics.tool_path_turns
    wake.rt._handle_tool_calls(
        types.LiveServerToolCall(
            function_calls=[
                types.FunctionCall(
                    id="late-prepare", name="prepare_project_turn", args={}
                )
            ]
        )
    )
    assert await _until(
        lambda: wake.runtime._project_turns.metrics.tool_path_turns > previous, 3
    )
    wake.gemini_answers("", "Kathmandu and Pokhara.")
    wake.gemini_turn_complete()
    assert await _until(lambda: "Which places can I visit?" in wake.user_turns(), 2.0)
    assert wake.runtime._last_user_in_window
    assert await _until(lambda: wake.heard_since(started) > 0, 3.0)
    assert await _until(lambda: wake.runtime._agent_state == "listening", 3.0)
    await asyncio.sleep(0.2)
    assert not wake.ended


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [True, False])
async def test_owner_barge_in_during_reply_is_not_late_listening_window_speech(
    wake, lab, owner
):
    wake.runtime.config = replace(wake.runtime.config, follow_up_window_bounded=True)
    await _private_wake(wake, lab)
    await wake.speak()
    await _prepared(wake, "Explain Snowflake.")
    wake.gemini_answers("", "A long explanation.", chunks=30)
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.runtime._agent_state == "speaking", 2.0)
    # The old listening deadline can expire while the owner answer is playing.
    # This is an intentional barge-in, not speech after Jarvis went idle.
    wake.runtime._window_deadline = asyncio.get_running_loop().time() - 0.01
    wake.voices.current = 0.72 if owner else 0.2
    await wake.speak(seconds=0.1)
    request = "What is the capital of Japan instead?"
    started = time.monotonic()
    if owner:
        await _prepared(wake, request)
    else:
        wake.gemini_prepare(request)
    wake.gemini_answers("", "Tokyo.")
    wake.gemini_turn_complete()
    assert await _until(lambda: request in wake.user_turns(), 2.0)
    assert wake.runtime._last_user_in_window
    if owner:
        assert await _until(lambda: wake.heard_since(started) > 0, 3.0)
        assert await _until(
            lambda: any(
                turn.role is ConversationRole.ASSISTANT and turn.text == "Tokyo."
                for turn in wake.conversation.turns
            ),
            3.0,
        )
    else:
        assert await _until(lambda: wake.ended, 4.0)
        assert wake.heard_since(started) == 0


@pytest.mark.asyncio
async def test_owner_follow_up_held_for_its_late_transcript_is_then_heard(wake, lab):
    """13:16:52: the follow-up was held "pending_transcript" and the wake
    timed out before Gemini's final transcript. Nothing private is heard
    before that request is verified, the wake stays open while its transcript
    is still coming, and the reply plays once the owner is verified."""
    await _private_wake(wake, lab)
    await wake.speak()
    started = time.monotonic()
    wake.gemini_answers("Sagar, Madhya Pradesh", "It is sunny in Sagar.")
    await asyncio.sleep(WINDOW + 0.6)  # Gemini's estimate of playback
    assert wake.heard_since(started) == 0  # not verified yet: held
    assert not wake.ended
    wake.gemini_turn_complete()
    assert await _until(lambda: "Sagar, Madhya Pradesh" in wake.user_turns(), 2.0)
    # Deliberately skipped preparation: once the exact final request is
    # verified, already-known context permits this held answer in place.
    assert wake.runtime._project_turns.metrics.repairs == 0
    assert await _until(lambda: wake.heard_since(started) > 0, 3.0)
    assert not wake.ended


@pytest.mark.asyncio
async def test_another_speakers_follow_up_is_never_heard_and_ends_the_wake(wake, lab):
    await _private_wake(wake, lab)
    wake.voices.current = 0.21  # someone else
    await wake.speak()
    started = time.monotonic()
    wake.gemini_answers("Which hotel did we book?", "The private hotel.")
    await asyncio.sleep(WINDOW + 0.5)
    assert wake.heard_since(started) == 0
    assert not wake.ended  # still waiting for that request's transcript
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.ended, 4.0)
    assert wake.heard_since(started) == 0


@pytest.mark.asyncio
async def test_missing_final_input_ends_the_wake_without_disclosure(
    wake, lab, monkeypatch
):
    monkeypatch.setattr(canonical, "FINAL_INPUT_WAIT_SECONDS", 2.0, raising=False)
    await _private_wake(wake, lab)
    wake.voices.current = None  # too short to score: unknown
    await wake.speak()
    started = time.monotonic()
    wake.gemini_answers("Mm.", "The private hotel.")
    assert await _until(lambda: wake.ended, 6.0)  # bounded, no turn_complete
    assert wake.heard_since(started) == 0
    assert "Mm." not in wake.user_turns()


@pytest.mark.asyncio
async def test_a_noise_onset_with_no_reply_does_not_hold_the_wake_open(wake):
    await wake.start()
    await wake.speak(0.1)  # a cough; Gemini does not answer
    assert await _until(lambda: wake.ended, WINDOW + 1.5)


@pytest.mark.asyncio
async def test_shutdown_while_a_private_reply_is_held_releases_nothing(wake, lab):
    await _private_wake(wake, lab)
    wake.voices.current = None
    await wake.speak()
    started = time.monotonic()
    wake.gemini_answers("Mm.", "The private hotel.")
    await asyncio.sleep(0.3)
    wake.runtime._active_end.set()
    await asyncio.wait_for(wake.task, 15)
    assert wake.heard_since(started) == 0


def test_replies_to_speech_after_the_bounded_window_register_no_pending_input():
    """Background speech that began after the follow-up window closed does not
    hold the wake open, even when Gemini answers it."""

    async def check():
        runtime = CanonicalActiveSpeakerRuntimeController(
            JarvisConfig(), SimpleNamespace(), session_factory=lambda _c: (None, None)
        )
        conversation = ConversationSession()
        conversation.start()
        conversation.begin_user_activity()
        settlement = SimpleNamespace(current_request=lambda _epoch: None)
        runtime._outside_window_epochs.add(conversation.user_activity_epoch)
        runtime._provider_reply_started(conversation, settlement)
        assert runtime._awaiting_input == {}
        conversation.begin_user_activity()  # speech inside the window
        runtime._provider_reply_started(conversation, settlement)
        assert list(runtime._awaiting_input) == [conversation.user_activity_epoch]

    asyncio.run(check())


@pytest.mark.asyncio
async def test_noise_answered_without_words_is_not_awaited_after_its_turn_ends(
    wake, lab
):
    """Gemini answered a noise: its turn ends with no input words, so no final
    transcript will ever come. The repair stops waiting at turn_complete (not
    after the 20 s bound), says it did not catch that, and the wake ends on
    its normal window."""
    seed = Wake(wake.runtime._project_memory)
    await seed.ask("create project called Nepal trip", "Done.")
    seed.close()
    await settle(wake.runtime._project_memory)
    await wake.start()
    await wake.speak(0.1)
    wake.gemini_answers("", "Hmm?")  # held back: nothing to route
    project = wake.runtime._project_turns
    assert await _until(lambda: project.metrics.unprepared_responses_blocked == 1, 2)
    wake.gemini_turn_complete()  # no input words: no final transcript
    # Within the fixed 3 s wait after turn_complete, far below the 20 s bound.
    assert await _until(lambda: project.metrics.fallbacks == 1, 6.0)
    heard = time.monotonic()
    wake.gemini_answers("", "Sorry, I didn't catch that.")
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.heard_since(heard) > 0, 3.0)
    assert await _until(lambda: wake.ended, WINDOW + 3.0)
    assert wake.user_turns() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("repairing", [False, True])
async def test_a_reply_finishing_keeps_a_newer_request_awaited(repairing):
    """Barge-in over the tail of a reply: Gemini starts the newer reply (its
    final input still coming) before the old one stops playing. The old
    reply finishing must not drop the newer request's pending wait."""

    class _Events:
        def __init__(self):
            self.handlers = {}

        def on(self, event, callback):
            self.handlers.setdefault(event, []).append(callback)
            return callback

        def emit(self, event, value):
            for callback in tuple(self.handlers.get(event, ())):
                callback(value)

    session = _Events()
    bridge = LiveKitConversationBridge(
        session,
        ConversationSession(),
        LiveContext(max_recent_turns=8),
        show_transcript=False,
    )
    runtime = CanonicalActiveSpeakerRuntimeController(
        JarvisConfig(), SimpleNamespace(), session_factory=lambda _c: (session, bridge)
    )
    runtime._session_factory(runtime.config)
    bridge.conversation.start()
    runtime._active_end = asyncio.Event()
    runtime._project_turns = SimpleNamespace(reply_pending=lambda: repairing)
    state = lambda old, new: session.emit(
        "agent_state_changed", SimpleNamespace(old_state=old, new_state=new)
    )
    state("initializing", "listening")
    bridge.conversation.begin_user_activity()  # the owner's request (epoch 1)
    loop = asyncio.get_running_loop()
    runtime._awaiting_input[1] = loop.time() + 20
    state("listening", "speaking")  # its reply plays
    bridge.conversation.begin_user_activity()  # barge-in (epoch 2)
    runtime._awaiting_input[2] = loop.time() + 20  # Gemini's newer reply started
    state("speaking", "listening")  # the old reply's playout ends
    assert list(runtime._awaiting_input) == ([1, 2] if repairing else [2])
