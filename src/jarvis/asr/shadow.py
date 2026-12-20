"""Observation-only local ASR alongside Gemini Live (lab qualification).

Architecture:

* The realtime session's existing audio tap (``session_audio_tap``) hands every
  captured microphone frame to :meth:`AsrShadowObserver.tap`. The tap converts to
  16 kHz mono and ``put_nowait``s into a bounded multiprocessing queue; when full,
  frames are dropped and counted. It never blocks the audio path.
* A separate **process** runs the engine, so model inference never holds the voice
  process' GIL (the uroman stall showed what GIL-heavy work does to audio).
* Results come back with their stream time; the observer matches them to the
  canonical USER turn Gemini produced for the same speech and logs the comparison:
  CER, intent agreement, and how much earlier (or later) the local hypothesis was
  available than Gemini's canonical transcript.

Nothing here can call a tool, grant authority or alter the conversation. Enabling
command execution from local recognition is explicitly out of scope until it is
qualified together with shared request ownership.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from jarvis.asr.segmenter import to_16k_mono

LOGGER = logging.getLogger(__name__)
ENV_FLAG = "JARVIS_ASR_SHADOW_ENGINE"
_QUEUE_FRAMES = 1_500  # ~15 s of 10 ms frames
_MATCH_WINDOW_S = 4.0


def _worker(spec: str, frames: Any, results: Any) -> None:  # pragma: no cover - child
    from jarvis.asr.engines import build_engine

    started = time.perf_counter()
    try:
        engine = build_engine(spec)
    except Exception as exc:  # noqa: BLE001 - reported to the parent
        results.put(("error", f"engine_load:{type(exc).__name__}", 0.0, 0.0, 0.0))
        return
    results.put(
        ("ready", engine.name, (time.perf_counter() - started) * 1000, 0.0, 0.0)
    )
    while True:
        item = frames.get()
        if item is None:
            for hyp in engine.flush():
                results.put(("final", hyp.text, time.monotonic(), hyp.decode_ms, 0.0))
            results.put(("closed", "", 0.0, 0.0, 0.0))
            return
        pcm_bytes, observed_at = item
        import numpy as np

        for hyp in engine.accept(np.frombuffer(pcm_bytes, dtype=np.int16)):
            # observed_at: monotonic capture time of the frame that completed the
            # utterance; latency is measured from there to availability here.
            results.put(
                ("final", hyp.text, time.monotonic(), hyp.decode_ms, observed_at)
            )


@dataclass(slots=True)
class _Local:
    text: str
    available_at: float
    decode_ms: float
    audio_at: float


class AsrShadowObserver:
    def __init__(self, spec: str) -> None:
        context = mp.get_context("spawn")
        self._frames = context.Queue(maxsize=_QUEUE_FRAMES)
        self._results = context.Queue()
        self._process = context.Process(
            target=_worker,
            args=(spec, self._frames, self._results),
            name="jarvis-asr-shadow",
            daemon=True,
        )
        self.spec = spec
        self.dropped = 0
        self.compared = 0
        self._locals: deque[_Local] = deque(maxlen=32)
        self._canonical: deque[tuple[str, float]] = deque(maxlen=32)
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._conversation: Any = None
        self._seen_turns: set[object] = set()
        self._process.start()
        self._reader = threading.Thread(
            target=self._read_results, name="jarvis-asr-shadow-results", daemon=True
        )
        self._reader.start()

    # -- audio path (must never block) -------------------------------------------------
    def tap_factory(self, bridge: Any):
        # Canonical USER turns are read (never written) from this session's
        # conversation by the results thread.
        self._conversation = getattr(bridge, "conversation", None)

        def tap(frame: Any, observed_at_monotonic: float) -> None:
            self.tap(frame, observed_at_monotonic)

        return tap

    def tap(self, frame: Any, observed_at_monotonic: float) -> None:
        if self._closed.is_set():
            return
        try:
            pcm = to_16k_mono(
                frame.data, int(frame.sample_rate), int(frame.num_channels)
            )
            self._frames.put_nowait((pcm.tobytes(), observed_at_monotonic))
        except queue.Full:
            self.dropped += 1
        except Exception:  # noqa: BLE001 - observation must never affect audio
            self.dropped += 1

    # -- canonical side ----------------------------------------------------------------
    def observe_canonical_user_turn(self, text: str, at: float | None = None) -> None:
        with self._lock:
            self._canonical.append((str(text), time.monotonic() if at is None else at))
        self._compare()

    def _poll_conversation(self) -> None:
        conversation = self._conversation
        if conversation is None:
            return
        try:
            turns = tuple(conversation.turns)
        except Exception:  # noqa: BLE001 - observation only
            return
        for turn in turns:
            turn_id = getattr(turn, "turn_id", None)
            if turn_id in self._seen_turns:
                continue
            self._seen_turns.add(turn_id)
            role = getattr(getattr(turn, "role", None), "value", "")
            if str(role).lower() != "user":
                continue
            accepted = getattr(turn, "accepted_at", None)
            at = None
            if accepted is not None:
                from datetime import UTC, datetime

                age = (datetime.now(UTC) - accepted).total_seconds()
                at = time.monotonic() - max(0.0, age)
            self.observe_canonical_user_turn(str(getattr(turn, "text", "")), at)

    # -- results -----------------------------------------------------------------------
    def _read_results(self) -> None:
        while not self._closed.is_set():
            try:
                kind, text, available_at, decode_ms, audio_at = self._results.get(
                    timeout=0.5
                )
            except queue.Empty:
                self._poll_conversation()
                continue
            except (EOFError, OSError):
                return
            if kind == "ready":
                LOGGER.info(
                    "ASR shadow ready | engine=%s | load_ms=%.1f", text, available_at
                )
            elif kind == "error":
                LOGGER.warning("ASR shadow unavailable | %s", text)
                return
            elif kind == "final":
                with self._lock:
                    self._locals.append(_Local(text, available_at, decode_ms, audio_at))
                self._poll_conversation()
                self._compare()
            elif kind == "closed":
                return

    def _compare(self) -> None:
        from jarvis.asr.metrics import cer, intent_agrees

        with self._lock:
            pairs = []
            for canonical_text, canonical_at in list(self._canonical):
                match = min(
                    (
                        local
                        for local in self._locals
                        if abs(local.available_at - canonical_at) <= _MATCH_WINDOW_S
                    ),
                    key=lambda local: abs(local.available_at - canonical_at),
                    default=None,
                )
                if match is None:
                    continue
                pairs.append((canonical_text, canonical_at, match))
                self._canonical.remove((canonical_text, canonical_at))
                self._locals.remove(match)
        for canonical_text, canonical_at, local in pairs:
            self.compared += 1
            LOGGER.info(
                "ASR shadow comparison | engine=%s | intent_agrees=%s | cer=%.3f | "
                "local_minus_canonical_ms=%.1f | decode_ms=%.1f | dropped_frames=%s",
                self.spec.split(":", 1)[0],
                intent_agrees(canonical_text, local.text),
                cer(canonical_text, local.text),
                (local.available_at - canonical_at) * 1000.0,
                local.decode_ms,
                self.dropped,
            )

    def close(self) -> None:
        if self._closed.is_set():
            return
        try:
            self._frames.put(None, timeout=1.0)
        except queue.Full:
            pass
        self._process.join(timeout=5.0)
        if self._process.is_alive():
            self._process.terminate()
        self._closed.set()
        self._reader.join(timeout=2.0)
