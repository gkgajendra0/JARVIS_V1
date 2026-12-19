"""Where a bound window sits in the desktop engine's screenshot frame.

The engine scales its full-desktop screenshot to fit 1366x768 and maps GUI
click pixels back to the native desktop. To show the model only the bound
application window, and to refuse any picture-based click that would land
outside it, JARVIS needs that window's rectangle in frame pixels.

The native rectangle comes from the window manager in physical pixels (the
thread is made per-monitor DPI aware for the reads, then restored). The frame
covers either the whole virtual desktop or the primary monitor; the one whose
aspect ratio matches the frame is used. When nothing matches, or the window
cannot be found, the answer is ``None`` and picture-based clicks stay off:
this module fails closed.
"""

from __future__ import annotations

import logging
import platform
from collections.abc import Callable
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)

_ASPECT_TOLERANCE = 0.02
_MIN_SIDE = 16


@dataclass(frozen=True, slots=True)
class Rect:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    def contains(self, x: float, y: float, *, margin: float = 0.0) -> bool:
        return (
            self.left + margin <= x <= self.right - margin
            and self.top + margin <= y <= self.bottom - margin
        )

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.left, self.top, self.right, self.bottom)


@dataclass(frozen=True, slots=True)
class NativeLayout:
    """Physical-pixel facts read from the window manager."""

    window: Rect
    virtual: Rect
    primary: Rect


def frame_desktop(
    layout: NativeLayout, frame_width: int, frame_height: int
) -> Rect | None:
    """The native desktop the frame shows: the one whose aspect matches."""

    if frame_width <= 0 or frame_height <= 0:
        return None
    aspect = frame_width / frame_height
    for candidate in (layout.virtual, layout.primary):
        if candidate.width <= 0 or candidate.height <= 0:
            continue
        if (
            abs(candidate.width / candidate.height - aspect)
            <= _ASPECT_TOLERANCE * aspect
        ):
            return candidate
    return None


def native_to_frame(
    layout: NativeLayout, x: float, y: float, frame_width: int, frame_height: int
) -> tuple[float, float] | None:
    desktop = frame_desktop(layout, frame_width, frame_height)
    if desktop is None:
        return None
    return (
        (x - desktop.left) * frame_width / desktop.width,
        (y - desktop.top) * frame_height / desktop.height,
    )


def frame_rect(
    layout: NativeLayout, frame_width: int, frame_height: int
) -> Rect | None:
    """The window's rectangle in frame pixels, clipped to the frame."""

    desktop = frame_desktop(layout, frame_width, frame_height)
    if desktop is None:
        return None
    sx, sy = frame_width / desktop.width, frame_height / desktop.height
    rect = Rect(
        max(0.0, (layout.window.left - desktop.left) * sx),
        max(0.0, (layout.window.top - desktop.top) * sy),
        min(float(frame_width), (layout.window.right - desktop.left) * sx),
        min(float(frame_height), (layout.window.bottom - desktop.top) * sy),
    )
    if rect.width < _MIN_SIDE or rect.height < _MIN_SIDE:
        return None
    return rect


class WindowGeometry:
    """``rect(pid, title, w, h)``: the bound window in frame pixels, or None."""

    def __init__(self, native: Callable[[int, str], NativeLayout | None] | None = None):
        self._native = native or _native_layout

    def rect(
        self, pid: int | None, title: str, frame_width: int, frame_height: int
    ) -> Rect | None:
        if not title:
            return None
        try:
            layout = self._native(int(pid or 0), title)
        except Exception:
            LOGGER.debug("Window geometry unavailable", exc_info=True)
            return None
        if layout is None:
            return None
        return frame_rect(layout, frame_width, frame_height)


def default_geometry() -> WindowGeometry | None:
    return WindowGeometry() if platform.system() == "Windows" else None


# -- native Windows implementation ---------------------------------------------


def _native_layout(pid: int, title: str) -> NativeLayout | None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    dwmapi.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    set_context = getattr(user32, "SetThreadDpiAwarenessContext", None)
    if set_context is not None:
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_void_p

    previous = None
    if set_context is not None:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2: physical pixels for this thread.
        previous = set_context(ctypes.c_void_p(-4))
    try:
        matches: list[tuple[int, int]] = []

        def on_top(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value != title:
                return True
            owner = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            matches.append((int(hwnd), int(owner.value)))
            return True

        user32.EnumWindows(enum_proc(on_top), 0)
        if not matches:
            return None
        own = [hwnd for hwnd, owner in matches if pid and owner == pid]
        if len(own) == 1:
            hwnd = own[0]
        elif len(matches) == 1:
            hwnd = matches[0][0]
        else:
            return None  # ambiguous: two windows with this title
        rect = wintypes.RECT()
        # DWMWA_EXTENDED_FRAME_BOUNDS excludes the invisible resize border.
        if dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)
        ) != 0 and not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        metric = user32.GetSystemMetrics
        virtual = Rect(
            metric(76),
            metric(77),
            metric(76) + metric(78),
            metric(77) + metric(79),
        )
        primary = Rect(0, 0, metric(0), metric(1))
        return NativeLayout(
            window=Rect(rect.left, rect.top, rect.right, rect.bottom),
            virtual=virtual,
            primary=primary,
        )
    finally:
        if set_context is not None and previous:
            set_context(ctypes.c_void_p(previous))
