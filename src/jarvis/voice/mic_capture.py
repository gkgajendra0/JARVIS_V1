"""Microphone capture that cannot accumulate latency behind event-loop stalls.

JARVIS used to read its own microphone back through LiveKit's publishing path:
``MediaDevices.open_input`` (PortAudio callback -> bounded asyncio queue ->
``AudioSource.capture_frame``) -> ``LocalAudioTrack`` -> ``AudioStream``.
``AudioSource`` (queue_size_ms=1000) releases audio to WebRTC in real time: after
its one-second buffer is full, ``capture_frame`` returns exactly every 10 ms
(measured with the installed livekit 1.1.18 FFI; see
docs/REALTIME_STABILITY_2026-12-15.md). The pump that drains the queue can
therefore never run faster than real time. Every event-loop stall became
*permanent* microphone latency (up to the 1 s native buffer, then queue backlog),
and once the backlog reached the queue's capacity every further frame was
dropped: the physical ``asyncio.QueueFull`` storm at 7bcfc770.

Here the PortAudio callback runs the same WebRTC APM processing LiveKit's
``open_input`` does (AEC + NS + HPF + AGC with the shared render delay), then
stores each 10 ms frame with its capture time in a bounded buffer. The asyncio
consumer drains *everything* pending each time it runs, so after a stall it
catches up instead of falling permanently behind. On overflow the oldest audio
is dropped (bounded latency) and counted; nothing raises in the audio thread.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from livekit import rtc

LOGGER = logging.getLogger(__name__)

DEFAULT_CAPACITY_FRAMES = 1_000  # 10 s of 10 ms frames
_LAG_REPORT_SECONDS = 0.25
_REPORT_INTERVAL_SECONDS = 5.0


class OutputDelayEstimator:
    """Thread-safe last render (speaker) delay, shared with the input APM.

    Same contract as LiveKit's private ``_APMDelayEstimator`` used by
    ``MediaDevices.open_output``'s ``OutputPlayer``.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._output_delay_sec = 0.0

    def set_output_delay(self, delay_sec: float) -> None:
        with self._lock:
            self._output_delay_sec = float(delay_sec)

    def get_output_delay(self) -> float:
        with self._lock:
            return self._output_delay_sec


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    frame: rtc.AudioFrame
    captured_at_monotonic: float


@dataclass(frozen=True, slots=True)
class CaptureStats:
    delivered_frames: int
    dropped_frames: int
    portaudio_overflows: int
    max_delivery_lag_ms: float
    pending_frames: int


