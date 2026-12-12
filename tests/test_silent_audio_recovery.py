from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice.media_devices_audio import PlaybackQualitySnapshot
from jarvis.voice.silent_audio_recovery import (
    SilentRealtimeAudioRecovery,
    needs_scripted_recovery,
)


class FakeOutput:
    def __init__(self) -> None:
        self.last_completed_quality = quality(1, rms_dbfs=-20.0, peak_abs=10_000)
        self.started_segment_sequence = 1
        self.playback_generation = 0
        self.captures = []
        self.clears = 0

    async def capture_frame(self, frame, *, lease_current=None) -> None:
        assert lease_current is not None and lease_current()
        self.captures.append(frame)

    def clear_buffer(self) -> None:
        self.clears += 1
        self.playback_generation += 1


class FakeSpeech:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.closed = False

    async def speak(self, output, text: str) -> None:
        del output
        self.spoken.append(text)

    async def aclose(self) -> None:
        self.closed = True


class BlockingSpeech(FakeSpeech):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()

    async def speak(self, output, text: str) -> None:
        self.spoken.append(text)
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            # Simulate a cancellation-resistant provider attempting late PCM.
            await output.capture_frame("late frame")


def quality(
    sequence: int,
    *,
    rms_dbfs: float,
    peak_abs: int,
    interrupted: bool = False,
) -> PlaybackQualitySnapshot:
    return PlaybackQualitySnapshot(
        sequence=sequence,
        duration_seconds=1.0,
        peak_abs=peak_abs,
        rms_dbfs=rms_dbfs,
        interrupted=interrupted,
    )


def test_recovery_threshold_accepts_observed_silent_yes() -> None:
    assert needs_scripted_recovery(quality(2, rms_dbfs=-66.2, peak_abs=112)) is True


def test_recovery_threshold_rejects_normal_spoken_reply() -> None:
    assert needs_scripted_recovery(quality(2, rms_dbfs=-23.7, peak_abs=14_426)) is False


def test_recovery_threshold_rejects_interrupted_audio() -> None:
    assert not needs_scripted_recovery(
        quality(2, rms_dbfs=-70.0, peak_abs=50, interrupted=True)
    )


def setup_recovery(speech):
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, "Is it ready?")
    output = FakeOutput()
    recovery = SilentRealtimeAudioRecovery(
        JarvisConfig(),
        conversation=conversation,
        output_getter=lambda: output,
        speech_factory=lambda _: speech,
    )
    handle = SimpleNamespace(id="reply-1", interrupted=False, chat_items=[])
    conversation.bind_response_request(handle.id)
    recovery.observe_speech(
        SimpleNamespace(source="generate_reply", speech_handle=handle)
    )
    return conversation, output, recovery, handle


def accept_reply(
    conversation, output, recovery, handle, evidence, *, interrupted=False
):
    output.started_segment_sequence = evidence.sequence
    output.last_completed_quality = evidence
    handle.chat_items.append(SimpleNamespace(id="assistant-message", role="assistant"))
    turn = conversation.accept_turn(
        ConversationRole.ASSISTANT,
        "Yes.",
        external_item_id="assistant-message",
        interrupted=interrupted,
    )
    recovery.observe_turn(turn)
    return turn


async def settle(recovery):
    await asyncio.gather(*tuple(recovery._tasks), return_exceptions=True)


@pytest.mark.asyncio
async def test_silent_assistant_turn_replays_exact_text_once() -> None:
    speech = FakeSpeech()
    conversation, output, recovery, handle = setup_recovery(speech)
    turn = accept_reply(
        conversation,
        output,
        recovery,
        handle,
        quality(2, rms_dbfs=-66.2, peak_abs=112),
    )
    recovery.observe_turn(turn)
    await settle(recovery)
    assert speech.spoken == ["Yes."]
    assert speech.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence,interrupted",
    [
        (quality(2, rms_dbfs=-23.7, peak_abs=14_426), False),
        (quality(2, rms_dbfs=-66.2, peak_abs=112), True),
        (quality(3, rms_dbfs=-66.2, peak_abs=112), False),
    ],
)
async def test_non_silent_interrupted_or_ambiguous_quality_does_not_replay(
    evidence, interrupted
) -> None:
    speech = FakeSpeech()
    conversation, output, recovery, handle = setup_recovery(speech)
    accept_reply(
        conversation, output, recovery, handle, evidence, interrupted=interrupted
    )
    await settle(recovery)
    assert speech.spoken == []
    assert not speech.closed


@pytest.mark.asyncio
async def test_old_assistant_item_cannot_bind_to_newer_user_activity() -> None:
    speech = FakeSpeech()
    conversation, output, recovery, handle = setup_recovery(speech)
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, "New question")
    accept_reply(
        conversation,
        output,
        recovery,
        handle,
        quality(2, rms_dbfs=-66.2, peak_abs=112),
    )
    await settle(recovery)
    assert speech.spoken == []


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["new_activity", "standby", "close", "new_response"])
async def test_invalidation_fences_cancellation_resistant_recovery(event) -> None:
    speech = BlockingSpeech()
    conversation, output, recovery, handle = setup_recovery(speech)
    accept_reply(
        conversation,
        output,
        recovery,
        handle,
        quality(2, rms_dbfs=-66.2, peak_abs=112),
    )
    await asyncio.wait_for(speech.started.wait(), timeout=1)
    tasks = tuple(recovery._tasks)
    if event == "new_activity":
        conversation.begin_user_activity()
        recovery.observe_user_state(SimpleNamespace(new_state="speaking"))
    elif event == "standby":
        conversation.invalidate_response_requests(suspend=True)
        recovery.close()
    elif event == "new_response":
        recovery.observe_speech(SimpleNamespace(source="say"))
    else:
        conversation.close()
        recovery.close()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert output.captures == []
    assert speech.closed
    assert not recovery._tasks


@pytest.mark.asyncio
async def test_unrelated_assistant_item_cannot_consume_quality() -> None:
    speech = FakeSpeech()
    conversation, output, recovery, _handle = setup_recovery(speech)
    output.started_segment_sequence = 2
    output.last_completed_quality = quality(2, rms_dbfs=-66.2, peak_abs=112)
    recovery.observe_turn(
        conversation.accept_turn(
            ConversationRole.ASSISTANT, "Old reply", external_item_id="unrelated"
        )
    )
    await settle(recovery)
    assert not speech.spoken


@pytest.mark.asyncio
async def test_multiple_assistant_messages_make_quality_ambiguous():
    speech = FakeSpeech()
    conversation, output, recovery, handle = setup_recovery(speech)
    accept_reply(
        conversation,
        output,
        recovery,
        handle,
        quality(2, rms_dbfs=-66.2, peak_abs=112),
    )
    handle.chat_items.append(SimpleNamespace(id="second", role="assistant"))
    await settle(recovery)
    assert speech.spoken == []
