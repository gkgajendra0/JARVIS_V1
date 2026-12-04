"""Stock Google plugin output EOF precedes its final input transcript.

Only the network task is replaced. Raw synthetic server content goes through
the installed plugin, AgentSession, canonical bridge and private output nodes.
"""

import asyncio

import pytest
from google.genai import types
from livekit.agents import AgentSession
from livekit.agents.voice.io import AudioOutput, AudioOutputCapabilities, TextOutput
from livekit.plugins.google.realtime import realtime_api

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.memory.live_context import LiveContext
from jarvis.memory.reply_settlement import ReplySettlement
from jarvis.voice.agent import JarvisVoiceAgent
from jarvis.voice.livekit_session import LiveKitConversationBridge
from jarvis.voice.private_output_gate import PrivateOutputGate, register_output_gate
from jarvis.voice.speaker_turn_evidence import SpeakerTurnEvidenceBook


class Speaker(AudioOutput):
    def __init__(self):
        super().__init__(
            label="test-speaker",
            sample_rate=None,
            capabilities=AudioOutputCapabilities(pause=False),
        )
        self.frames = []
        self.duration = 0.0

    async def capture_frame(self, frame):
        await super().capture_frame(frame)
        self.frames.append(bytes(frame.data))
        self.duration += frame.duration

    def flush(self):
        super().flush()
        if self.duration:
            duration, self.duration = self.duration, 0.0
            self.on_playback_finished(playback_position=duration, interrupted=False)

    def clear_buffer(self):
        self.flush()


class Captions(TextOutput):
    def __init__(self):
        super().__init__(label="test-captions", next_in_chain=None)
        self.text = []

    async def capture_text(self, text):
        self.text.append(text)

    def flush(self):
        pass


