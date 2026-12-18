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
* anything else cannot be verified and is reported as ``None`` so callers
  refuse explicitly named-app mutations instead of guessing.

The process creation time (``GetProcessTimes``) is recorded with the image
path, so a restarted application with a reused PID is a different identity.
"""

from __future__ import annotations

import ntpath
import os
import re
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
    if not expected:
        return None
    return _normal_path(expected) == _normal_path(identity.image_path)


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


def process_identity(pid: int) -> ProcessIdentity | None:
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
