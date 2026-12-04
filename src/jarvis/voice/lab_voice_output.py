"""Opt-in lab sink with one callback-owned queue and continuous AEC reference.

Reuses JARVIS's existing LocalAudioOutput. No stock AudioSource, track, mixer
or OutputPlayer queues sit downstream of cancellation in this path. Samples
already submitted to the hardware are not recallable; physical acceptance
must measure that boundary. No acoustic delay compensation is introduced.
"""

import asyncio

from livekit import rtc

from jarvis.voice.audio import LocalAudioOutput


def lab_cancellation_token(output):
    """Observe the same physical cancellation boundary through SDK wrappers.

    Return None for existing non-lab output paths. No new queue or authority.
    """
    for _ in range(8):
        if isinstance(output, LabVoiceOutput):
            return (output, output._generation)
        output = getattr(output, "next_in_chain", None)
        if output is None:
            break
    return None


class LabVoiceOutput(LocalAudioOutput):
    def __init__(self, *, max_buffer_seconds=30.0, **kwargs):
        if not .01 <= max_buffer_seconds <= 30:
            raise ValueError("lab output buffer must be between .01 and 30 seconds")
        super().__init__(**kwargs)
        self._limit = round(max_buffer_seconds * self.physical_sample_rate) * 2
        self._drained = asyncio.Event()
        self._generation = 0
        self.started_segment_sequence = 0

    async def capture_frame(self, frame):
        if frame.num_channels != 1:
            raise ValueError("lab output requires mono audio")
        generation = self._generation
        # Chunk before resampling so an unusually large provider frame cannot
        # exceed the bound. LocalAudioOutput retains its canonical resampler.
        size = max(1, round(frame.sample_rate * .01))
        payload = bytes(frame.data)
        for start in range(0, frame.samples_per_channel, size):
            count = min(size, frame.samples_per_channel - start)
            while True:
                if self._closed or generation != self._generation:
                    return
                self._drained.clear()
                with self._lock:
                    room = len(self._buffer) + self._physical_frame_samples * 2 <= self._limit
                if room:
                    break
                await self._drained.wait()  # callback progress, never a guessed sleep
            fresh_segment = self._current_start is None
            await super().capture_frame(rtc.AudioFrame(
                payload[start*2:(start+count)*2], frame.sample_rate, 1, count,
            ))
            if fresh_segment:
                self.started_segment_sequence += 1

    def _playback_callback(self, outdata, frame_count, time_info, status):
        super()._playback_callback(outdata, frame_count, time_info, status)
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._drained.set)
        else:
            self._drained.set()
            self._finish_played_segments()

    def clear_buffer(self):
        self._generation += 1
        # Discard forward resampler history as well as queued PCM. Keep the
        # reverse/render reference continuous across the cancellation.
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
