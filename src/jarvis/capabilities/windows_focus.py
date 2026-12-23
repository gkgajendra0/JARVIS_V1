"""Reliable foreground-window activation for generic JARVIS Hands.

Windows does not guarantee that foreground state is observable synchronously after
``SetForegroundWindow``. The operating system also owns foreground-stealing policy.
JARVIS therefore requests focus once and polls the actual foreground HWND for a short,
bounded interval instead of treating one immediate snapshot as authoritative.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from jarvis.capabilities.windows_native import (
    PyWin32WindowBackend,
    WindowManagementExecutor,
    WindowSnapshot,
)

LOGGER = logging.getLogger(__name__)


class PollingForegroundWindowBackend(PyWin32WindowBackend):
    """Request foreground activation once, then verify eventual Win32 state."""

    def __init__(
        self,
        *,
        verification_timeout_seconds: float = 1.0,
        poll_seconds: float = 0.05,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 0.1 <= verification_timeout_seconds <= 3.0:
            raise ValueError(
                "focus verification timeout must be between 0.1 and 3 seconds"
            )
        if not 0.01 <= poll_seconds <= 0.25:
            raise ValueError(
                "focus poll interval must be between 0.01 and 0.25 seconds"
            )
        self._verification_timeout_seconds = float(verification_timeout_seconds)
        self._poll_seconds = float(poll_seconds)
        self._sleeper = sleeper
        self._monotonic = monotonic

    def focus(self, app: str) -> WindowSnapshot:
        _, win32api, win32con, win32gui, win32process = self._modules()
        current = self.snapshot(app)
        if current.iconic:
            win32gui.ShowWindow(current.hwnd, win32con.SW_RESTORE)
        request_foreground(
            current.hwnd,
            win32api=win32api,
            win32con=win32con,
            win32gui=win32gui,
            win32process=win32process,
        )

        deadline = self._monotonic() + self._verification_timeout_seconds
        latest = self.snapshot(app)
        while not latest.foreground and self._monotonic() < deadline:
            self._sleeper(self._poll_seconds)
            latest = self.snapshot(app)
        return latest


def request_foreground(hwnd, *, win32api, win32con, win32gui, win32process) -> None:
    """Ask Windows to bring ``hwnd`` to the front, surviving its foreground lock.

    A background process (JARVIS) may not take the foreground: plain
    ``SetForegroundWindow`` then raises, and the window stays hidden behind the
    current one (owner PC, 23 Dec 2026: WhatsApp behind the Claude window,
    "focus_window ... outcome unknown"). The documented ways around it, in
    order: share the foreground thread's input state for the call, then a
    synthetic ALT tap (which grants the next foreground request). If both fail,
    the window is still raised to the top of the z-order. The caller verifies
    the real foreground afterwards, so nothing is claimed that did not happen.
    """

    try:
        win32gui.SetForegroundWindow(hwnd)
        return
    except Exception as exc:  # noqa: BLE001 - pywintypes.error: foreground lock
        LOGGER.info("Foreground request refused; retrying | reason=%s", exc)
    foreground = win32gui.GetForegroundWindow()
    ours = win32api.GetCurrentThreadId()
    theirs = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else 0
    attached = False
    try:
        if theirs and theirs != ours:
            win32process.AttachThreadInput(ours, theirs, True)
            attached = True
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
        return
    except Exception as exc:  # noqa: BLE001
        LOGGER.info("Foreground request refused after input attach | reason=%s", exc)
    finally:
        if attached:
            try:
                win32process.AttachThreadInput(ours, theirs, False)
            except Exception as exc:  # noqa: BLE001
                LOGGER.debug("Input detach failed | reason=%s", exc)
    try:
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
        win32gui.SetForegroundWindow(hwnd)
        return
    except Exception as exc:  # noqa: BLE001
        LOGGER.info("Foreground request refused; raising the window | reason=%s", exc)
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
    win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
    win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)


class ReliableWindowManagementExecutor(WindowManagementExecutor):
    """Production window executor using bounded eventual-state foreground verification."""

    def __init__(self, backend=None) -> None:
        super().__init__(backend or PollingForegroundWindowBackend())
