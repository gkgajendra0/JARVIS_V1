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


class _QueuedTrack:
    """Stands in for the player's track AudioStream (a class iterator, like
    rtc.AudioStream, so a mixer timeout does not end it)."""

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.queue.get()


@pytest.mark.asyncio
async def test_clear_buffer_leaves_the_stock_output_player_running(monkeypatch):
    """Regression guard (PR #338, 29 Nov 2026). Clearing playback only drops
    the AudioSource queue, as before Memory V1. It must not stop, replace or
    reach into the pinned livekit OutputPlayer: its PortAudio callback also
    feeds the echo canceller's render reference. 05a92cf2 tore the player down
    on every clear (cut, distorted audio and Jarvis's own voice taken as user
    speech); db5813e1 emptied livekit's internal queues in place. Private
    audio does not depend on either: unverified output is held at the private
    output gate and never reaches the AudioSource."""
    from livekit.rtc.audio_mixer import AudioMixer
    from livekit.rtc.media_devices import OutputPlayer

    monkeypatch.setitem(
        sys.modules, "sounddevice", SimpleNamespace(OutputStream=_SilentDevice)
    )
    player = OutputPlayer(sample_rate=48_000, num_channels=1)
    player._mixer = AudioMixer(sample_rate=48_000, num_channels=1)
    track = _QueuedTrack()
    player._mixer.add_stream(track)
    output = MediaDevicesAudioOutput(SimpleNamespace(), output_device=None)
    cleared = []
    output._player = player
    output._source = SimpleNamespace(
        queued_duration=0.0, clear_queue=lambda: cleared.append(True)
    )
    await player.start()
    stream, play_task, mixer = player._stream, player._play_task, player._mixer
    try:
        for _ in range(10):
            track.queue.put_nowait(rtc.AudioFrame(b"\x01\x00" * 480, 48_000, 1, 480))
        for _ in range(200):
            if len(player._buffer) >= 9_600:
                break
            await asyncio.sleep(0.01)
        rendered = bytes(player._buffer)
        assert rendered
        output.clear_buffer()
        await asyncio.sleep(0)
        assert cleared == [True]
        assert output._player is player and player._mixer is mixer
        assert player._stream is stream and stream.active and not stream.stopped
        assert player._play_task is play_task and not play_task.done()
        assert bytes(player._buffer[: len(rendered)]) == rendered  # untouched
        for _ in range(10):
            track.queue.put_nowait(rtc.AudioFrame(b"\x02\x00" * 480, 48_000, 1, 480))
        for _ in range(200):
            if b"\x02\x00" in bytes(player._buffer):
                break
            await asyncio.sleep(0.01)
        assert b"\x02\x00" in bytes(player._buffer)  # the same chain plays on
    finally:
        await player.aclose()
