"""Pluggable local ASR engines behind one small streaming interface.

Spec strings (all models are local files the owner downloads; nothing is fetched):

* ``vosk:<model_dir>`` - Kaldi streaming recogniser (e.g. ``vosk-model-small-hi-0.22``,
  ``vosk-model-small-en-in-0.4``); very low CPU, native endpointing.
* ``sherpa:<model_dir>`` - sherpa-onnx streaming transducer (``tokens.txt``,
  ``encoder*.onnx``, ``decoder*.onnx``, ``joiner*.onnx``); native endpointing.
* ``whisper:<size_or_dir>[:<device>[:<compute_type>]]`` - faster-whisper
  (CTranslate2), utterance-level decoding on energy-segmented audio; supports
  ``cpu``/``cuda``. Multilingual including Hindi; Hinglish is usually written in
  Devanagari or Latin depending on the utterance.
* ``fake:<text>`` - deterministic engine for tests.

All engines consume 16 kHz mono int16 PCM.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

SAMPLE_RATE = 16_000


@dataclass(frozen=True, slots=True)
class Hypothesis:
    text: str
    final: bool
    audio_end_s: float  # stream time (seconds of audio consumed) at emission
    decode_ms: float  # wall time spent producing this hypothesis


class StreamingEngine(Protocol):
    name: str

    def accept(self, pcm: np.ndarray) -> list[Hypothesis]: ...

    def flush(self) -> list[Hypothesis]: ...


class _Clock:
    def __init__(self) -> None:
        self.samples = 0

    @property
    def seconds(self) -> float:
        return self.samples / SAMPLE_RATE


class FakeEngine:
    """Emits ``text`` as a final hypothesis at each flush (tests only)."""

    def __init__(self, text: str) -> None:
        self.name = "fake"
        self._text = text
        self._clock = _Clock()
        self._pending = False

    def accept(self, pcm: np.ndarray) -> list[Hypothesis]:
        self._clock.samples += len(pcm)
        self._pending = True
        return []

    def flush(self) -> list[Hypothesis]:
        if not self._pending:
            return []
        self._pending = False
        return [Hypothesis(self._text, True, self._clock.seconds, 0.0)]


class VoskEngine:
    def __init__(self, model_dir: str) -> None:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        self.name = f"vosk:{Path(model_dir).name}"
        self._recognizer = KaldiRecognizer(Model(model_dir), SAMPLE_RATE)
        self._clock = _Clock()

    def accept(self, pcm: np.ndarray) -> list[Hypothesis]:
        self._clock.samples += len(pcm)
        started = time.perf_counter()
        final = self._recognizer.AcceptWaveform(pcm.astype(np.int16).tobytes())
        if not final:
            return []
        text = json.loads(self._recognizer.Result()).get("text", "")
        elapsed = (time.perf_counter() - started) * 1000
        return [Hypothesis(text, True, self._clock.seconds, elapsed)] if text else []

    def flush(self) -> list[Hypothesis]:
        started = time.perf_counter()
        text = json.loads(self._recognizer.FinalResult()).get("text", "")
        elapsed = (time.perf_counter() - started) * 1000
        return [Hypothesis(text, True, self._clock.seconds, elapsed)] if text else []


class SherpaEngine:
    def __init__(self, model_dir: str) -> None:
        import sherpa_onnx

        root = Path(model_dir)

        def pick(prefix: str) -> str:
            matches = sorted(root.glob(f"{prefix}*.onnx"))
            int8 = [path for path in matches if "int8" in path.name]
            return str((int8 or matches)[0])

        self.name = f"sherpa:{root.name}"
        self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=str(root / "tokens.txt"),
            encoder=pick("encoder"),
            decoder=pick("decoder"),
            joiner=pick("joiner"),
            num_threads=2,
            sample_rate=SAMPLE_RATE,
            enable_endpoint_detection=True,
            rule1_min_trailing_silence=1.2,
            rule2_min_trailing_silence=0.5,
        )
        self._stream = self._recognizer.create_stream()
        self._clock = _Clock()

    def accept(self, pcm: np.ndarray) -> list[Hypothesis]:
        self._clock.samples += len(pcm)
        started = time.perf_counter()
        self._stream.accept_waveform(SAMPLE_RATE, pcm.astype(np.float32) / 32768.0)
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)
        if not self._recognizer.is_endpoint(self._stream):
            return []
        text = str(self._recognizer.get_result(self._stream)).strip()
        self._recognizer.reset(self._stream)
        elapsed = (time.perf_counter() - started) * 1000
        return [Hypothesis(text, True, self._clock.seconds, elapsed)] if text else []

    def flush(self) -> list[Hypothesis]:
        started = time.perf_counter()
        self._stream.input_finished()
        while self._recognizer.is_ready(self._stream):
            self._recognizer.decode_stream(self._stream)
        text = str(self._recognizer.get_result(self._stream)).strip()
        self._stream = self._recognizer.create_stream()
        elapsed = (time.perf_counter() - started) * 1000
        return [Hypothesis(text, True, self._clock.seconds, elapsed)] if text else []


class WhisperEngine:
    """faster-whisper on energy-segmented utterances (not token streaming)."""

    def __init__(self, model: str, device: str = "cpu", compute_type: str = "") -> None:
        from faster_whisper import WhisperModel

        from jarvis.asr.segmenter import EnergySegmenter

        self.name = f"whisper:{Path(model).name}:{device}"
        self._model = WhisperModel(
            model,
            device=device,
            compute_type=compute_type or ("int8" if device == "cpu" else "float16"),
        )
        self._segmenter = EnergySegmenter()
        self._clock = _Clock()

    def _decode(self, audio: np.ndarray) -> list[Hypothesis]:
        started = time.perf_counter()
        segments, _info = self._model.transcribe(
            audio.astype(np.float32) / 32768.0,
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        elapsed = (time.perf_counter() - started) * 1000
        return [Hypothesis(text, True, self._clock.seconds, elapsed)] if text else []

    def accept(self, pcm: np.ndarray) -> list[Hypothesis]:
        self._clock.samples += len(pcm)
        out: list[Hypothesis] = []
        for utterance in self._segmenter.push(pcm):
            out += self._decode(utterance)
        return out

    def flush(self) -> list[Hypothesis]:
        utterance = self._segmenter.flush()
        return self._decode(utterance) if utterance is not None else []


def build_engine(spec: str) -> StreamingEngine:
    kind, _, rest = str(spec).partition(":")
    if kind == "fake":
        return FakeEngine(rest)
    if kind == "vosk":
        return VoskEngine(rest)
    if kind == "sherpa":
        return SherpaEngine(rest)
    if kind == "whisper":
        model, _, tail = rest.partition(":")
        device, _, compute = tail.partition(":")
        return WhisperEngine(model or "small", device or "cpu", compute)
    raise ValueError(f"unknown ASR engine spec: {spec}")
