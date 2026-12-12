"""Bounded energy segmenter and 48 kHz -> 16 kHz conversion for local ASR."""

from __future__ import annotations

import numpy as np

SAMPLE_RATE = 16_000
_FRAME = 320  # 20 ms


def to_16k_mono(
    data: bytes | memoryview | np.ndarray, sample_rate: int, num_channels: int
) -> np.ndarray:
    """int16 PCM -> 16 kHz mono int16 (box-filter decimation for 48 kHz)."""

    pcm = (
        np.frombuffer(data, dtype=np.int16)
        if not isinstance(data, np.ndarray)
        else data
    )
    if num_channels > 1:
        pcm = pcm.reshape(-1, num_channels).mean(axis=1)
    if sample_rate == SAMPLE_RATE:
        return pcm.astype(np.int16, copy=False)
    if sample_rate % SAMPLE_RATE == 0:
        factor = sample_rate // SAMPLE_RATE
        usable = len(pcm) - len(pcm) % factor
        return pcm[:usable].reshape(-1, factor).mean(axis=1).astype(np.int16)
    positions = np.linspace(0, len(pcm) - 1, int(len(pcm) * SAMPLE_RATE / sample_rate))
    return np.interp(positions, np.arange(len(pcm)), pcm).astype(np.int16)


class EnergySegmenter:
    """Cuts utterances at ``silence_ms`` of low energy; bounded length."""

    def __init__(
        self,
        *,
        threshold_dbfs: float = -45.0,
        silence_ms: int = 400,
        min_speech_ms: int = 200,
        max_utterance_s: float = 20.0,
    ) -> None:
        self._threshold = 32768.0 * 10 ** (threshold_dbfs / 20.0)
        self._silence_frames = max(1, silence_ms // 20)
        self._min_frames = max(1, min_speech_ms // 20)
        self._max_samples = int(max_utterance_s * SAMPLE_RATE)
        self._buffer = np.zeros(0, dtype=np.int16)
        self._speech: list[np.ndarray] = []
        self._speech_frames = 0
        self._silent_run = 0

    def push(self, pcm: np.ndarray) -> list[np.ndarray]:
        done: list[np.ndarray] = []
        self._buffer = np.concatenate([self._buffer, pcm.astype(np.int16)])
        while len(self._buffer) >= _FRAME:
            frame, self._buffer = self._buffer[:_FRAME], self._buffer[_FRAME:]
            loud = (
                float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
                >= self._threshold
            )
            if loud:
                self._speech.append(frame)
                self._speech_frames += 1
                self._silent_run = 0
            elif self._speech:
                self._speech.append(frame)
                self._silent_run += 1
            total = sum(len(item) for item in self._speech)
            if self._speech and (
                self._silent_run >= self._silence_frames or total >= self._max_samples
            ):
                utterance = self._take()
                if utterance is not None:
                    done.append(utterance)
        return done

    def _take(self) -> np.ndarray | None:
        speech, frames = self._speech, self._speech_frames
        self._speech, self._speech_frames, self._silent_run = [], 0, 0
        if frames < self._min_frames:
            return None
        return np.concatenate(speech)

    def flush(self) -> np.ndarray | None:
        return self._take() if self._speech else None
