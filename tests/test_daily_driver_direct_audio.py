import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc

from jarvis.voice.daily_driver_direct_audio import DailyDriverDirectOutput


def frame(value=1234, count=480):
    return rtc.AudioFrame(np.full(count, value, np.int16).tobytes(), 48000, 1, count)


def play(output):
    data = np.empty((480, 1), np.int16)
    output._playback_callback(
        data, 480, SimpleNamespace(outputBufferDacTime=1.01, currentTime=1), None
    )
    return data


@pytest.mark.asyncio
async def test_cancel_clears_owned_buffer_and_keeps_aec_rendering_silence():
    rendered = []
    output = DailyDriverDirectOutput(
        output_device=None,
        apm=SimpleNamespace(
            process_reverse_stream=lambda f: rendered.append(bytes(f.data))
        ),
    )
    await output.capture_frame(frame())
    assert np.all(play(output) == 1234)
    await output.capture_frame(frame())
    output.clear_buffer()
    assert np.all(play(output) == 0)
    assert rendered[-1] == bytes(960)
    assert output._stream is None  # no device teardown is used for clear


@pytest.mark.asyncio
async def test_pause_is_reversible_and_cancel_invalidates_backpressured_writer():
    output = DailyDriverDirectOutput(output_device=None, max_buffer_seconds=0.01)
    await output.capture_frame(frame())
    output.pause()
    assert np.all(play(output) == 0)
    output.resume()
    assert np.all(play(output) == 1234)
    await output.capture_frame(frame())
    writing = asyncio.create_task(output.capture_frame(frame(9000)))
    await asyncio.sleep(0)
    assert not writing.done()
    output.clear_buffer()
    await asyncio.wait_for(writing, 1)
    assert np.all(play(output) == 0)


@pytest.mark.asyncio
async def test_completion_follows_consumed_samples_including_pause():
    output = DailyDriverDirectOutput(output_device=None)
    completed = []
    output.on("playback_finished", completed.append)
    await output.capture_frame(frame())
    output.flush()
    assert completed == []
    output.pause()
    play(output)
    assert completed == []
    output.resume()
    play(output)
    assert len(completed) == 1
    assert completed[0].playback_position == 0.01


@pytest.mark.asyncio
async def test_cancel_discards_forward_resampler_state_only():
    output = DailyDriverDirectOutput(output_device=None)
    output._resampler = object()
    output._resampler_input_rate = 24000
    output._reverse_resampler = object()
    reference = output._reverse_resampler
    output.clear_buffer()
    assert output._resampler is None
    assert output._resampler_input_rate is None
    assert output._reverse_resampler is reference


@pytest.mark.asyncio
async def test_stereo_frame_is_rejected_before_queueing():
    output = DailyDriverDirectOutput(output_device=None)
    stereo = rtc.AudioFrame(bytes(1920), 48000, 2, 480)
    with pytest.raises(ValueError, match="mono"):
        await output.capture_frame(stereo)
    assert np.all(play(output) == 0)


@pytest.mark.asyncio
async def test_completed_quality_follows_native_segment():
    output = DailyDriverDirectOutput(output_device=None)
    await output.capture_frame(frame())
    output.flush()
    play(output)
    quality = output.last_completed_quality
    assert quality is not None
    assert quality.sequence == 1
    assert quality.peak_abs == 1234
    assert not quality.interrupted
    await output.capture_frame(frame(9000))
    output.clear_buffer()
    assert output.last_completed_quality.sequence == 2
    assert output.last_completed_quality.interrupted
