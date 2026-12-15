"""Read-only qualification probe for the quarantined native Chrome tab capability (W8).

Never invokes anything, sends no keys, reads no page text and prints no tab titles.
Bring a normal Chrome window to the foreground within the countdown. The probe:

1. binds the foreground window identity exactly as ``ChromeTabBackend.foreground``;
2. runs the existing bounded control-view traversal (``_native_controls``) in a
   single-threaded apartment (current implementation) and in a multithreaded
   apartment (Microsoft's recommended apartment for UIA clients), each with and
   without ``IUIAutomation2`` connection/transaction timeouts when available;
3. reports whether exactly one tab strip and one enabled "New tab" button were
   found, the tab count, nodes are bounded at 400, and wall time per attempt.

Qualification passes only if every attempt finds the shape, all attempts agree on
the tab count, and each completes well inside the 2 s verification window. The
capability stays disabled regardless; enabling it is a separate, reviewed change.
"""

from __future__ import annotations

import json
import platform
import sys
import threading
import time


def _attempt(apartment: str, timeouts: bool) -> dict:
    import pythoncom
    from comtypes.client import CreateObject, GetModule

    from jarvis.capabilities.browser_chrome_tab import ChromeTabBackend, ChromeTabError

    result: dict = {"apartment": apartment, "uia_timeouts": timeouts}
    if apartment == "MTA":
        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
    else:
        pythoncom.CoInitialize()
    try:
        library = GetModule("UIAutomationCore.dll")
        automation = CreateObject(
            library.CUIAutomation, interface=library.IUIAutomation
        )
        if timeouts:
            try:
                automation2 = automation.QueryInterface(library.IUIAutomation2)
                automation2.ConnectionTimeout = 1000
                automation2.TransactionTimeout = 1000
                automation = automation2
            except Exception as exc:  # noqa: BLE001 - report, do not fail the probe
                result["timeouts_unavailable"] = type(exc).__name__
        target = ChromeTabBackend.foreground()
        started = time.perf_counter()
        try:
            root = automation.ElementFromHandle(target.hwnd)
            count, _button = ChromeTabBackend._native_controls(
                automation, root, target.pid
            )
            result.update(shape_found=True, tab_count=count)
        except ChromeTabError as exc:
            result.update(shape_found=False, reason=str(exc))
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        result["foreground_unchanged"] = ChromeTabBackend.foreground() == target
    except Exception as exc:  # noqa: BLE001 - report the failure class only
        result.update(shape_found=False, error=type(exc).__name__)
    finally:
        pythoncom.CoUninitialize()
    return result


def _chrome_version() -> str:
    try:
        import psutil
        import win32api
        import win32gui
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())
        exe = psutil.Process(pid).exe()
        info = win32api.GetFileVersionInfo(exe, "\\")
        ms, ls = info["FileVersionMS"], info["FileVersionLS"]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception as exc:  # noqa: BLE001
        return f"unknown ({type(exc).__name__})"


def main() -> int:
    if platform.system() != "Windows":
        print("Windows only.")
        return 2
    for remaining in range(5, 0, -1):
        print(f"Focus a normal Chrome window... {remaining}", flush=True)
        time.sleep(1)
    attempts = []
    for apartment in ("STA", "MTA"):
        for timeouts in (False, True):
            box: dict = {}
            worker = threading.Thread(
                target=lambda a=apartment, t=timeouts, b=box: b.update(_attempt(a, t))
            )
            started = time.perf_counter()
            worker.start()
            worker.join(timeout=5.0)
            if worker.is_alive():
                box = {
                    "apartment": apartment,
                    "uia_timeouts": timeouts,
                    "shape_found": False,
                    "error": "blocked_over_5s",
                }
            box["thread_ms"] = round((time.perf_counter() - started) * 1000, 1)
            attempts.append(box)
    counts = {a.get("tab_count") for a in attempts if a.get("shape_found")}
    qualified = (
        all(a.get("shape_found") for a in attempts)
        and len(counts) == 1
        and all(a.get("elapsed_ms", 1e9) < 750 for a in attempts)
        and all(a.get("foreground_unchanged") for a in attempts)
    )
    report = {
        "chrome_version": _chrome_version(),
        "attempts": attempts,
        "read_only_shape_qualified": qualified,
        "capability_enabled": False,
    }
    print(json.dumps(report, indent=2))
    return 0 if qualified else 1


if __name__ == "__main__":
    sys.exit(main())
