"""Production local conversation audio using LiveKit's MediaDevices AEC loop.

This module deliberately keeps acoustic echo cancellation inside LiveKit/WebRTC.
The microphone capture and speaker render use the same ``rtc.MediaDevices``
instance so its AudioProcessingModule receives both capture and reverse-stream
PCM with the same PortAudio delay estimator.

JARVIS requires a 48 kHz physical conversation render endpoint. This is a
fail-closed constraint: LiveKit's current MediaDevices APM framing is 10 ms / 480
samples, and the validated JARVIS full-duplex path uses 48 kHz end to end.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import numpy as np
from livekit import rtc
from livekit.agents.voice import io

from jarvis.voice.audio import (
    DEVICE_CHANNELS,
    DEVICE_SAMPLE_RATE,
    FRAME_SAMPLES,
    LocalAudioRuntime,
)

LOGGER = logging.getLogger(__name__)

_PLAYBACK_SETTLE_SECONDS = 0.05
_EXCLUSIVE_WAIT_SECONDS = 10.0
# LiveKit's OutputPlayer appends mixer frames to an unbounded bytearray that the
# PortAudio callback drains in real time. On the acceptance PC it held 1.37-1.86 s
# of PCM throughout the session (it grows after event-loop stalls and with clock
# drift), so every reply started late and every interruption kept playing that
# already-rendered audio after clear_buffer. Bound it to a small cushion. The floor
# is three 100 ms callback blocks, so the callback can never observe a shorter
# buffer than the length it just read (each bytearray operation is atomic under
# the GIL and only the front is removed).
_PLAYER_BACKLOG_FLOOR_SECONDS = 0.3
_PLAYER_BYTES_PER_SECOND = 48_000 * 2
_PLAYER_BACKLOG_ENV = "JARVIS_PLAYER_BACKLOG_BOUND"


@dataclass(frozen=True, slots=True)
class PlaybackQualitySnapshot:
    """Completed playback evidence exposed to provider-resilience observers."""

    sequence: int
    duration_seconds: float
    peak_abs: int
    rms_dbfs: float
    interrupted: bool


@dataclass(slots=True)
class _PlaybackSegment:
    sequence: int
    samples: int
    started_at_wall: float
    started_at_monotonic: float
    generation: int
    peak_abs: int
    rms_dbfs: float
    player_buffer_peak_bytes: int
    player_stream_active_seen: bool
    completed: bool = False


class MediaDevicesAudioOutput(io.AudioOutput):
    """AgentSession sink backed by LiveKit's official MediaDevices OutputPlayer.

    AgentSession emits PCM into a local LiveKit audio track. MediaDevices'
    OutputPlayer consumes that track and renders it to the selected physical
    device. Because the player is opened from the same MediaDevices instance as
    the AEC-enabled microphone, LiveKit automatically feeds rendered PCM into
    the microphone APM reverse stream.
    """

    def __init__(
        self,
        media_devices: Any,
        *,
        output_device: int | None,
    ) -> None:
        super().__init__(
            label="JARVIS LiveKit MediaDevices speaker",
            capabilities=io.AudioOutputCapabilities(pause=False),
            sample_rate=DEVICE_SAMPLE_RATE,
        )
        self._media_devices = media_devices
        self._output_device = output_device
        self._source: rtc.AudioSource | None = None
        self._track: rtc.LocalAudioTrack | None = None
        self._player: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._resampler: rtc.AudioResampler | None = None
        self._resampler_input_rate: int | None = None
        self._current_samples = 0
        self._current_started_at_wall = 0.0
        self._current_started_at_monotonic = 0.0
        self._current_segment_sequence = 0
        self._next_segment_sequence = 1
        self._audible_segments = 0
        self._exclusive_task: asyncio.Task | None = None
        self._exclusive_free = asyncio.Event()
        self._exclusive_lock = asyncio.Lock()
        self._current_audible = False
        self._current_peak_abs = 0
        self._current_sum_squares = 0.0
        self._current_energy_samples = 0
        self._current_player_buffer_peak_bytes = 0
        self._current_player_stream_active_seen = False
        self._generation = 0
        self._segments: list[_PlaybackSegment] = []
        self._last_completed_quality: PlaybackQualitySnapshot | None = None
        self._closed = False
        self._capture_lock = asyncio.Lock()
        self._bound_backlog = os.environ.get(_PLAYER_BACKLOG_ENV, "1") != "0"
        # Monotonic time after which no earlier speech can still be in the player.
        self._player_tail_clear_at = 0.0

    @property
    def playback_generation(self) -> int:
        return self._generation

    @property
    def started_segment_sequence(self) -> int:
        """Sequence of the most recent playback segment that STARTED (0: none)."""
        return self._next_segment_sequence - 1

    @property
    def audible_segment_count(self) -> int:
        """Segments that carried at least a tenth of a second of sound."""
        return self._audible_segments

    @property
    def last_completed_quality(self) -> PlaybackQualitySnapshot | None:
        """Return the most recently completed output segment's energy evidence."""

        return self._last_completed_quality

    @staticmethod
    def _source_queued_duration(source: rtc.AudioSource | None) -> float:
        if source is None:
            return 0.0
        try:
            return float(source.queued_duration)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return -1.0

    @staticmethod
    def _frame_energy(frame: rtc.AudioFrame) -> tuple[int, float, int]:
        samples = np.frombuffer(frame.data, dtype=np.int16)
        if samples.size == 0:
            return 0, 0.0, 0
        peak_abs = int(np.max(np.abs(samples.astype(np.int32))))
        values = samples.astype(np.float64)
        sum_squares = float(np.dot(values, values))
        return peak_abs, sum_squares, int(samples.size)

    @staticmethod
    def _player_state(player: Any) -> tuple[int, bool | None, bool | None]:
        if player is None:
            return -1, None, None
        try:
            buffer_value = getattr(player, "_buffer", None)
            buffered_bytes = len(buffer_value) if buffer_value is not None else -1
        except (AttributeError, RuntimeError, TypeError, ValueError):
            buffered_bytes = -1

        stream = getattr(player, "_stream", None)
        if stream is None:
            return buffered_bytes, None, None
        try:
            active = bool(stream.active)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            active = None
        try:
            stopped = bool(stream.stopped)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            stopped = None
        return buffered_bytes, active, stopped

    @staticmethod
    def _rms_dbfs(sum_squares: float, sample_count: int) -> float:
        if sum_squares <= 0.0 or sample_count <= 0:
            return float("-inf")
        rms = math.sqrt(sum_squares / sample_count)
        return 20.0 * math.log10(rms / 32768.0)

    def _observe_player_state(self) -> tuple[int, bool | None, bool | None]:
        buffered_bytes, active, stopped = self._player_state(self._player)
        if buffered_bytes >= 0:
            self._current_player_buffer_peak_bytes = max(
                self._current_player_buffer_peak_bytes,
                buffered_bytes,
            )
        if active is True:
            self._current_player_stream_active_seen = True
        return buffered_bytes, active, stopped

    def _bound_player_backlog(self, *, silence: bool, reason: str) -> None:
        """Trim already-rendered PCM queued in the OutputPlayer (see constant)."""

        if not self._bound_backlog:
            return
        buffer = getattr(self._player, "_buffer", None)
        if not isinstance(buffer, bytearray):
            return
        floor = int(_PLAYER_BACKLOG_FLOOR_SECONDS * _PLAYER_BYTES_PER_SECOND) & ~1
        before = len(buffer)
        excess = (before - floor) & ~1
        if excess > 0:
            del buffer[:excess]
        silenced = 0
        if silence:
            silenced = len(buffer)
            buffer[:silenced] = bytes(silenced)
        if excess > 0 or silenced:
            LOGGER.info(
                "Playback diagnostic | event=player_backlog_bounded reason=%s "
                "before=%.3fs after=%.3fs silenced=%.3fs",
                reason,
                before / _PLAYER_BYTES_PER_SECOND,
                len(buffer) / _PLAYER_BYTES_PER_SECOND,
                silenced / _PLAYER_BYTES_PER_SECOND,
            )

    def _player_backlog_seconds(self) -> float:
        buffer = getattr(self._player, "_buffer", None)
        try:
            return len(buffer) / _PLAYER_BYTES_PER_SECOND if buffer is not None else 0.0
        except TypeError:
            return 0.0

    def _reset_current_diagnostics(self) -> None:
        self._current_peak_abs = 0
        self._current_sum_squares = 0.0
        self._current_energy_samples = 0
        self._current_player_buffer_peak_bytes = 0
        self._current_player_stream_active_seen = False

    async def start(self) -> None:
        if self._player is not None:
            raise RuntimeError("MediaDevices audio output is already started")
        self._loop = asyncio.get_running_loop()
        self._source = rtc.AudioSource(
            DEVICE_SAMPLE_RATE,
            DEVICE_CHANNELS,
            queue_size_ms=1_000,
            loop=self._loop,
        )
        self._track = rtc.LocalAudioTrack.create_audio_track(
            "jarvis-local-speaker-render",
            self._source,
        )
        self._player = self._media_devices.open_output(
            output_device=self._output_device
        )
        await self._player.add_track(self._track)
        await self._player.start()

    def _frames_at_canonical_rate(self, frame: rtc.AudioFrame) -> list[rtc.AudioFrame]:
        if frame.num_channels != DEVICE_CHANNELS:
            raise ValueError("MediaDevices output requires mono audio")
        if frame.sample_rate == DEVICE_SAMPLE_RATE:
            return [frame]
        if self._resampler_input_rate != frame.sample_rate:
            self._resampler = rtc.AudioResampler(
                input_rate=frame.sample_rate,
                output_rate=DEVICE_SAMPLE_RATE,
                num_channels=DEVICE_CHANNELS,
            )
            self._resampler_input_rate = frame.sample_rate
        assert self._resampler is not None
        return self._resampler.push(frame)

    @asynccontextmanager
    async def exclusive(self):
        """Only the calling task may play; other speech waits its turn."""

        async with self._exclusive_lock:
            deadline = time.monotonic() + _EXCLUSIVE_WAIT_SECONDS
            while self._current_segment_sequence and time.monotonic() < deadline:
                await asyncio.sleep(0.05)  # a reply is still arriving
            self._exclusive_free.clear()
            self._exclusive_task = asyncio.current_task()
            try:
                yield
            finally:
                self._exclusive_task = None
                self._exclusive_free.set()

    async def capture_frame(
        self,
        frame: rtc.AudioFrame,
        *,
        lease_current: Callable[[], bool] | None = None,
    ) -> None:
        generation = self._generation
        while self._exclusive_task not in (None, asyncio.current_task()):
            await self._exclusive_free.wait()
        async with self._capture_lock:
            if lease_current is not None and not lease_current():
                raise asyncio.CancelledError
            if generation != self._generation:
                return
            await self._capture_current_frame(frame, generation, lease_current)

    async def _capture_current_frame(
        self,
        frame: rtc.AudioFrame,
        generation: int,
        lease_current: Callable[[], bool] | None = None,
    ) -> None:
        if self._closed:
            return
        source = self._source
        if source is None:
            raise RuntimeError("MediaDevices audio output is not started")
        try:
            canonical_frames = self._frames_at_canonical_rate(frame)
        except Exception:
            # A segment already open in this generation would otherwise never
            # settle, leaving the SDK waiting for its playout indefinitely.
            if self._current_segment_sequence != 0 and generation == self._generation:
                try:
                    self.clear_buffer()
                except Exception:
                    LOGGER.exception("Failed to clear audio after resampling failure")
            raise
        for canonical in canonical_frames:
            if lease_current is not None and not lease_current():
                raise asyncio.CancelledError
            if self._closed or generation != self._generation:
                return
            await super().capture_frame(canonical)
            playback_started_at: float | None = None
            if (
                self._current_segment_sequence == 0
                and not self._segments
                and time.monotonic() >= self._player_tail_clear_at
            ):
                # Idle: everything still in the player is silence padding, so a
                # new reply need not wait behind it.
                self._bound_player_backlog(silence=False, reason="segment_start")
            if self._current_segment_sequence == 0:
                self._current_started_at_wall = time.time()
                self._current_started_at_monotonic = time.monotonic()
                self._current_segment_sequence = self._next_segment_sequence
                self._next_segment_sequence += 1
                self._reset_current_diagnostics()
                self._current_audible = False
                playback_started_at = self._current_started_at_wall

            peak_abs, sum_squares, sample_count = self._frame_energy(canonical)
            self._current_peak_abs = max(self._current_peak_abs, peak_abs)
            self._current_sum_squares += sum_squares
            self._current_energy_samples += sample_count

            try:
                if lease_current is not None and not lease_current():
                    raise asyncio.CancelledError
                await source.capture_frame(canonical)
                if lease_current is not None and not lease_current():
                    raise asyncio.CancelledError
            except (Exception, asyncio.CancelledError):
                # Native submission may have partially queued PCM. Settle the SDK
                # segment once and invalidate its tail, unless interruption already
                # settled this generation. Preserve the original failure.
                if generation == self._generation:
                    try:
                        self.clear_buffer()
                    except Exception:
                        LOGGER.exception("Failed to clear audio after capture failure")
                raise
            if generation != self._generation:
                # New captures cannot enter while this submission owns the lock.
                # Clear the stale source tail without clearing newer audio.
                if not self._closed:
                    source.clear_queue()
                return
            if self._closed:
                return
            self._current_samples += canonical.samples_per_channel
            if (
                not self._current_audible
                and self._current_samples >= DEVICE_SAMPLE_RATE // 10
            ):
                self._current_audible = True
                self._audible_segments += 1
            player_buffered, player_active, player_stopped = (
                self._observe_player_state()
            )
            if playback_started_at is not None:
                LOGGER.info(
                    "Playback diagnostic | segment=%s event=started generation=%s "
                    "queued=%.3fs pcm_peak=%s player_buffer=%sB "
                    "stream_active=%s stream_stopped=%s",
                    self._current_segment_sequence,
                    self._generation,
                    self._source_queued_duration(source),
                    self._current_peak_abs,
                    player_buffered,
                    player_active,
                    player_stopped,
                )
                self.on_playback_started(created_at=playback_started_at)

    def flush(self) -> None:
        super().flush()
        if self._current_samples <= 0:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        player_buffered, player_active, player_stopped = self._observe_player_state()
        rms_dbfs = self._rms_dbfs(
            self._current_sum_squares,
            self._current_energy_samples,
        )
        segment = _PlaybackSegment(
            sequence=self._current_segment_sequence,
            samples=self._current_samples,
            started_at_wall=self._current_started_at_wall,
            started_at_monotonic=self._current_started_at_monotonic,
            generation=self._generation,
            peak_abs=self._current_peak_abs,
            rms_dbfs=rms_dbfs,
            player_buffer_peak_bytes=self._current_player_buffer_peak_bytes,
            player_stream_active_seen=self._current_player_stream_active_seen,
        )
        self._segments.append(segment)
        self._current_samples = 0
        self._current_started_at_wall = 0.0
        self._current_started_at_monotonic = 0.0
        self._current_segment_sequence = 0
        self._reset_current_diagnostics()

        duration = segment.samples / DEVICE_SAMPLE_RATE
        elapsed = max(0.0, time.monotonic() - segment.started_at_monotonic)
        remaining = max(0.01, duration - elapsed + _PLAYBACK_SETTLE_SECONDS)
        LOGGER.info(
            "Playback diagnostic | segment=%s event=flush generation=%s "
            "duration=%.3fs elapsed=%.3fs queued=%.3fs finish_timer=%.3fs "
            "pcm_peak=%s rms_dbfs=%.1f player_buffer_now=%sB "
            "player_buffer_peak=%sB stream_active_seen=%s "
            "stream_active_now=%s stream_stopped_now=%s",
            segment.sequence,
            segment.generation,
            duration,
            elapsed,
            self._source_queued_duration(self._source),
            remaining,
            segment.peak_abs,
            segment.rms_dbfs,
            player_buffered,
            segment.player_buffer_peak_bytes,
            segment.player_stream_active_seen,
            player_active,
            player_stopped,
        )
        loop.call_later(remaining, self._finish_segment, segment)

    def _finish_segment(self, segment: _PlaybackSegment) -> None:
        if segment.completed or segment.generation != self._generation or self._closed:
            return
        if self._segments and self._segments[0] is not segment:
            # Timer scheduling may wake a newer segment first. SDK completion
            # counters carry no segment ID, so settle only the FIFO head.
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_later(
                    _PLAYBACK_SETTLE_SECONDS, self._finish_segment, segment
                )
            return
        segment.completed = True
        if segment in self._segments:
            self._segments.remove(segment)
        self._player_tail_clear_at = max(
            self._player_tail_clear_at,
            time.monotonic()
            + self._player_backlog_seconds()
            + _PLAYBACK_SETTLE_SECONDS,
        )
        playback_position = segment.samples / DEVICE_SAMPLE_RATE
        self._last_completed_quality = PlaybackQualitySnapshot(
            sequence=segment.sequence,
            duration_seconds=playback_position,
            peak_abs=segment.peak_abs,
            rms_dbfs=segment.rms_dbfs,
            interrupted=False,
        )
        player_buffered, player_active, player_stopped = self._player_state(
            self._player
        )
        LOGGER.info(
            "Playback diagnostic | segment=%s event=finished generation=%s "
            "position=%.3fs interrupted=False queued=%.3fs "
            "pcm_peak=%s rms_dbfs=%.1f player_buffer_now=%sB "
            "player_buffer_peak=%sB stream_active_seen=%s "
            "stream_active_now=%s stream_stopped_now=%s",
            segment.sequence,
            segment.generation,
            playback_position,
            self._source_queued_duration(self._source),
            segment.peak_abs,
            segment.rms_dbfs,
            player_buffered,
            segment.player_buffer_peak_bytes,
            segment.player_stream_active_seen,
            player_active,
            player_stopped,
        )
        self.on_playback_finished(
            playback_position=playback_position,
            interrupted=False,
        )

    def clear_buffer(self) -> None:
        source = self._source
        queued_before_clear = self._source_queued_duration(source)
        pending = [segment for segment in self._segments if not segment.completed]
        player_buffered, player_active, player_stopped = self._player_state(
            self._player
        )
        LOGGER.info(
            "Playback diagnostic | event=clear_buffer generation=%s current_segment=%s "
            "current_samples=%s pending_segments=%s queued_before=%.3fs "
            "player_buffer=%sB stream_active=%s stream_stopped=%s",
            self._generation,
            self._current_segment_sequence or "none",
            self._current_samples,
            len(pending),
            queued_before_clear,
            player_buffered,
            player_active,
            player_stopped,
        )
        # A first source submission can be in flight with zero accepted samples.
        had_current = self._current_segment_sequence != 0
        current_sequence = self._current_segment_sequence
        current_samples = self._current_samples
        current_peak_abs = self._current_peak_abs
        current_rms_dbfs = self._rms_dbfs(
            self._current_sum_squares,
            self._current_energy_samples,
        )
        current_position = 0.0
        if had_current:
            duration = current_samples / DEVICE_SAMPLE_RATE
            elapsed = max(0.0, time.monotonic() - self._current_started_at_monotonic)
            current_position = min(duration, elapsed)

        self._generation += 1
        self._resampler = None
        self._resampler_input_rate = None
        self._segments.clear()
        self._current_samples = 0
        self._current_started_at_wall = 0.0
        self._current_started_at_monotonic = 0.0
        self._current_segment_sequence = 0
        self._reset_current_diagnostics()

        for segment in pending:
            segment.completed = True
            duration = segment.samples / DEVICE_SAMPLE_RATE
            elapsed = max(0.0, time.monotonic() - segment.started_at_monotonic)
            playback_position = min(duration, elapsed)
            self._last_completed_quality = PlaybackQualitySnapshot(
                sequence=segment.sequence,
                duration_seconds=playback_position,
                peak_abs=segment.peak_abs,
                rms_dbfs=segment.rms_dbfs,
                interrupted=True,
            )
            LOGGER.info(
                "Playback diagnostic | segment=%s event=finished position=%.3fs "
                "interrupted=True reason=clear_buffer queued_after=%.3fs",
                segment.sequence,
                playback_position,
                self._source_queued_duration(source),
            )
            self.on_playback_finished(
                playback_position=playback_position,
                interrupted=True,
            )
        if had_current:
            super().flush()
            self._last_completed_quality = PlaybackQualitySnapshot(
                sequence=current_sequence,
                duration_seconds=current_position,
                peak_abs=current_peak_abs,
                rms_dbfs=current_rms_dbfs,
                interrupted=True,
            )
            LOGGER.info(
                "Playback diagnostic | segment=%s event=finished position=%.3fs "
                "interrupted=True reason=clear_buffer queued_after=%.3fs",
                current_sequence,
                current_position,
                self._source_queued_duration(source),
            )
            self.on_playback_finished(
                playback_position=current_position,
                interrupted=True,
            )
        if source is not None:
            source.clear_queue()
        # Already-rendered speech in the OutputPlayer would otherwise keep playing
        # for the whole backlog after an interruption.
        self._bound_player_backlog(silence=True, reason="clear_buffer")
        self._player_tail_clear_at = time.monotonic()

    async def aclose(self) -> None:
        if self._closed:
            return
        self.clear_buffer()
        self._closed = True
        player = self._player
        self._player = None
        if player is not None:
            await player.aclose()
        source = self._source
        self._source = None
        if source is not None:
            await source.aclose()
        self._track = None
        self._loop = None


