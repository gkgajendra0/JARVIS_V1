"""Every started playback segment settles exactly once, in FIFO order.

Covers both production renderers (LiveKit MediaDevices output and the opt-in
direct comparison renderer) and scripted silent-audio recovery on top of them.
These are software accounting guarantees; whether the physical device stopped
emitting sound is not observable here.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc
from livekit.agents.llm import ChatMessage
from livekit.agents.voice.speech_handle import SpeechHandle

from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice import silent_audio_recovery as recovery_module
from jarvis.voice.audio import LocalAudioOutput
from jarvis.voice.daily_driver_direct_audio import DailyDriverDirectOutput
from jarvis.voice.media_devices_audio import MediaDevicesAudioOutput
from jarvis.voice.silent_audio_recovery import SilentRealtimeAudioRecovery


def frame(value=1234, count=480, rate=48_000, channels=1):
    return rtc.AudioFrame(
        np.full(count * channels, value, np.int16).tobytes(), rate, channels, count
    )


class Source:
    queued_duration = 0.0

    def __init__(self, fail_on=None):
        self.calls = 0
        self.fail_on = fail_on

    async def capture_frame(self, frame):
        self.calls += 1
        if self.fail_on is not None and self.calls == self.fail_on:
            raise RuntimeError("native submission failed")

    def clear_queue(self):
        pass


def media_output(source=None):
    output = MediaDevicesAudioOutput(None, output_device=None)
    output._source = source or Source()
    output._loop = asyncio.get_running_loop()
    return output


def finished(output):
    events = []
    output.on("playback_finished", events.append)
    return events


# -- LiveKit MediaDevices renderer --------------------------------------------


@pytest.mark.asyncio
async def test_failure_after_several_frames_settles_the_open_segment_once():
    output = media_output(Source(fail_on=3))
    events = finished(output)
    await output.capture_frame(frame())
    await output.capture_frame(frame())
    with pytest.raises(RuntimeError, match="native submission failed"):
        await output.capture_frame(frame())
    assert [event.interrupted for event in events] == [True]
    assert output.last_completed_quality.sequence == 1
    await asyncio.wait_for(output.wait_for_playout(), 1)
    # The next response starts its own segment rather than inheriting one.
    await output.capture_frame(frame())
    assert output.started_segment_sequence == 2
    assert output.captured_playout_segments == 2


@pytest.mark.asyncio
async def test_resampling_failure_settles_an_open_segment_and_keeps_the_error():
    output = media_output()
    events = finished(output)
    await output.capture_frame(frame())
    with pytest.raises(ValueError, match="mono"):
        await output.capture_frame(frame(channels=2))
    assert [event.interrupted for event in events] == [True]
    await asyncio.wait_for(output.wait_for_playout(), 1)


@pytest.mark.asyncio
async def test_out_of_order_timers_complete_segments_fifo_with_their_own_quality():
    output = media_output()
    events = finished(output)
    await output.capture_frame(frame(value=8000))
    output.flush()
    await output.capture_frame(frame(value=20))
    output.flush()
    first, second = list(output._segments)
    output._finish_segment(second)  # the newer timer fires first
    assert events == []  # completion counters carry no ID: wait for the head
    output._finish_segment(first)
    assert output.last_completed_quality.sequence == 1
    assert output.last_completed_quality.peak_abs == 8000
    await asyncio.sleep(0.1)  # the deferred second completion re-arms itself
    assert len(events) == 2 and not any(event.interrupted for event in events)
    quality = output.last_completed_quality
    assert quality.sequence == 2 and quality.peak_abs == 20
    assert quality.duration_seconds == pytest.approx(0.01)
    await asyncio.wait_for(output.wait_for_playout(), 1)


@pytest.mark.asyncio
async def test_stale_timer_after_clear_cannot_settle_again():
    output = media_output()
    events = finished(output)
    await output.capture_frame(frame())
    output.flush()
    segment = output._segments[0]
    output.clear_buffer()
    output._finish_segment(segment)
    assert len(events) == 1 and events[0].interrupted


# -- LocalAudioOutput (base of the direct comparison renderer) -----------------


@pytest.mark.asyncio
async def test_local_resampler_failure_does_not_count_a_segment(monkeypatch):
    output = LocalAudioOutput(output_device=None)

    def broken(_frame):
        raise RuntimeError("resampler failed")

    monkeypatch.setattr(output, "_frames_at_target_rate", broken)
    with pytest.raises(RuntimeError, match="resampler failed"):
        await output.capture_frame(frame())
    output.flush()
    assert output.captured_playout_segments == 0
    await asyncio.wait_for(output.wait_for_playout(), 1)


# -- direct comparison renderer ---------------------------------------------------


def play(output, samples=480):
    data = np.empty((samples, 1), np.int16)
    output._playback_callback(
        data, samples, SimpleNamespace(outputBufferDacTime=1.0, currentTime=1.0), None
    )
    return data


@pytest.mark.asyncio
async def test_direct_lease_loss_mid_segment_settles_and_keeps_quality_aligned():
    output = DailyDriverDirectOutput(output_device=None)
    output._loop = asyncio.get_running_loop()
    events = finished(output)
    checks = iter([True] * 4 + [False] * 100)
    with pytest.raises(asyncio.CancelledError):
        await output.capture_frame(
            frame(count=1920), lease_current=lambda: next(checks)
        )
    assert [event.interrupted for event in events] == [True]
    assert output.last_completed_quality.sequence == 1
    await asyncio.wait_for(output.wait_for_playout(), 1)
    # A lease lost before any chunk leaves no orphan quality evidence.
    with pytest.raises(asyncio.CancelledError):
        await output.capture_frame(frame(value=99), lease_current=lambda: False)
    assert output.started_segment_sequence == 1
    await output.capture_frame(frame(value=777))
    output.flush()
    play(output)
    await asyncio.sleep(0)
    assert output.last_completed_quality.sequence == 2
    assert output.last_completed_quality.peak_abs == 777


@pytest.mark.asyncio
async def test_direct_cancellation_during_backpressure_settles_once():
    output = DailyDriverDirectOutput(output_device=None, max_buffer_seconds=0.01)
    output._loop = asyncio.get_running_loop()
    events = finished(output)
    writer = asyncio.create_task(output.capture_frame(frame(count=1920)))
    await asyncio.sleep(0.05)
    assert not writer.done()  # blocked on renderer backpressure
    writer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await writer
    output.clear_buffer()  # the SDK's own interruption clear afterwards
    writer.cancel()  # repeated cancellation is harmless
    assert [event.interrupted for event in events] == [True]
    await asyncio.wait_for(output.wait_for_playout(), 1)


@pytest.mark.asyncio
async def test_direct_completion_without_a_counted_segment_keeps_evidence():
    output = DailyDriverDirectOutput(output_device=None)
    output._loop = asyncio.get_running_loop()
    await output.capture_frame(frame(value=500))
    evidence = output._quality[0]
    output.on_playback_finished(playback_position=0.0, interrupted=True)
    output.on_playback_finished(playback_position=0.0, interrupted=True)  # spurious
    assert output.last_completed_quality.sequence == evidence.sequence
    assert not output._quality


# -- scripted silent-audio recovery on the real renderer --------------------------


class PartialSpeech:
    """Scripted TTS that submits PCM and then fails mid-synthesis."""

    def __init__(self, *, frames=2, fail=True, block=None):
        self.frames, self.fail, self.block = frames, fail, block
        self.closed = False
        self.started = asyncio.Event()

    async def speak(self, output, text):
        for _ in range(self.frames):
            await output.capture_frame(frame(value=9000))
        self.started.set()
        if self.block is not None:
            await self.block.wait()
        if self.fail:
            raise RuntimeError("synthesis stream broke")
        output.flush()

    async def aclose(self):
        self.closed = True


def recovery_on(output, speech):
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, "Remember my car is a Jimny")
    recovery = SilentRealtimeAudioRecovery(
        JarvisConfig(),
        conversation=conversation,
        output_getter=lambda: output,
        speech_factory=lambda _: speech,
    )
    recovery.bind_unplayed_turn_policy(allow=lambda turn: True)
    handle = SpeechHandle.create()
    conversation.bind_response_request(handle.id)
    recovery.observe_speech(
        SimpleNamespace(source="generate_reply", speech_handle=handle)
    )
    message = ChatMessage(role="assistant", content=["Noted."])
    handle._item_added([message])
    turn = conversation.accept_turn(
        ConversationRole.ASSISTANT, "Noted.", external_item_id=message.id
    )
    return conversation, recovery, turn


@pytest.fixture
def short_grace(monkeypatch):
    monkeypatch.setattr(recovery_module, "_NO_AUDIO_GRACE_SECONDS", 0.02)
    monkeypatch.setattr(recovery_module, "_QUALITY_WAIT_SECONDS", 0.5)


@pytest.mark.asyncio
async def test_partial_synthesis_failure_settles_the_replay_segment(short_grace):
    output = media_output()
    events = finished(output)
    speech = PartialSpeech()
    _conversation, recovery, turn = recovery_on(output, speech)
    recovery.observe_turn(turn)
    await asyncio.gather(*tuple(recovery._tasks), return_exceptions=True)
    assert [event.interrupted for event in events] == [True]
    assert recovery._active_replay is None and speech.closed
    await asyncio.wait_for(output.wait_for_playout(), 1)
    # A later native response cannot inherit the abandoned scripted segment.
    before = output.captured_playout_segments
    await output.capture_frame(frame())
    assert output.captured_playout_segments == before + 1
    recovery.invalidate()
    assert len(events) == 1  # settled exactly once


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["new_activity", "new_response", "standby", "close"])
async def test_invalidation_mid_replay_settles_once_without_touching_newer_audio(
    short_grace, event
):
    output = media_output()
    events = finished(output)
    block = asyncio.Event()
    speech = PartialSpeech(fail=False, block=block)
    conversation, recovery, turn = recovery_on(output, speech)
    recovery.observe_turn(turn)
    await asyncio.wait_for(speech.started.wait(), 1)
    tasks = tuple(recovery._tasks)
    if event == "new_activity":
        conversation.begin_user_activity()
        recovery.observe_user_state(SimpleNamespace(new_state="speaking"))
    elif event == "new_response":
        recovery.observe_speech(
            SimpleNamespace(
                source="generate_reply", speech_handle=SpeechHandle.create()
            )
        )
    elif event == "standby":
        conversation.invalidate_response_requests(suspend=True)
        recovery.close()
    else:
        conversation.close()
        recovery.close()
    # Newer native audio begins in the next generation.
    await output.capture_frame(frame(value=4321))
    block.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert [e.interrupted for e in events] == [True]
    assert output._current_samples == 480  # the newer audio was not cleared
    assert recovery._active_replay is None and speech.closed


@pytest.mark.asyncio
async def test_cleanup_failure_preserves_the_original_replay_error(short_grace, caplog):
    output = media_output()
    speech = PartialSpeech()
    _conversation, recovery, turn = recovery_on(output, speech)

    def broken_clear():
        raise OSError("renderer gone")

    output.clear_buffer = broken_clear
    recovery.observe_turn(turn)
    await asyncio.gather(*tuple(recovery._tasks), return_exceptions=True)
    assert "synthesis stream broke" in caplog.text
    assert "Could not settle scripted recovery audio" in caplog.text
    assert recovery._active_replay is None
