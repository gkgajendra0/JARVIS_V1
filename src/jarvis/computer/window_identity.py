"""Native Windows process identity for binding a window to an installed app.

Window titles and process names are not identities: a browser tab can carry
any title and several apps share host processes. JARVIS binds a window to the
catalogue identity it resolved from the owner's words using facts the
operating system reports for the window's process:

* packaged apps: the process AppUserModelID (``GetApplicationUserModelId``)
  must equal the catalogue AUMID exactly (case-insensitive);
* desktop apps listed by executable path (``{KNOWNFOLDERID}\\relative\\x.exe``
  or an absolute path): the full process image path
  (``QueryFullProcessImageNameW``) must equal the resolved catalogue path;
* desktop apps listed by a bare AppUserModelID (Chrome, Brave, VS Code and
  most other installer-based apps: ``Chrome``, ``Brave``...): Windows reports
  the Start-menu shortcut's target program for that AppsFolder item
  (``System.Link.TargetParsingPath``); the process image path must equal it.
  A different image path (a launcher stub such as ``Update.exe``) proves
  nothing either way and stays ``None``;
* anything else cannot be verified and is reported as ``None`` so callers
  refuse explicitly named-app mutations instead of guessing.

The process creation time (``GetProcessTimes``) is recorded with the image
path, so a restarted application with a reused PID is a different identity.
"""

from __future__ import annotations

import ntpath
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass

_KNOWN_FOLDER_PREFIX = re.compile(r"^\{([0-9A-Fa-f-]{36})\}\\(.+)$")


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    pid: int
    image_path: str
    created: int
    aumid: str = ""

    def payload(self) -> dict[str, object]:
        return {
            "pid": self.pid,
            "image_path": self.image_path,
            "created": self.created,
            **({"aumid": self.aumid} if self.aumid else {}),
        }


def _normal_path(value: str) -> str:
    # Windows path semantics on every host: case-insensitive, either slash.
    return ntpath.normcase(ntpath.normpath(value)) if value else ""


def identity_matches_app(
    app_id: str,
    identity: ProcessIdentity,
    *,
    known_folder=None,
    link_target: Callable[[str], str] | None = None,
) -> bool | None:
    """True/False when the catalogue id is checkable, None when it is not."""

    app_id = str(app_id or "").strip()
    if not app_id:
        return None
    if "!" in app_id and "\\" not in app_id:
        if not identity.aumid:
            return False
        return identity.aumid.casefold() == app_id.casefold()
    expected = ""
    match = _KNOWN_FOLDER_PREFIX.match(app_id)
    if match is not None:
        resolver = known_folder or known_folder_path
        base = resolver(match.group(1))
        if not base:
            return None
        expected = ntpath.join(base, match.group(2))
    elif re.match(r"^[A-Za-z]:\\", app_id) and app_id.lower().endswith(".exe"):
        expected = app_id
    elif "!" not in app_id and "\\" not in app_id:
        resolver = link_target or shortcut_target
        target = resolver(app_id)
        if target and _normal_path(target) == _normal_path(identity.image_path):
            return True
        return None
    if not expected:
        return None
    program, image = _normal_path(expected), _normal_path(identity.image_path)
    if program == image:
        return True
    # A helper program inside the app's own folder shows the window (Steam:
    # steam.exe, windows by bin\\cef\\...\\steamwebhelper.exe). Not proof, but
    # not "another app" either. Programs side by side (Word, Excel) stay False.
    if image.startswith(ntpath.dirname(program) + "\\") and ntpath.dirname(
        image
    ) != ntpath.dirname(program):
        return None
    return False


_APPS_FOLDER = "shell:::{4234d49b-0245-4df3-b780-3893943456e1}"
_LINK_TARGET = "System.Link.TargetParsingPath"
_TARGET_TIMEOUT_SECONDS = 2.0
_targets: dict[str, str] = {}
_targets_lock = threading.Lock()


def shortcut_target(app_id: str) -> str:
    """The program a bare-AUMID AppsFolder item launches ("" when unknown).

    Read from Windows' own Shell item, never from the model. Cached per
    process; looked up on a short-lived COM thread with a deadline.
    """

    if os.name != "nt" or not app_id:
        return ""
    with _targets_lock:
        if app_id in _targets:
            return _targets[app_id]
    found: list[str] = []

    def lookup() -> None:  # pragma: no cover - exercised on Windows only
        try:
            import pythoncom
            from win32com.client import Dispatch
        except ImportError:
            return
        pythoncom.CoInitialize()
        try:
            folder = Dispatch("Shell.Application").NameSpace(_APPS_FOLDER)
            if folder is None:
                return
            item = folder.ParseName(app_id)
            if item is None:
                items = folder.Items()
                for index in range(int(items.Count)):
                    candidate = items.Item(index)
                    if str(candidate.Path or "").casefold() == app_id.casefold():
                        item = candidate
                        break
            if item is None:
                return
            value = str(item.ExtendedProperty(_LINK_TARGET) or "").strip()
            if re.match(r"^[A-Za-z]:\\", value) and value.lower().endswith(".exe"):
                found.append(value)
        except Exception:  # noqa: BLE001 - unknown target: unverifiable
            return
        finally:
            pythoncom.CoUninitialize()

    worker = threading.Thread(target=lookup, name="jarvis-link-target", daemon=True)
    worker.start()
    worker.join(_TARGET_TIMEOUT_SECONDS)
    if worker.is_alive():
        return ""
    target = found[0] if found else ""
    with _targets_lock:
        _targets[app_id] = target
    return target