class MicrophoneCapture:
    """PortAudio -> APM -> bounded, timestamped, catch-up frame buffer."""

    def __init__(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        sample_rate: int,
        num_channels: int,
        frame_samples: int,
        input_device: int | None,
        enable_aec: bool = True,
        noise_suppression: bool = True,
        high_pass_filter: bool = True,
        auto_gain_control: bool = True,
        capacity_frames: int = DEFAULT_CAPACITY_FRAMES,
        stream_factory: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if capacity_frames <= 0:
            raise ValueError("capture capacity must be positive")
        self._loop = loop
        self._sample_rate = int(sample_rate)
        self._num_channels = int(num_channels)
        self._frame_samples = int(frame_samples)
        self._frame_seconds = self._frame_samples / self._sample_rate
        self._input_device = input_device
        self._capacity = int(capacity_frames)
        self._clock = clock
        self.apm: rtc.AudioProcessingModule | None = None
        if enable_aec or noise_suppression or high_pass_filter or auto_gain_control:
            self.apm = rtc.AudioProcessingModule(
                echo_cancellation=enable_aec,
                noise_suppression=noise_suppression,
                high_pass_filter=high_pass_filter,
                auto_gain_control=auto_gain_control,
            )
        self.delay_estimator = OutputDelayEstimator()
        self._lock = threading.Lock()
        self._pending: deque[CapturedFrame] = deque()
        self._wake_scheduled = False
        self._ready = asyncio.Event()
        self._closed = False
        self._stream: Any = None
        self._stream_factory = stream_factory
        self._delivered = 0
        self._dropped = 0
        self._portaudio_overflows = 0
        self._timing_errors = 0
        self._apm_errors = 0
        self._max_lag = 0.0
        self._last_report = 0.0
        self._reported_dropped = 0

    # -- lifecycle -------------------------------------------------------------

    def start(self) -> None:
        if self._stream is not None:
            raise RuntimeError("microphone capture is already started")
        factory = self._stream_factory
        if factory is None:
            import sounddevice as sd

            factory = sd.InputStream
        self._stream = factory(
            callback=self._callback,
            dtype="int16",
            channels=self._num_channels,
            device=self._input_device,
            samplerate=self._sample_rate,
            blocksize=self._frame_samples,
        )
        self._stream.start()

    async def aclose(self) -> None:
        with self._lock:
            self._closed = True
            self._pending.clear()
        self._ready.set()
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        stats = self.stats()
        LOGGER.info(
            "Microphone capture closed | delivered=%s | dropped=%s | "
            "portaudio_overflows=%s | max_delivery_lag_ms=%.0f",
            stats.delivered_frames,
            stats.dropped_frames,
            stats.portaudio_overflows,
            stats.max_delivery_lag_ms,
        )

    # -- PortAudio thread ------------------------------------------------------

    def _callback(
        self, indata: Any, frame_count: int, time_info: Any, status: Any
    ) -> None:
        now = self._clock()
        if status and getattr(status, "input_overflow", False):
            self._portaudio_overflows += 1
        apm = self.apm
        if apm is not None:
            # Same stream-delay computation as livekit.rtc.MediaDevices.open_input.
            try:
                input_delay = float(
                    time_info.currentTime - time_info.inputBufferAdcTime
                )
                total_ms = int(
                    max(
                        (input_delay + self.delay_estimator.get_output_delay())
                        * 1000.0,
                        0.0,
                    )
                )
                apm.set_stream_delay_ms(total_ms)
            except Exception:  # noqa: BLE001 - timing info is optional per host API
                self._timing_errors += 1
        frames = frame_count // self._frame_samples
        captured: list[CapturedFrame] = []
        for index in range(frames):
            start = index * self._frame_samples
            chunk = indata[start : start + self._frame_samples, 0]
            frame = rtc.AudioFrame(
                data=chunk.tobytes(),
                samples_per_channel=self._frame_samples,
                sample_rate=self._sample_rate,
                num_channels=self._num_channels,
            )
            if apm is not None:
                try:
                    apm.process_stream(frame)
                except Exception:  # noqa: BLE001 - keep capturing, as LiveKit does
                    self._apm_errors += 1
            # The last frame of the block ends now; earlier ones end before it.
            ended_at = now - (frames - 1 - index) * self._frame_seconds
            captured.append(CapturedFrame(frame, ended_at))
        self._enqueue(captured)

    def _enqueue(self, captured: list[CapturedFrame]) -> None:
        schedule = False
        with self._lock:
            if self._closed:
                return
            for item in captured:
                if len(self._pending) >= self._capacity:
                    self._pending.popleft()
                    self._dropped += 1
                self._pending.append(item)
            if not self._wake_scheduled:
                self._wake_scheduled = True
                schedule = True
        if schedule:
            try:
                self._loop.call_soon_threadsafe(self._wake)
            except RuntimeError:  # loop closed during shutdown
                pass

    # -- event loop ------------------------------------------------------------

    def _wake(self) -> None:
        with self._lock:
            self._wake_scheduled = False
        self._ready.set()

    def _take_all(self) -> list[CapturedFrame]:
        with self._lock:
            batch = list(self._pending)
            self._pending.clear()
            self._ready.clear()
            return batch

    async def frames(self) -> AsyncIterator[CapturedFrame]:
        """Yield every captured frame in order; drains all pending frames per wake."""

        while True:
            await self._ready.wait()
            if self._closed:
                return
            batch = self._take_all()
            if not batch:
                continue
            now = self._clock()
            lag = now - batch[0].captured_at_monotonic
            self._max_lag = max(self._max_lag, lag)
            self._delivered += len(batch)
            self._report(lag, now)
            for item in batch:
                yield item

    def _report(self, lag: float, now: float) -> None:
        dropped = self._dropped
        if lag < _LAG_REPORT_SECONDS and dropped == self._reported_dropped:
            return
        if now - self._last_report < _REPORT_INTERVAL_SECONDS:
            return
        self._last_report = now
        newly_dropped = dropped - self._reported_dropped
        self._reported_dropped = dropped
        LOGGER.warning(
            "Microphone delivery delayed; caught up | lag_ms=%.0f | dropped_since_last=%s "
            "| dropped_total=%s",
            lag * 1000,
            newly_dropped,
            dropped,
        )

    def stats(self) -> CaptureStats:
        with self._lock:
            pending = len(self._pending)
        return CaptureStats(
            delivered_frames=self._delivered,
            dropped_frames=self._dropped,
            portaudio_overflows=self._portaudio_overflows,
            max_delivery_lag_ms=self._max_lag * 1000,
            pending_frames=pending,
        )
