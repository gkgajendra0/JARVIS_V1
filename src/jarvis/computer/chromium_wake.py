"""Wake the lazy accessibility tree of Chromium-based windows on Windows.

Chromium, and so Electron, WebView2 and CEF applications (the current WhatsApp
for Windows, Teams, Slack, Discord, Spotify, VS Code ...), do not build their
web-content accessibility tree until an assistive client asks for it. Until
then a UI Automation reader sees an almost empty window. Reading one property
of the page root (the first raw child of a ``Chrome_RenderWidgetHostHWND``
renderer window) asks for it; the tree arrives about 0.1 s later.

This module only READS accessibility properties. It never focuses, clicks or
types, so it cannot change anything in the application. Every COM call runs on
a daemon thread with a deadline, because a hung renderer can block a UIA call
for a long time; a renderer that does not answer in time is skipped for a
while instead of being waited on again.
"""

from __future__ import annotations

import logging
import platform
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)

RENDERER_CLASS = "Chrome_RenderWidgetHostHWND"
_FRESH_SECONDS = 60.0
_SKIP_HUNG_SECONDS = 300.0
_DEFAULT_TIMEOUT = 1.5


@dataclass(frozen=True, slots=True)
class WakeReport:
    """What happened to one window's renderers.

    ``state`` is one of ``not_chromium`` (nothing to wake), ``woken`` (a renderer
    was asked just now: observe again), ``already_awake`` (asked recently),
    ``timeout`` (a renderer did not answer in time), ``unavailable``.
    """

    state: str
    renderers: int = 0
    elapsed_ms: float = 0.0

    @property
    def observe_again(self) -> bool:
        return self.state == "woken"


class ChromiumTreeWaker:
    """Per-process cache around the find-renderers and read-property steps."""

    def __init__(
        self,
        *,
        find_renderers: Callable[[int], list[int]] | None = None,
        touch_page_root: Callable[[int], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self._find = find_renderers or _native_renderers
        self._touch = touch_page_root or _native_touch_page_root
        self._clock = clock
        self._timeout = timeout
        self._lock = threading.Lock()
        self._woken: dict[int, float] = {}
        self._hung: dict[int, float] = {}

    def wake(self, pid: int | None) -> WakeReport:
        started = time.perf_counter()
        if not pid or pid <= 0:
            return WakeReport("unavailable")
        try:
            renderers = list(self._find(int(pid)))
        except Exception:
            LOGGER.debug("Chromium renderer discovery failed", exc_info=True)
            return WakeReport("unavailable")
        if not renderers:
            return WakeReport("not_chromium", 0, _ms(started))
        now = self._clock()
        with self._lock:
            due = [
                hwnd
                for hwnd in renderers
                if now - self._woken.get(hwnd, -1e9) > _FRESH_SECONDS
                and now - self._hung.get(hwnd, -1e9) > _SKIP_HUNG_SECONDS
            ]
        if not due:
            return WakeReport("already_awake", len(renderers), _ms(started))
        woke = timed_out = False
        for hwnd in due:
            outcome = _with_deadline(lambda h=hwnd: self._touch(h), self._timeout)
            with self._lock:
                if outcome is None:
                    self._hung[hwnd] = self._clock()
                    timed_out = True
                else:
                    self._woken[hwnd] = self._clock()
                    woke = woke or bool(outcome)
        state = "woken" if woke else ("timeout" if timed_out else "already_awake")
        report = WakeReport(state, len(renderers), _ms(started))
        LOGGER.info(
            "Chromium accessibility wake | state=%s | renderers=%s | elapsed_ms=%.1f",
            report.state,
            report.renderers,
            report.elapsed_ms,
        )
        return report


def default_waker() -> ChromiumTreeWaker | None:
    if platform.system() != "Windows":
        return None
    return ChromiumTreeWaker()


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def _with_deadline(work: Callable[[], bool], timeout: float) -> bool | None:
    """Run ``work`` on a daemon thread; ``None`` when it did not finish in time."""

    box: list[bool] = []

    def run() -> None:
        try:
            box.append(bool(work()))
        except Exception:
            LOGGER.debug("Chromium page-root read failed", exc_info=True)
            box.append(False)

    thread = threading.Thread(target=run, name="jarvis-chromium-wake", daemon=True)
    thread.start()
    thread.join(timeout)
    return box[0] if box else None


# -- native Windows implementation ---------------------------------------------


def _native_renderers(pid: int) -> list[int]:
    """Visible renderer child windows inside the top-level windows of ``pid``."""

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumChildWindows.argtypes = [wintypes.HWND, enum_proc, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int

    tops: list[int] = []

    def on_top(hwnd, _lparam):
        owner = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            tops.append(int(hwnd))
        return True

    user32.EnumWindows(enum_proc(on_top), 0)
    renderers: list[int] = []
    classes: dict[str, int] = {}
    buffer = ctypes.create_unicode_buffer(128)

    def on_child(hwnd, _lparam):
        if user32.GetClassNameW(hwnd, buffer, 128):
            name = buffer.value
            classes[name] = classes.get(name, 0) + 1
            if name == RENDERER_CLASS and user32.IsWindowVisible(hwnd):
                renderers.append(int(hwnd))
        return True

    child_proc = enum_proc(on_child)
    for top in tops:
        user32.EnumChildWindows(top, child_proc, 0)
    if not renderers and pid not in _DESCRIBED:
        # Diagnostics only: window class names (no titles, no content), once
        # per process, to explain an app whose accessibility tree stays dark.
        _DESCRIBED.add(pid)
        LOGGER.info(
            "Chromium renderer search | pid=%s | top_windows=%s | child_classes=%s",
            pid,
            len(tops),
            ",".join(
                f"{name}:{count}"
                for name, count in sorted(classes.items(), key=lambda kv: -kv[1])[:12]
            )
            or "-",
        )
    return _unique(renderers)


_DESCRIBED: set[int] = set()


def _unique(values: Iterable[int]) -> list[int]:
    seen: dict[int, None] = {}
    for value in values:
        seen.setdefault(value, None)
    return list(seen)


def _native_touch_page_root(hwnd: int) -> bool:
    """Read a property of the renderer's page root; True when one was read."""

    import pythoncom

    pythoncom.CoInitialize()
    try:
        from comtypes.client import CreateObject, GetModule

        from jarvis.computer.comtypes_cache import configure_comtypes_gen_dir

        configure_comtypes_gen_dir()
        library = GetModule("UIAutomationCore.dll")
        automation = CreateObject(
            library.CUIAutomation, interface=library.IUIAutomation
        )
        walker = automation.RawViewWalker
        renderer = automation.ElementFromHandle(hwnd)
        page = walker.GetFirstChildElement(renderer)
        if not page:
            return False
        # The read itself is the request for the tree.
        _ = page.CurrentControlType
        _ = page.CurrentName
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            # The arriving tree replaces the old root: probe from a fresh handle.
            fresh = walker.GetFirstChildElement(automation.ElementFromHandle(hwnd))
            if fresh and walker.GetFirstChildElement(fresh):
                return True
            time.sleep(0.05)
        return True
    finally:
        pythoncom.CoUninitialize()
