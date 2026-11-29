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
    # Silenced in place: the PortAudio callback may be between len() and slice.
    assert output._player._buffer == bytearray(len(b"private queued PCM"))


class _QueuedTrack:
    """Stands in for the player's track AudioStream (a class iterator, like
    rtc.AudioStream, so a mixer timeout does not end it)."""

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.queue.get()


async def _stock_player(monkeypatch):
    """The pinned livekit OutputPlayer and AudioMixer; only the PortAudio
    device is replaced."""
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
    output._player = player
    output._source = SimpleNamespace(queued_duration=0.0, clear_queue=lambda: None)
    await player.start()
    return output, player, track


def _pcm_values(buffer) -> set[int]:
    return set(np.frombuffer(bytes(buffer), dtype=np.int16).tolist())


def _count(buffer, value) -> int:
    return int(np.count_nonzero(np.frombuffer(bytes(buffer), dtype=np.int16) == value))


async def _until(condition, seconds=2.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["render_buffer", "mixed_queue"])
async def test_clear_flushes_the_stock_player_in_place(monkeypatch, location):
    """Live voice test, 29 Nov 2026 (05a92cf2): clearing retired the player
    and aborted the PortAudio stream, so every interruption cut the audio,
    restarted the device cold and dropped the echo canceller's render
    reference. A clear empties the queues but stops nothing."""
    output, player, track = await _stock_player(monkeypatch)
    stream, play_task = player._stream, player._play_task
    old = rtc.AudioFrame(b"\x01\x00" * 480, 48_000, 1, 480)
    try:
        if location == "mixed_queue":
            player._mixer._queue.put_nowait(
                rtc.AudioFrame(b"\x01\x00" * 4800, 48_000, 1, 4800)
            )
        else:
            for _ in range(50):
                track.queue.put_nowait(old)
            await _until(lambda: len(player._buffer) >= 96_000 // 2)
        output.clear_buffer()
        await asyncio.sleep(0.25)
        assert _pcm_values(player._buffer) <= {0}
        assert player._mixer._queue.qsize() == 0
        # Nothing was torn down: same player, device stream and mixer loop.
        assert output._player is player
        assert player._stream is stream and stream.active
        assert player._play_task is play_task and not play_task.done()
        # Fresh audio plays through the same chain, with nothing old in it.
        fresh = rtc.AudioFrame(b"\x02\x00" * 480, 48_000, 1, 480)
        for _ in range(20):
            track.queue.put_nowait(fresh)
        await _until(lambda: _count(player._buffer, 2) >= 9_600)
        assert _pcm_values(player._buffer) <= {0, 2}
    finally:
        await player.aclose()


@pytest.mark.asyncio
async def test_clear_leaves_at_most_one_mixer_chunk_in_flight(monkeypatch):
    """A contribution the mixer is already assembling cannot be recalled; it
    is bounded by one mixer chunk (100 ms at the stock blocksize)."""
    output, player, track = await _stock_player(monkeypatch)
    old = rtc.AudioFrame(b"\x01\x00" * 480, 48_000, 1, 480)
    try:
        for _ in range(3):  # 30 ms: the mixer is waiting inside a chunk
            track.queue.put_nowait(old)
        await asyncio.sleep(0.02)
        output.clear_buffer()
        await asyncio.sleep(0.3)
        assert _count(player._buffer, 1) <= player._mixer._chunk_size
        assert player._stream.active
    finally:
        await player.aclose()


@pytest.mark.asyncio
async def test_clear_empties_the_track_stream_ring_without_closing_it():
    from livekit.rtc._utils import RingQueue

    output = MediaDevicesAudioOutput(SimpleNamespace(), output_device=None)
    ring = RingQueue(10)
    for item in range(5):
        ring.put(item)
    stream = SimpleNamespace(_queue=ring)
    output._source = SimpleNamespace(queued_duration=0.0, clear_queue=lambda: None)
    output._player = SimpleNamespace(
        _buffer=bytearray(b"pcm"), _track_streams={"TR": (stream, object())}
    )
    output.clear_buffer()
    assert len(ring._queue) == 0
    assert output._player._track_streams["TR"][0] is stream
    # The mixer's next read waits for new audio instead of spinning on a
    # still-set event with an empty ring (which froze the event loop).
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(ring.get(), 0.2)
    ring.put("fresh")
    assert await asyncio.wait_for(ring.get(), 0.2) == "fresh"


@pytest.mark.asyncio
async def test_clear_keeps_the_track_streams_end_marker():
    from livekit.rtc._utils import RingQueue

    output = MediaDevicesAudioOutput(SimpleNamespace(), output_device=None)
    ring = RingQueue(10)
    ring.put("old")
    ring.put(None)
    output._source = SimpleNamespace(queued_duration=0.0, clear_queue=lambda: None)
    output._player = SimpleNamespace(
        _buffer=bytearray(), _track_streams={"TR": (SimpleNamespace(_queue=ring), 0)}
    )
    output.clear_buffer()
    assert await asyncio.wait_for(ring.get(), 0.2) is None


@pytest.mark.asyncio
async def test_real_output_chain_survives_a_clear(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "sounddevice", SimpleNamespace(OutputStream=_SilentDevice)
    )
    # Real AudioSource, LocalAudioTrack, AudioStream, AudioMixer and OutputPlayer;
    # only the final PortAudio device is replaced, so no hardware is opened.
    devices = rtc.MediaDevices()
    output = MediaDevicesAudioOutput(devices, output_device=None)
    await output.start()
    player, source = output._player, output._source
    stream, play_task = player._stream, player._play_task
    try:
        await output.capture_frame(rtc.AudioFrame(b"\x01\x00" * 4800, 48_000, 1, 4800))
        await _until(lambda: bool(player._buffer))
        output.clear_buffer()
        await asyncio.sleep(0.25)
        await output.capture_frame(rtc.AudioFrame(b"\x02\x00" * 4800, 48_000, 1, 4800))
        assert output._player is player and output._source is source
        assert player._stream is stream and stream.active
        assert player._play_task is play_task and not play_task.done()
        await _until(lambda: _count(player._buffer, 2) > 0)
        assert _pcm_values(player._buffer) <= {0, 2}
    finally:
        await output.aclose()
