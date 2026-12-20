"""Generic desktop execution-engine boundary for governed JARVIS Hands.

An engine discovers windows, observes and searches accessibility trees, reads
controls and performs single input steps. It is an execution substrate only:
Authority, permits, leases, intent binding, identity binding and the decision
whether a result counts as verified stay with the JARVIS capability runtime.

Every engine failure states whether input may have reached the desktop.
``input_emitted`` is ``False`` when the engine guarantees nothing was sent,
``True`` when input was sent and ``None`` when that is unknown. Callers must
never replay a step whose input state is ``True`` or ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class DesktopEngineError(RuntimeError):
    """A refused or failed engine call with its input evidence."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        input_emitted: bool | None = False,
        completed: int | None = None,
        requested: int | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.input_emitted = input_emitted
        self.completed = completed
        self.requested = requested
        self.evidence = dict(evidence or {})

    @property
    def effect(self) -> str:
        """``none`` only when the engine guarantees no input; else ``unknown``."""

        return "none" if self.input_emitted is False else "unknown"


@dataclass(frozen=True, slots=True)
class EngineWindow:
    ref: str
    title: str
    app: str
    app_ref: str
    pid: int | None
    active: bool


@dataclass(frozen=True, slots=True)
class EngineElement:
    ref: str
    role: str
    name: str = ""
    value: str = ""
    description: str = ""
    states: dict[str, str] = field(default_factory=dict)
    actions: tuple[str, ...] = ()
    parent: str = ""
    depth: int = 0
    # Screen bounds (x, y, width, height) when the engine reports them.
    bounds: tuple[int, int, int, int] | None = None

    def summary(self, *, value_chars: int = 120) -> dict[str, str]:
        item = {"ref": self.ref, "role": self.role}
        if self.name:
            item["name"] = self.name[:160]
        if self.value:
            item["value"] = self.value[:value_chars]
        if self.bounds is not None:
            x, y, w, h = self.bounds
            # Centre point, screen pixels: lets the model tell "first",
            # "second" or "last" by reading order on screen.
            item["at"] = f"{x + w // 2},{y + h // 2}"
        return item


@dataclass(frozen=True, slots=True)
class EngineObservation:
    window: EngineWindow | None
    elements: tuple[EngineElement, ...]
    snapshot_id: str
    coverage_complete: bool
    timing_ms: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EngineSearch:
    matches: tuple[EngineElement, ...]
    total: int
    complete: bool
    timing_ms: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EngineRead:
    ref: str
    ok: bool
    element: EngineElement | None
    code: str = ""


@dataclass(frozen=True, slots=True)
class EngineActResult:
    input_emitted: bool
    evidence: dict[str, Any]
    timing_ms: dict[str, int] = field(default_factory=dict)
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class EngineScreen:
    """The current full-desktop GUI frame: pixels GUI clicks are planned in."""

    width: int
    height: int
    image: str


@dataclass(frozen=True, slots=True)
class EngineZoom:
    """An enlarged region of the current frame; pixel (u, v) maps to the frame."""

    image: str
    region: tuple[float, float, float, float]
    width: int
    height: int
    scale_x: float
    scale_y: float

    def frame_point(self, u: float, v: float) -> tuple[float, float]:
        return self.region[0] + u / self.scale_x, self.region[1] + v / self.scale_y


class DesktopEngine(Protocol):
    """One persistent desktop session; every method blocks and is thread-safe."""

    name: str

    @property
    def instance_id(self) -> str: ...

    def windows(self) -> tuple[EngineWindow, ...]: ...

    def observe(self, window_ref: str) -> EngineObservation: ...

    def find(
        self, window_ref: str, query: dict[str, str], *, limit: int
    ) -> EngineSearch: ...

    def read(self, refs: tuple[str, ...]) -> tuple[EngineRead, ...]: ...

    def read_text(self, ref: str, *, limit: int) -> str: ...

    def act(
        self, window_ref: str, action: dict[str, Any], *, request_id: str
    ) -> EngineActResult: ...

    def screenshot(self) -> EngineScreen: ...

    def zoom(self, region: tuple[float, float, float, float]) -> EngineZoom: ...

    def click_point(
        self, x: float, y: float, *, request_id: str, mouse: str = "click"
    ) -> EngineActResult: ...

    def diagnostics(self) -> dict[str, Any]: ...

    def close(self) -> None: ...
