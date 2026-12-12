from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc

from jarvis.voice.media_devices_audio import (
    MediaDevicesAudioOutput,
    MediaDevicesConversationRuntime,
)


def test_production_output_requires_48khz(monkeypatch) -> None:
    checked: list[tuple[int | None, int]] = []

    def check_output_settings(**options) -> None:
        checked.append((options["device"], int(options["samplerate"])))

    fake_sounddevice = SimpleNamespace(
        PortAudioError=RuntimeError,
        check_output_settings=check_output_settings,
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sounddevice)

    MediaDevicesConversationRuntime._require_48k_output(49)

    assert checked == [(49, 48_000)]


def test_production_output_rejects_non_48khz_endpoint(monkeypatch) -> None:
    def check_output_settings(**options) -> None:
        del options
        raise ValueError("invalid sample rate")

    fake_sounddevice = SimpleNamespace(
        PortAudioError=RuntimeError,
        check_output_settings=check_output_settings,
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sounddevice)

    with pytest.raises(RuntimeError, match="48000 Hz"):
        MediaDevicesConversationRuntime._require_48k_output(54)


def test_playback_diagnostic_measures_nonzero_pcm() -> None:
    samples = np.array([0, 1_000, -2_000, 500], dtype=np.int16)
    frame = rtc.AudioFrame(
        data=samples.tobytes(),
        sample_rate=48_000,
        num_channels=1,
        samples_per_channel=samples.size,
    )

    peak_abs, sum_squares, sample_count = MediaDevicesAudioOutput._frame_energy(frame)

    assert peak_abs == 2_000
    assert sum_squares == pytest.approx(5_250_000.0)
    assert sample_count == 4
    assert MediaDevicesAudioOutput._rms_dbfs(sum_squares, sample_count) > -40.0


def test_playback_diagnostic_reads_livekit_player_state() -> None:
    player = SimpleNamespace(
        _buffer=bytearray(960),
        _stream=SimpleNamespace(active=True, stopped=False),
    )

    assert MediaDevicesAudioOutput._player_state(player) == (960, True, False)


@pytest.mark.asyncio
async def test_interruption_during_first_capture_discards_old_generation() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class Source:
        queued_duration = 0.0
        clears = 0
        calls = 0

        async def capture_frame(self, frame):
            self.calls += 1
            if self.calls == 1:
                entered.set()
                await release.wait()

        def clear_queue(self):
            self.clears += 1

    output = MediaDevicesAudioOutput(None, output_device=None)
    source = Source()
    output._source = source
    frame = rtc.AudioFrame(
        data=bytes(960), sample_rate=48_000, num_channels=1, samples_per_channel=480
    )
    old = asyncio.create_task(output.capture_frame(frame))
    await asyncio.wait_for(entered.wait(), timeout=1)
    output.clear_buffer()
    new = asyncio.create_task(output.capture_frame(frame))
    await asyncio.sleep(0)
    assert source.calls == 1
    release.set()
    await asyncio.wait_for(asyncio.gather(old, new), timeout=1)

    assert source.calls == 2
    assert source.clears == 2
    assert output._current_samples == 480
    assert output._current_segment_sequence == 2
    output.clear_buffer()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [RuntimeError("native failure"), asyncio.CancelledError()]
)
async def test_failed_first_submission_settles_once(error) -> None:
    class Source:
        queued_duration = 0.0

        async def capture_frame(self, frame):
            raise error

        def clear_queue(self):
            pass

    output = MediaDevicesAudioOutput(None, output_device=None)
    output._source = Source()
    frame = rtc.AudioFrame(
        data=bytes(960), sample_rate=48_000, num_channels=1, samples_per_channel=480
    )
    with pytest.raises(type(error)):
        await output.capture_frame(frame)
    quality = output.last_completed_quality
    assert quality is not None
    assert quality.sequence == 1
    assert quality.interrupted
    assert output._current_segment_sequence == 0
    output.flush()
    output.clear_buffer()
    assert output.last_completed_quality is quality
    await asyncio.wait_for(output.wait_for_playout(), timeout=1)


@pytest.mark.asyncio
async def test_clear_settles_pending_before_current_segment() -> None:
    class Source:
        queued_duration = 0.0

        async def capture_frame(self, frame):
            pass

        def clear_queue(self):
            pass

    output = MediaDevicesAudioOutput(None, output_device=None)
    output._source = Source()
    output._loop = asyncio.get_running_loop()
    frame = rtc.AudioFrame(
        data=bytes(960), sample_rate=48_000, num_channels=1, samples_per_channel=480
    )
    await output.capture_frame(frame)
    output.flush()
    await output.capture_frame(frame)
    output.clear_buffer()
    quality = output.last_completed_quality
    assert quality is not None
    assert quality.sequence == 2
    assert quality.interrupted
    assert not output._segments
    await asyncio.wait_for(output.wait_for_playout(), timeout=1)
