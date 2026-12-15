"""Event-loop stall watchdog: measures stalls and names the code that caused them.

Every audio path in JARVIS (capture routing, wake detection, the realtime
websocket, VAD scheduling) runs on one asyncio event loop. Synchronous work on
that loop delays all of them at once; the 7bcfc770 physical run showed the
symptoms (microphone backlog, "VAD inference is slower than realtime") without
saying which code ran. A daemon thread watches a loop heartbeat and, when it is
late, samples the loop thread's Python stack once. When the loop recovers it logs
one line: the stall length and the innermost frames (file:line function).

Diagnostic only: it never touches audio, conversation text or arguments - frames
carry module paths, line numbers and function names, nothing else. Reports are
rate-limited.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable

LOGGER = logging.getLogger(__name__)

WATCHDOG_ENV = "JARVIS_LOOP_WATCHDOG"
DEFAULT_THRESHOLD_SECONDS = 0.2
_HEARTBEAT_SECONDS = 0.02
_MAX_REPORTS_PER_MINUTE = 20
_FRAMES = 6


def watchdog_enabled() -> bool:
    return os.environ.get(WATCHDOG_ENV, "1") != "0"


def _short(filename: str) -> str:
    normalized = filename.replace("\\", "/")
    for marker in ("/site-packages/", "/src/", "/Lib/", "/lib/python"):
        index = normalized.rfind(marker)
        if index >= 0:
            return normalized[index + len(marker) :]
    return normalized.rsplit("/", 1)[-1]


def format_stack(frame) -> str:
    """Innermost frames, plus the innermost JARVIS frame (the caller to fix)."""

    summary = traceback.extract_stack(frame)
    tail = summary[-_FRAMES:]
    owned = [item for item in summary if "/jarvis/" in item.filename.replace("\\", "/")]
    parts = [] if not owned or owned[-1] in tail else [owned[-1]]
    rendered = [f"{_short(item.filename)}:{item.lineno}({item.name})" for item in parts]
    if parts:
        rendered.append("...")
    rendered += [f"{_short(item.filename)}:{item.lineno}({item.name})" for item in tail]
    return " > ".join(rendered)


class EventLoopWatchdog:
    def __init__(
        self,
        *,
        threshold_seconds: float = DEFAULT_THRESHOLD_SECONDS,
        report: Callable[[float, str], None] | None = None,
    ) -> None:
        if threshold_seconds <= 0:
            raise ValueError("watchdog threshold must be positive")
        self._threshold = float(threshold_seconds)
        self._report = report or self._log
        self._tick = time.monotonic()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._heartbeat: asyncio.Task | None = None
        self._loop_thread_id: int | None = None
        self._reports: deque[float] = deque()
        self.stalls = 0
        self.max_stall_seconds = 0.0

    async def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("event-loop watchdog is already started")
        self._loop_thread_id = threading.get_ident()
        self._tick = time.monotonic()
        self._heartbeat = asyncio.create_task(
            self._beat(), name="jarvis-loop-watchdog-heartbeat"
        )
        self._thread = threading.Thread(
            target=self._watch, name="jarvis-loop-watchdog", daemon=True
        )
        self._thread.start()

    async def aclose(self) -> None:
        self._stop.set()
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            await asyncio.gather(self._heartbeat, return_exceptions=True)
        if self._thread is not None:
            self._thread.join(timeout=1)
        if self.stalls:
            LOGGER.info(
                "Event loop stall summary | stalls=%s | max_ms=%.0f",
                self.stalls,
                self.max_stall_seconds * 1000,
            )

    async def _beat(self) -> None:
        while True:
            self._tick = time.monotonic()
            await asyncio.sleep(_HEARTBEAT_SECONDS)

    def _watch(self) -> None:
        stalled_since: float | None = None
        stack = ""
        while not self._stop.wait(_HEARTBEAT_SECONDS):
            tick = self._tick
            now = time.monotonic()
            if stalled_since is None:
                if now - tick > self._threshold + _HEARTBEAT_SECONDS:
                    stalled_since = tick
                    stack = self._sample()
                continue
            if tick > stalled_since:
                duration = tick - stalled_since - _HEARTBEAT_SECONDS
                stalled_since = None
                self.stalls += 1
                self.max_stall_seconds = max(self.max_stall_seconds, duration)
                if self._allow_report(now):
                    self._report(duration, stack)

    def _sample(self) -> str:
        frame = sys._current_frames().get(self._loop_thread_id or -1)
        return format_stack(frame) if frame is not None else "unavailable"

    def _allow_report(self, now: float) -> bool:
        while self._reports and now - self._reports[0] > 60:
            self._reports.popleft()
        if len(self._reports) >= _MAX_REPORTS_PER_MINUTE:
            return False
        self._reports.append(now)
        return True

    @staticmethod
    def _log(duration: float, stack: str) -> None:
        LOGGER.warning(
            "Event loop stall | duration_ms=%.0f | stack=%s", duration * 1000, stack
        )
