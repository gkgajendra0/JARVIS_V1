"""Let JARVIS hear and answer while a game uses the processor.

Owner PC, 26 Dec 2026, with a game running: 106 pauses of the audio loop in
nine minutes (up to 2.2 s) and speech detection "slower than realtime". JARVIS
needs little processor time but needs it at once, so its own process runs one
step above normal. ``JARVIS_PROCESS_PRIORITY=normal`` switches this off.
"""

from __future__ import annotations

import logging
import os
import sys

LOGGER = logging.getLogger(__name__)

PRIORITY_ENV = "JARVIS_PROCESS_PRIORITY"
_ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000


def raise_process_priority() -> bool:
    if sys.platform != "win32":
        return False
    if os.environ.get(PRIORITY_ENV, "").strip().casefold() == "normal":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.SetPriorityClass.restype = wintypes.BOOL
        done = bool(
            kernel.SetPriorityClass(
                kernel.GetCurrentProcess(), _ABOVE_NORMAL_PRIORITY_CLASS
            )
        )
    except (OSError, AttributeError):
        done = False
    if not done:
        LOGGER.warning("The process priority could not be raised")
    return done