def known_folder_path(guid: str) -> str:
    if os.name != "nt":  # pragma: no cover - exercised on Windows only
        return ""
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    try:
        raw = uuid.UUID(guid)
    except ValueError:
        return ""
    value = GUID(
        raw.time_low,
        raw.time_mid,
        raw.time_hi_version,
        (ctypes.c_ubyte * 8)(*raw.bytes[8:]),
    )
    path = ctypes.c_wchar_p()
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    shell32.SHGetKnownFolderPath.argtypes = (
        ctypes.POINTER(GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    )
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    result = shell32.SHGetKnownFolderPath(
        ctypes.byref(value), 0, None, ctypes.byref(path)
    )
    try:
        return path.value or "" if result == 0 else ""
    finally:
        if path:
            ole32.CoTaskMemFree(ctypes.cast(path, ctypes.c_void_p))


_FRAME_HOST = "applicationframehost.exe"


def process_identity(
    pid: int, *, title: str = "", app: str = ""
) -> ProcessIdentity | None:
    """Identity of the application a window shows; None if unknown.

    HCU reports the HWND owner's PID. For a UWP app that owner is
    ApplicationFrameHost.exe while the app runs in the process of the
    CoreWindow inside the frame (HCU names that process as the app). In that
    case the frame with this title is found among the host's top-level windows
    and the identity of its hosted CoreWindow process is returned instead.
    """

    owner = _raw_process_identity(pid)
    if owner is None or ntpath.basename(owner.image_path).casefold() != _FRAME_HOST:
        return owner
    hosted = _hosted_process_ids(pid, title)
    candidates = [
        identity
        for identity in (_raw_process_identity(item) for item in hosted)
        if identity is not None
        and (
            not app
            or ntpath.splitext(ntpath.basename(identity.image_path))[0].casefold()
            == app.casefold()
        )
    ]
    # Exactly one hosted app process, or the frame host itself (which can never
    # match an application identity, so callers refuse rather than guess).
    return candidates[0] if len(candidates) == 1 else owner


def _hosted_process_ids(host_pid: int, title: str) -> list[int]:
    if os.name != "nt":  # pragma: no cover - exercised on Windows only
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.EnumChildWindows.argtypes = (wintypes.HWND, callback_type, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    )
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)

    def owner_of(hwnd) -> int:
        value = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(value))
        return int(value.value)

    frames: list[int] = []

    def visit_top(hwnd, _):
        if owner_of(hwnd) == host_pid:
            buffer = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buffer, 512)
            if not title or buffer.value == title:
                frames.append(hwnd)
        return True

    user32.EnumWindows(callback_type(visit_top), 0)
    hosted: list[int] = []
    for frame in frames:

        def visit_child(hwnd, _):
            name = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, name, 256)
            if name.value == "Windows.UI.Core.CoreWindow":
                child_pid = owner_of(hwnd)
                if child_pid and child_pid != host_pid and child_pid not in hosted:
                    hosted.append(child_pid)
            return True

        user32.EnumChildWindows(frame, callback_type(visit_child), 0)
    return hosted


def _raw_process_identity(pid: int) -> ProcessIdentity | None:
    """Image path, creation time and AUMID of a live process; None if unknown."""

    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return None
    import ctypes  # pragma: no cover - exercised on Windows only
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # Explicit signatures: untyped HANDLE results are truncated to 32 bits.
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (
        ctypes.POINTER(wintypes.FILETIME),
    ) * 4
    if hasattr(kernel32, "GetApplicationUserModelId"):
        kernel32.GetApplicationUserModelId.restype = ctypes.c_long
        kernel32.GetApplicationUserModelId.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_uint32),
            wintypes.LPWSTR,
        )
    process_query_limited = 0x1000
    handle = kernel32.OpenProcess(process_query_limited, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
        created_value = (created.dwHighDateTime << 32) | created.dwLowDateTime
        aumid = ""
        length = ctypes.c_uint32(0)
        get_aumid = getattr(kernel32, "GetApplicationUserModelId", None)
        # ERROR_INSUFFICIENT_BUFFER (122) returns the required length.
        if (
            get_aumid is not None
            and get_aumid(handle, ctypes.byref(length), None) == 122
            and length.value
        ):
            aumid_buffer = ctypes.create_unicode_buffer(length.value)
            if get_aumid(handle, ctypes.byref(length), aumid_buffer) == 0:
                aumid = aumid_buffer.value
        return ProcessIdentity(pid, buffer.value, created_value, aumid)
    finally:
        kernel32.CloseHandle(handle)
