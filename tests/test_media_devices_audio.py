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


class _SilentDevice:
    active = False
    stopped = True

    def __init__(self, **kwargs):
        pass

    def start(self):
        self.active, self.stopped = True, False

    def abort(self):
        self.active, self.stopped = False, True

    def stop(self):
        self.abort()

    def close(self):
        self.abort()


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


def test_clear_buffer_removes_pcm_already_queued_in_the_render_player():
    output = MediaDevicesAudioOutput(SimpleNamespace(), output_device=None)
    cleared = []
    output._source = SimpleNamespace(
        queued_duration=0.2, clear_queue=lambda: cleared.append(True)
    )
    output._player = SimpleNamespace(
        _buffer=bytearray(b"private queued PCM"), _stream=None
    )
    output.clear_buffer()
    assert cleared == [True]
    assert output._player._buffer == bytearray()


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["mixed_queue", "inflight_contribution"])
async def test_clear_retires_stock_mixer_before_it_can_refill_render_buffer(
    monkeypatch, location
):
    from livekit.rtc.audio_mixer import AudioMixer
    from livekit.rtc.media_devices import OutputPlayer

    monkeypatch.setitem(
        sys.modules, "sounddevice", SimpleNamespace(OutputStream=_SilentDevice)
    )
    player = OutputPlayer(sample_rate=48_000, num_channels=1)
    mixer = AudioMixer(sample_rate=48_000, num_channels=1)
    player._mixer = mixer
    ready, resume = asyncio.Event(), asyncio.Event()
    pcm = b"\x01\x00" * 4800
    frame = rtc.AudioFrame(pcm, 48_000, 1, 4800)

    async def old_track():
        ready.set()
        await resume.wait()
        yield frame

    if location == "mixed_queue":
        mixer._queue.put_nowait(frame)
    else:
        mixer.add_stream(old_track())
        await asyncio.wait_for(ready.wait(), 1)
    output = MediaDevicesAudioOutput(SimpleNamespace(), output_device=None)
    output._player = player

    class Source:
        queued_duration = 0.0

        def clear_queue(self):
            pass

        async def aclose(self):
            pass

    output._source = Source()
    await player.start()
    # The actual stock player has not resumed its mixer consumer yet.
    output.clear_buffer()
    resume.set()
    try:
        await asyncio.sleep(0.05)
        assert player._buffer == bytearray()
        assert not player._stream.active
    finally:
        await output.aclose()


@pytest.mark.asyncio
async def test_fresh_audio_reopens_real_track_and_mixer_after_privacy_clear(
    monkeypatch,
):
    monkeypatch.setitem(
        sys.modules, "sounddevice", SimpleNamespace(OutputStream=_SilentDevice)
    )
    # Real AudioSource, LocalAudioTrack, AudioStream, AudioMixer and OutputPlayer;
    # only the final PortAudio device is replaced, so no hardware is opened.
    devices = rtc.MediaDevices()
    output = MediaDevicesAudioOutput(devices, output_device=None)
    await output.start()
    old_player, old_source = output._player, output._source
    old_pcm = b"\x01\x00" * 4800
    fresh_pcm = b"\x02\x00" * 4800
    try:
        await output.capture_frame(rtc.AudioFrame(old_pcm, 48_000, 1, 4800))
        for _ in range(100):
            if old_player._buffer:
                break
            await asyncio.sleep(0.01)
        assert old_player._buffer
        output.clear_buffer()
        await output.capture_frame(rtc.AudioFrame(fresh_pcm, 48_000, 1, 4800))
        assert output._player is not old_player
        assert output._source is not old_source
        for _ in range(100):
            if output._player._buffer:
                break
            await asyncio.sleep(0.01)
        assert output._player._buffer
        assert set(np.frombuffer(output._player._buffer, dtype=np.int16)) <= {0, 2}
        assert old_player._buffer == bytearray()
        assert old_player._play_task.done()
        assert not old_player._stream.active
    finally:
        await output.aclose()


@pytest.mark.asyncio
async def test_suspended_capture_cannot_restore_a_retired_generation(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "sounddevice", SimpleNamespace(OutputStream=_SilentDevice)
    )
    output = MediaDevicesAudioOutput(rtc.MediaDevices(), output_device=None)
    await output.start()
    source = output._source
    waiting, resume = asyncio.Event(), asyncio.Event()
    original = source.capture_frame

    async def delayed(frame):
        waiting.set()
        await resume.wait()
        await original(frame)

    monkeypatch.setattr(source, "capture_frame", delayed)
    frame = rtc.AudioFrame(b"\x01\x00" * 4800, 48_000, 1, 4800)
    task = asyncio.create_task(output.capture_frame(frame))
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        output.clear_buffer()
        retirement = output._retired_playback
        output.clear_buffer()  # Repeated clears retain the same cleanup task.
        assert output._retired_playback is retirement
        resume.set()
        await asyncio.wait_for(task, 1)
        assert output._player is None
        assert output._source is None
        assert output._current_samples == 0
        assert output._pending_playback_count == 0
    finally:
        resume.set()
        await output.aclose()
