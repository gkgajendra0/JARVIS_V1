"""Bringing a window forward survives Windows' foreground lock.

Owner PC, 23 Dec 2026: WhatsApp opened behind the Claude window and "bring
it to the front" failed: SetForegroundWindow raised (a background process
may not take the foreground) and the action was reported as unknown.
"""

from types import SimpleNamespace

from jarvis.capabilities.windows_focus import request_foreground  # re-export


class Win32:
    def __init__(self, refuse: int):
        self.refuse = refuse  # how many SetForegroundWindow calls raise
        self.calls: list[tuple] = []

    # win32gui
    def SetForegroundWindow(self, hwnd):
        self.calls.append(("SetForegroundWindow", hwnd))
        if self.refuse > 0:
            self.refuse -= 1
            raise OSError("(0, 'SetForegroundWindow', 'No error message is available')")

    def GetForegroundWindow(self):
        return 77

    def BringWindowToTop(self, hwnd):
        self.calls.append(("BringWindowToTop", hwnd))

    def SetWindowPos(self, hwnd, after, *_):
        self.calls.append(("SetWindowPos", hwnd, after))

    # win32process / win32api
    def GetWindowThreadProcessId(self, hwnd):
        return (500, 1)

    def AttachThreadInput(self, ours, theirs, attach):
        self.calls.append(("AttachThreadInput", ours, theirs, attach))

    def GetCurrentThreadId(self):
        return 9

    def keybd_event(self, key, scan, flags, extra):
        self.calls.append(("keybd_event", key, flags))


CON = SimpleNamespace(
    VK_MENU=0x12,
    KEYEVENTF_KEYUP=2,
    SWP_NOMOVE=2,
    SWP_NOSIZE=1,
    SWP_SHOWWINDOW=0x40,
    HWND_TOPMOST=-1,
    HWND_NOTOPMOST=-2,
)


def _run(fake):
    request_foreground(
        42, win32api=fake, win32con=CON, win32gui=fake, win32process=fake
    )
    return [call[0] for call in fake.calls]


def test_allowed_request_is_a_single_call():
    assert _run(Win32(refuse=0)) == ["SetForegroundWindow"]


def test_locked_foreground_uses_the_foreground_threads_input_and_detaches():
    fake = Win32(refuse=1)
    names = _run(fake)
    assert names == [
        "SetForegroundWindow",
        "AttachThreadInput",
        "BringWindowToTop",
        "SetForegroundWindow",
        "AttachThreadInput",
    ]
    assert fake.calls[1] == ("AttachThreadInput", 9, 500, True)
    assert fake.calls[-1] == ("AttachThreadInput", 9, 500, False)


def test_then_an_alt_tap_then_the_window_is_raised_anyway():
    fake = Win32(refuse=3)
    names = _run(fake)
    assert names.count("keybd_event") == 2
    assert names[-2:] == ["SetWindowPos", "SetWindowPos"]
    assert fake.calls[-2][2] == CON.HWND_TOPMOST
    assert fake.calls[-1][2] == CON.HWND_NOTOPMOST