@pytest.mark.asyncio
async def test_stock_gemini_late_final_input_releases_private_audio_and_transcript(
    monkeypatch,
):
    async def no_network(_self):
        await asyncio.Event().wait()

    monkeypatch.setattr(realtime_api.RealtimeSession, "_main_task", no_network)
    model = realtime_api.RealtimeModel(
        api_key="offline-test-only",
        input_audio_transcription={},
        output_audio_transcription={},
    )
    conversation = ConversationSession()
    conversation.start()
    book = SpeakerTurnEvidenceBook(threshold=0.45, enforce=True, follow_up=False)
    settlement = ReplySettlement(
        speech_feed=True, activity_epoch=lambda: conversation.user_activity_epoch
    )
    speaker, captions = Speaker(), Captions()
    accepted = asyncio.Event()
    pcm = b"\x01\x00" * 240

    async with AgentSession(llm=model) as session:
        session.output.audio = speaker
        session.output.transcription = captions
        bridge = LiveKitConversationBridge(
            session,
            conversation,
            LiveContext(max_recent_turns=8),
            show_transcript=False,
        )
        bridge.add_accepted_turn_observer(book.observe_turn)
        bridge.add_accepted_turn_observer(settlement.observe)

        def verify(turn):
            if turn.role is ConversationRole.USER:
                book.resolve(turn.turn_id, score=0.8, reason="offline-owner")
                accepted.set()

        bridge.add_accepted_turn_observer(verify)
        session.on("speech_created", lambda _event: settlement.speech_started())
        gate = PrivateOutputGate(
            evidence=book, settlement=settlement, released=lambda: True
        )
        register_output_gate(session, gate)
        await asyncio.wait_for(session.start(JarvisVoiceAgent()), 3)
        rt = next(iter(model._sessions))
        conversation.begin_user_activity()
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="Which hotel?"),
                output_transcription=types.Transcription(text="The private hotel."),
                model_turn=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            inline_data=types.Blob(data=pcm, mime_type="audio/pcm")
                        )
                    ],
                ),
                generation_complete=True,
            )
        )
        assert rt._current_generation.audio_ch.closed
        assert rt._current_generation.text_ch.closed
        assert not accepted.is_set()  # stock plugin emitted only interim input

        # This crosses the previous five-second output-EOF grace. The actual
        # provider's final-input event must still be allowed to release output.
        await asyncio.sleep(5.2)
        assert not accepted.is_set()
        assert speaker.frames == [] and captions.text == []
        rt._handle_server_content(types.LiveServerContent(turn_complete=True))
        await asyncio.wait_for(accepted.wait(), 1)
        for _ in range(200):
            if speaker.frames and "".join(captions.text) == "The private hotel.":
                break
            await asyncio.sleep(0.01)
        assert speaker.frames == [pcm]
        assert "".join(captions.text) == "The private hotel."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_score,consensus,should_play,native_first",
    [
        (0.70, True, True, False),
        (0.20, True, False, False),
        (None, True, False, False),
        (0.70, False, False, False),
        (0.70, True, True, True),
        (0.20, True, False, True),
        (None, True, False, True),
        (0.70, False, False, True),
    ],
)
async def test_integrated_grouped_native_input_controls_private_playback(
    monkeypatch,
    second_score,
    consensus,
    should_play,
    native_first,
):
    """Real adapter/bridge/settlement/output gate; only network and biometrics simulated."""
    from types import SimpleNamespace

    import numpy as np

    from jarvis.identity.speaker_turn import InMemorySpeakerTurnCapture
    from jarvis.voice.canonical_active_speaker_runtime import (
        CanonicalActiveSpeakerRuntimeController,
    )
    from jarvis.voice.gemini_input_finality import (
        enable_input_finality,
        enable_lab_input_binding,
    )
    from jarvis.voice.parallel_input_finalizer import ParallelInputFinalizer
    from jarvis.voice.request_audio import RequestAudioBook

    async def no_network(_self):
        await asyncio.Event().wait()

    monkeypatch.setattr(realtime_api.RealtimeSession, "_main_task", no_network)
    model = realtime_api.RealtimeModel(
        api_key="offline-test-only",
        input_audio_transcription={},
        output_audio_transcription={},
    )
    conversation = ConversationSession()
    conversation.start()
    clock = [100.0]
    capture = InMemorySpeakerTurnCapture()
    requests = RequestAudioBook(capture, clock=lambda: clock[0], frozen=True)
    enable_input_finality(model)
    enable_lab_input_binding(
        model, lambda: requests, lambda: conversation.user_activity_epoch
    )
    evidence = SpeakerTurnEvidenceBook(threshold=0.45, enforce=True, follow_up=False)
    settlement = ReplySettlement(
        speech_feed=True, activity_epoch=lambda: conversation.user_activity_epoch
    )
    speaker, captions = Speaker(), Captions()
    closing = asyncio.Event()
    accepted = asyncio.Event()
    tasks = []
    scores = iter([0.80, second_score])
    inspected = []
    started, release, cancelled = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    finalizer = None

    async def transcribe(_wav, _latin):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "Which hotel?" if consensus else "Different words"

    async def inspect_part(part, **kwargs):
        inspected.append(part.samples.copy())
        return next(scores), "offline-simulated"

    runtime = SimpleNamespace(
        _speaker_evidence=evidence, _inspect_shadow_turn=inspect_part
    )

    def segment(value):
        conversation.begin_user_activity()
        requests.onset(conversation.user_activity_epoch, at=clock[0] + 0.3)
        if finalizer is not None:
            finalizer._activity(SimpleNamespace(new_state="speaking"))
        for _ in range(100):
            capture.push_frame(
                np.full(960, value, np.int16).tobytes(),
                sample_rate=48000,
                num_channels=1,
                samples_per_channel=960,
                observed_at_monotonic=clock[0],
            )
            clock[0] += 0.02
        requests.speech_ended()
        if finalizer is not None:
            finalizer._activity(SimpleNamespace(new_state="listening"))

    async with AgentSession(llm=model) as session:
        session.output.audio = speaker
        session.output.transcription = captions
        bridge = LiveKitConversationBridge(
            session,
            conversation,
            LiveContext(max_recent_turns=8),
            show_transcript=False,
        )
        bridge.user_turn_activity_for_input = requests.epoch_for_input
        bridge.lab_input_ready = requests.acceptable_input
        bridge.lab_input_waiting = requests.waiting_boundary
        bridge.lab_input_grace = 0.2
        bridge._jarvis_request_audio = requests
        if native_first:
            finalizer = ParallelInputFinalizer(
                bridge, transcribe, quiet_seconds=0.01
            )

        def reject():
            requests.close()
            closing.set()

        bridge.lab_input_rejected = reject
        bridge.add_accepted_turn_observer(evidence.observe_turn)
        bridge.add_accepted_turn_observer(settlement.observe)

        def verify(turn):
            if turn.role is not ConversationRole.USER:
                return
            parts = requests.segments_for_input(turn.external_item_id)
            _, audio = requests.settle(input_id=turn.external_item_id)
            assert audio is not None and len(parts) == 2
            tasks.append(
                asyncio.create_task(
                    CanonicalActiveSpeakerRuntimeController._inspect_grouped_shadow_turn(
                        runtime, parts, conversation_turn_id=turn.turn_id
                    )
                )
            )
            accepted.set()

        bridge.add_accepted_turn_observer(verify)
        session.on("speech_created", lambda _event: settlement.speech_started())
        gate = PrivateOutputGate(
            evidence=evidence,
            settlement=settlement,
            released=lambda: True,
            closing=closing.is_set,
            transcript_wait=1,
            on_denied=lambda _turn: closing.set(),
        )
        register_output_gate(session, gate)
        await asyncio.wait_for(session.start(JarvisVoiceAgent()), 3)
        rt = next(iter(model._sessions))
        segment(1000)
        segment(2000)
        rt._start_new_generation()
        pcm = b"\x01\x00" * 240
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="Which hotel?"),
                output_transcription=types.Transcription(text="The private hotel."),
                model_turn=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            inline_data=types.Blob(data=pcm, mime_type="audio/pcm")
                        )
                    ],
                ),
                generation_complete=True,
            )
        )
        await asyncio.sleep(0.05)
        assert not accepted.is_set() and speaker.frames == [] and captions.text == []
        if native_first:
            await asyncio.wait_for(started.wait(), 1)
            rt._handle_server_content(types.LiveServerContent(turn_complete=True))
            await asyncio.sleep(0.05)
            assert not accepted.is_set() and not closing.is_set()
            assert not cancelled.is_set()
            assert speaker.frames == [] and captions.text == []
            release.set()
            if consensus:
                await asyncio.wait_for(accepted.wait(), 1)
                await asyncio.gather(*tasks)
            assert not cancelled.is_set()
        else:
            if consensus:
                pending, finish = model._jarvis_input_boundary
                assert finish(pending(), "Which hotel?")
                await asyncio.wait_for(accepted.wait(), 1)
                await asyncio.gather(*tasks)
            rt._handle_server_content(types.LiveServerContent(turn_complete=True))
        for _ in range(100):
            if closing.is_set() or speaker.frames:
                break
            await asyncio.sleep(0.01)
        if should_play:
            assert speaker.frames == [pcm]
            assert not closing.is_set()
        else:
            assert speaker.frames == [] and captions.text == []
            assert closing.is_set()
        if consensus:
            assert len(inspected) == 2
            assert np.all(inspected[0] == 1000)
            assert np.all(inspected[1] == 2000)
        else:
            assert not accepted.is_set() and not inspected
        if finalizer is not None:
            await finalizer.aclose()
