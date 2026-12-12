"""Opt-in comparison using the existing single-queue Release 5 audio design.

Native Gemini PCM, existing physical 48 kHz device and shared AEC remain in
use. This is a local renderer comparison, not a new speech model or default.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass

from livekit import rtc

from jarvis.voice.audio import LocalAudioOutput
from jarvis.voice.media_devices_audio import (
    MediaDevicesAudioOutput,
    PlaybackQualitySnapshot,
)


@dataclass(slots=True)
class _Quality:
    sequence: int
    peak: int = 0
    squares: float = 0.0
    samples: int = 0


class DailyDriverDirectOutput(LocalAudioOutput):
    def __init__(self, *, max_buffer_seconds=30.0, **kwargs):
        if not 0.01 <= max_buffer_seconds <= 30:
            raise ValueError("direct output buffer must be between .01 and 30 seconds")
        super().__init__(**kwargs)
        self._limit = round(max_buffer_seconds * self.physical_sample_rate) * 2
        self._drained = asyncio.Event()
        self._generation = 0
        self._capture_lock = asyncio.Lock()
        self.started_segment_sequence = 0
        self.last_completed_quality: PlaybackQualitySnapshot | None = None
        self._quality: deque[_Quality] = deque()

    @property
    def playback_generation(self) -> int:
        return self._generation

    async def capture_frame(self, frame, *, lease_current=None):
        if frame.num_channels != 1:
            raise ValueError("direct output requires mono audio")
        generation = self._generation
        async with self._capture_lock:
            if lease_current is not None and not lease_current():
                raise asyncio.CancelledError
            if self._closed or generation != self._generation:
                return
            await self._capture_current(frame, generation, lease_current)

    async def _capture_current(self, frame, generation, lease_current=None):
        # Based on the Release 5 LabVoiceOutput bounded writer. Native model
        # audio is chunked to 10 ms before the existing forward resampler.
        size = max(1, round(frame.sample_rate * 0.01))
        payload = bytes(frame.data)
        for start in range(0, frame.samples_per_channel, size):
            count = min(size, frame.samples_per_channel - start)
            while True:
                if lease_current is not None and not lease_current():
                    raise asyncio.CancelledError
                if self._closed or generation != self._generation:
                    return
                self._drained.clear()
                with self._lock:
                    room = (
                        len(self._buffer) + self._physical_frame_samples * 2
                        <= self._limit
                    )
                if room:
                    break
                await self._drained.wait()
            chunk = rtc.AudioFrame(
                payload[start * 2 : (start + count) * 2],
                frame.sample_rate,
                1,
                count,
            )
            if self._current_start is None:
                self.started_segment_sequence += 1
                self._quality.append(_Quality(self.started_segment_sequence))
            quality = self._quality[-1]
            peak, squares, samples = MediaDevicesAudioOutput._frame_energy(chunk)
            quality.peak = max(quality.peak, peak)
            quality.squares += squares
            quality.samples += samples
            if lease_current is not None and not lease_current():
                raise asyncio.CancelledError
            await super().capture_frame(chunk)

    def _playback_callback(self, outdata, frame_count, time_info, status):
        super()._playback_callback(outdata, frame_count, time_info, status)
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._drained.set)
        else:
            self._drained.set()
            self._finish_played_segments()

    def on_playback_finished(
        self, *, playback_position, interrupted, synchronized_transcript=None
    ):
        if self._quality:
            quality = self._quality.popleft()
            self.last_completed_quality = PlaybackQualitySnapshot(
                sequence=quality.sequence,
                duration_seconds=playback_position,
                peak_abs=quality.peak,
                rms_dbfs=MediaDevicesAudioOutput._rms_dbfs(
                    quality.squares, quality.samples
                ),
                interrupted=interrupted,
            )
        super().on_playback_finished(
            playback_position=playback_position,
            interrupted=interrupted,
            synchronized_transcript=synchronized_transcript,
        )

    def clear_buffer(self):
        self._generation += 1
        self._resampler = None
        self._resampler_input_rate = None
        super().clear_buffer()
        self._drained.set()

    def pause(self):
        with self._lock:
            self._paused = True

    def resume(self):
        with self._lock:
            self._paused = False
