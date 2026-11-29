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
