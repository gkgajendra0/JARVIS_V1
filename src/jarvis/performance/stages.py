"""High-resolution, low-overhead stage timing for governed execution paths.

``time.monotonic()`` ticks at ~15.6 ms on Windows with Python 3.11, so every stage
uses ``time.perf_counter()``. A :class:`StageTimer` is bound to the current context
(``contextvars``, which ``asyncio.to_thread`` propagates), so lower layers such as the
Authority broker, the OPA client and the audit store can contribute sub-stages
without changing their interfaces. When no timer is active, :func:`record` and
:func:`stage` cost one ContextVar lookup.

Timing lines carry operation names, outcomes and durations only; never parameters,
transcripts, paths or identities.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Iterator
from contextvars import ContextVar

LOGGER = logging.getLogger("jarvis.perf")

_CURRENT: ContextVar[StageTimer | None] = ContextVar("jarvis_stage_timer", default=None)


class StageTimer:
    __slots__ = ("_counts", "_labels", "_stages", "scope", "started")

    def __init__(self, scope: str, **labels: object) -> None:
        self.scope = scope
        self._labels = {key: str(value) for key, value in labels.items()}
        self._stages: dict[str, float] = {}
        self._counts: dict[str, int] = {}
        self.started = time.perf_counter()

    def add(self, name: str, elapsed_ms: float) -> None:
        self._stages[name] = self._stages.get(name, 0.0) + max(0.0, elapsed_ms)
        self._counts[name] = self._counts.get(name, 0) + 1

    def label(self, **labels: object) -> None:
        self._labels.update({key: str(value) for key, value in labels.items()})

    @property
    def stages(self) -> dict[str, float]:
        return dict(self._stages)

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.started) * 1000.0

    def emit(self, outcome: str) -> None:
        parts = [f"scope={self.scope}"]
        parts += [f"{key}={value}" for key, value in self._labels.items()]
        parts.append(f"outcome={outcome}")
        for name, value in self._stages.items():
            count = self._counts.get(name, 1)
            suffix = f"x{count}" if count > 1 else ""
            parts.append(f"{name}_ms={value:.2f}{suffix}")
        parts.append(f"total_ms={self.elapsed_ms():.2f}")
        LOGGER.info("Perf stages | %s", " | ".join(parts))


def current() -> StageTimer | None:
    return _CURRENT.get()


def record(name: str, elapsed_ms: float) -> None:
    timer = _CURRENT.get()
    if timer is not None:
        timer.add(name, elapsed_ms)


@contextlib.contextmanager
def stage(name: str) -> Iterator[None]:
    timer = _CURRENT.get()
    if timer is None:
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        timer.add(name, (time.perf_counter() - started) * 1000.0)


@contextlib.contextmanager
def bound(timer: StageTimer) -> Iterator[StageTimer]:
    """Make ``timer`` current for nested stages; restores the previous timer."""

    token = _CURRENT.set(timer)
    try:
        yield timer
    finally:
        _CURRENT.reset(token)


def elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0
