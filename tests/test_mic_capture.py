"""Microphone capture under event-loop stalls (physical QueueFull at 7bcfc770).

The old path is exercised through the real ``livekit.rtc.MediaDevices.open_input``
and the real native ``AudioSource``/``AudioStream`` loopback; only PortAudio is
replaced by a thread that delivers numbered 10 ms blocks in real time.
"""

from __future__ import annotations

import asyncio
import struct
import sys
import threading
import time
import types
from typing import ClassVar

import numpy as np
import pytest
from livekit import rtc

from jarvis.voice.mic_capture import MicrophoneCapture

SAMPLE_RATE = 48_000
FRAME = 480


class RealtimeStream:
    """sounddevice.InputStream stand-in: one numbered 10 ms block every 10 ms."""

    instances: ClassVar[list[RealtimeStream]] = []

    def __init__(self, *, callback, blocksize=FRAME, **_options) -> None:
        self._callback = callback
        self._blocksize = blocksize
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.sent = 0
        RealtimeStream.instances.append(self)

    def _run(self) -> None:
        deadline = time.monotonic()
        while not self._stop.is_set():
            deadline += 0.01
            time.sleep(max(0.0, deadline - time.monotonic()))
            block = np.zeros((self._blocksize, 1), dtype=np.int16)
            self.sent += 1
            # Sequence number and capture time ride in the first samples.
            header = np.frombuffer(
                struct.pack("<qd", self.sent, time.monotonic()), dtype=np.int16
            )
            block[: len(header), 0] = header
            now = time.monotonic()
            info = types.SimpleNamespace(currentTime=now, inputBufferAdcTime=now)
            self._callback(block, self._blocksize, info, 0)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)

    def close(self) -> None:
        self._stop.set()


def _block_event_loop(seconds: float) -> None:
    """Synchronous work on the event loop thread: the condition under test."""
    time.sleep(seconds)


def _header(frame: rtc.AudioFrame) -> tuple[int, float]:
    return struct.unpack("<qd", bytes(frame.data)[:16])


@pytest.fixture
def fake_sounddevice(monkeypatch):
    module = types.ModuleType("sounddevice")
    module.InputStream = RealtimeStream
    module.OutputStream = RealtimeStream
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    RealtimeStream.instances.clear()
    yield module
    for stream in RealtimeStream.instances:
        stream.stop()


async def _latency_after_stall(read_frames, stall_seconds: float) -> float:
    latest = {"lag": 0.0}

    async def consume() -> None:
        async for frame in read_frames():
            _seq, captured = _header(frame)
            latest["lag"] = time.monotonic() - captured

    task = asyncio.create_task(consume())
    try:
        await asyncio.sleep(1.2)
        _block_event_loop(stall_seconds)
        await asyncio.sleep(1.5)  # far longer than any catch-up needs
        return latest["lag"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_livekit_loopback_keeps_a_stall_as_permanent_microphone_latency(
    fake_sounddevice,
) -> None:
    """Base behaviour, reproduced: the realtime-paced AudioSource never catches up."""

    devices = rtc.MediaDevices(
        input_sample_rate=SAMPLE_RATE,
        output_sample_rate=SAMPLE_RATE,
        num_channels=1,
        blocksize=FRAME,
    )
    capture = devices.open_input(
        queue_capacity=500,
        enable_aec=False,
        noise_suppression=False,
        high_pass_filter=False,
        auto_gain_control=False,
    )
    track = rtc.LocalAudioTrack.create_audio_track("mic", capture.source)
    stream = rtc.AudioStream.from_track(
        track=track, sample_rate=SAMPLE_RATE, num_channels=1, frame_size_ms=10
    )

    async def frames():
        async for event in stream:
            yield event.frame

    try:
        lag = await _latency_after_stall(frames, 0.6)
    finally:
        await stream.aclose()
        await capture.aclose()

    assert lag >= 0.45, f"expected the stall to persist as latency, got {lag:.3f}s"


@pytest.mark.asyncio
async def test_owned_capture_catches_up_after_a_stall_without_loss(
    fake_sounddevice,
) -> None:
    capture = MicrophoneCapture(
        loop=asyncio.get_running_loop(),
        sample_rate=SAMPLE_RATE,
        num_channels=1,
        frame_samples=FRAME,
        input_device=None,
        enable_aec=False,
        noise_suppression=False,
        high_pass_filter=False,
        auto_gain_control=False,
    )
    capture.start()
    sequences: list[int] = []

    async def frames():
        async for item in capture.frames():
            sequences.append(_header(item.frame)[0])
            yield item.frame

    try:
        lag = await _latency_after_stall(frames, 0.6)
    finally:
        await capture.aclose()

    assert lag < 0.15, f"capture did not catch up: {lag:.3f}s behind"
    assert sequences == list(range(sequences[0], sequences[0] + len(sequences)))
    assert capture.stats().dropped_frames == 0
    assert capture.stats().max_delivery_lag_ms >= 500  # the stall itself is measured


@pytest.mark.asyncio
async def test_owned_capture_overflow_drops_oldest_and_counts_without_raising(
    fake_sounddevice,
) -> None:
    capture = MicrophoneCapture(
        loop=asyncio.get_running_loop(),
        sample_rate=SAMPLE_RATE,
        num_channels=1,
        frame_samples=FRAME,
        input_device=None,
        enable_aec=False,
        noise_suppression=False,
        high_pass_filter=False,
        auto_gain_control=False,
        capacity_frames=20,
    )
    capture.start()
    received: list[int] = []

    async def consume() -> None:
        async for item in capture.frames():
            received.append(_header(item.frame)[0])

    task = asyncio.create_task(consume())
    try:
        await asyncio.sleep(0.3)
        _block_event_loop(0.6)  # ~60 frames arrive; only the newest 20 fit
        await asyncio.sleep(0.3)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await capture.aclose()

    stats = capture.stats()
    assert stats.dropped_frames >= 30
    # Ordered, and what survived the overflow is the most recent audio.
    assert received == sorted(received)
    assert received[-1] >= RealtimeStream.instances[0].sent - 5


def test_capture_registers_aec_state_where_open_output_reads_it(
    fake_sounddevice,
) -> None:
    async def scenario() -> None:
        from jarvis.voice.audio import LocalAudioRuntime

        class Detector:
            def disable(self, clear_buffer=True):
                return None

        runtime = LocalAudioRuntime(
            Detector(),  # type: ignore[arg-type]
            input_device_name=None,
            output_device_name=None,
            pre_roll_seconds=0.02,
            ring_buffer_seconds=0.05,
        )
        runtime._media_devices = rtc.MediaDevices(
            input_sample_rate=SAMPLE_RATE,
            output_sample_rate=SAMPLE_RATE,
            num_channels=1,
            blocksize=FRAME,
        )
        capture = runtime._open_input_capture(None)
        try:
            assert capture.apm is not None  # AEC + NS + HPF + AGC, as before
            player = runtime._media_devices.open_output()
            assert player._apm is capture.apm
            assert player._delay_estimator is capture.delay_estimator
            await player.aclose()
        finally:
            await capture.aclose()

    asyncio.run(scenario())