class MediaDevicesConversationRuntime(LocalAudioRuntime):
    """Local wake/conversation runtime using LiveKit MediaDevices end to end."""

    def __init__(self, *args, direct_output_comparison=False, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._direct_output_comparison = direct_output_comparison

    @staticmethod
    def _require_48k_output(output_device: int | None) -> None:
        import sounddevice as sd

        try:
            sd.check_output_settings(
                device=output_device,
                channels=DEVICE_CHANNELS,
                dtype="int16",
                samplerate=DEVICE_SAMPLE_RATE,
            )
        except (sd.PortAudioError, TypeError, ValueError) as exc:
            raise RuntimeError(
                "JARVIS conversation output must accept 48000 Hz for the validated "
                "LiveKit/WebRTC AEC path. Select a native/shared 48 kHz endpoint "
                "instead of a 44.1 kHz Bluetooth A2DP endpoint."
            ) from exc

    async def start(self) -> None:
        if self._router_task is not None:
            raise RuntimeError("local audio runtime is already started")

        self._media_devices = rtc.MediaDevices(
            input_sample_rate=DEVICE_SAMPLE_RATE,
            output_sample_rate=DEVICE_SAMPLE_RATE,
            num_channels=DEVICE_CHANNELS,
            blocksize=FRAME_SAMPLES,
        )
        input_devices = self._attach_host_api_names(
            self._media_devices.list_input_devices()
        )
        output_devices = self._attach_host_api_names(
            self._media_devices.list_output_devices()
        )
        input_device = self._resolve_device(
            input_devices,
            self._input_device_name,
            kind="input",
        )
        output_device = self._resolve_device(
            output_devices,
            self._output_device_name,
            kind="output",
        )
        self._log_resolved_device(input_devices, input_device, kind="input")
        self._log_resolved_device(output_devices, output_device, kind="output")
        self._require_48k_output(output_device)

        # The capture creates the APM and registers it (with its render-delay
        # estimator) on this MediaDevices instance, exactly where open_input()
        # would, so open_output() below wires the reverse render stream into it.
        self._input_capture = self._open_input_capture(input_device)
        if self._direct_output_comparison:
            from jarvis.voice.daily_driver_direct_audio import DailyDriverDirectOutput

            apm = getattr(self._media_devices, "_apm", None)
            delay = getattr(self._media_devices, "_delay_estimator", None)
            if apm is None or delay is None:
                raise RuntimeError(
                    "Direct audio comparison requires shared AEC and delay state"
                )
            direct = DailyDriverDirectOutput(
                output_device=output_device, apm=apm, delay_estimator=delay
            )
            direct.start()
            self.output = direct
            LOGGER.warning("Opt-in daily-driver direct audio comparison active")
        else:
            output = MediaDevicesAudioOutput(
                self._media_devices,
                output_device=output_device,
            )
            await output.start()
            self.output = output  # type: ignore[assignment]

        self.detector.enable()
        self._router_task = asyncio.create_task(
            self._route_input(),
            name="jarvis-livekit-media-devices-router",
        )
        LOGGER.info(
            "LiveKit MediaDevices full-duplex audio is active at 48000 Hz: "
            "WebRTC AEC + NS + HPF + AGC share the physical speaker render reference"
        )
