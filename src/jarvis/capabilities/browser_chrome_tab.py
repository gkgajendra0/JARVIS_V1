"""One exact native Chrome tab action, never a general desktop/browser bridge."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from jarvis.authority.types import ActionAttributes
from jarvis.capabilities.execution import PreparedCapability
from jarvis.capabilities.models import (
    CapabilityDescriptor,
    CapabilityKind,
    CapabilityRequest,
    CapabilityResult,
    CapabilityStatus,
)

# Whole-goal admission for this one operation. No model-provided selectors, URLs,
# keyboard events, page content, window handles or process IDs are accepted.
_TAB_COMMAND = re.compile(
    r"(?:(?:jarvis|please) )?"
    r"(?:open|add|create) (?:a |one )?new tab"
    r"(?: (?:in|on) (?:google )?chrome)?(?: please)?"
)


def is_chrome_tab_goal(text: str) -> bool:
    normalized = " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())
    return _TAB_COMMAND.fullmatch(normalized) is not None


@dataclass(frozen=True, slots=True)
class ChromeWindow:
    hwnd: int
    pid: int
    created_at: float


class ChromeTabError(RuntimeError):
    pass


class ChromeTabBackend:
    """Inspect and invoke only a native browser-chrome button on one foreground HWND.

    No content traversal or global input injection. The strict accessibility
    shape may be absent on some installed Chrome builds/locales; fail closed.
    """

    @staticmethod
    def foreground() -> ChromeWindow:
        import psutil
        import win32gui
        import win32process

        hwnd = int(win32gui.GetForegroundWindow())
        if (
            not hwnd
            or not win32gui.IsWindowVisible(hwnd)
            or win32gui.IsIconic(hwnd)
            or win32gui.GetClassName(hwnd) != "Chrome_WidgetWin_1"
        ):
            raise ChromeTabError(
                "foreground window is not an interactive Chrome window"
            )
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        process = psutil.Process(pid)
        if process.name().casefold() != "chrome.exe":
            raise ChromeTabError("foreground window is not Google Chrome")
        return ChromeWindow(hwnd, int(pid), float(process.create_time()))

    @staticmethod
    def _native_controls(automation, root, pid: int):
        # UIA control-view traversal, excluding documents and foreign processes.
        # Cap work and never expose node names or page text to the model.
        walker = automation.ControlViewWalker
        stack = [(root, False, False)]
        strips = []
        buttons = []
        count = 0
        visited = 0
        while stack:
            node, inside_strip, inside_region = stack.pop()
            visited += 1
            if visited > 400:
                raise ChromeTabError("Chrome accessibility tree exceeds safe bound")
            if (
                int(node.CurrentProcessId) != pid
                or int(node.CurrentControlType) == 50030  # Document
            ):
                continue
            name = str(node.CurrentClassName)
            role = int(node.CurrentControlType)
            if name in {"TabStrip", "TabStripImpl"} and role == 50018:
                strips.append(node)
                inside_strip = True
            if name == "TabStripRegionView":
                inside_region = True
            if inside_strip and role == 50019:
                count += 1
            if (
                (inside_strip or inside_region)
                and role == 50000
                and name in {"NewTabButton", "TabStripControlButton"}
                and str(node.CurrentName).strip().casefold() == "new tab"
                and bool(node.CurrentIsEnabled)
                and not bool(node.CurrentIsOffscreen)
            ):
                buttons.append(node)
            child = walker.GetFirstChildElement(node)
            while child:
                if len(stack) + visited >= 400:
                    raise ChromeTabError("Chrome accessibility tree exceeds safe bound")
                stack.append((child, inside_strip, inside_region))
                child = walker.GetNextSiblingElement(child)
        if len(strips) != 1 or count < 1 or len(buttons) != 1:
            raise ChromeTabError(
                "one native Chrome tab strip and new-tab button not verified"
            )
        return count, buttons[0]

    def open_tab(self, target: ChromeWindow) -> dict:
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
            if self.foreground() != target:
                raise ChromeTabError("Chrome foreground identity changed")
            root = automation.ElementFromHandle(target.hwnd)
            before, button = self._native_controls(automation, root, target.pid)
            if self.foreground() != target:
                raise ChromeTabError("Chrome foreground identity changed before invoke")
            pattern = button.GetCurrentPattern(10000).QueryInterface(
                library.IUIAutomationInvokePattern
            )
            # The pattern is bound to the identified native UIA element, not focus.
            pattern.Invoke()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if self.foreground() != target:
                    raise ChromeTabError(
                        "Chrome foreground identity changed after invoke"
                    )
                after, _ = self._native_controls(
                    automation, automation.ElementFromHandle(target.hwnd), target.pid
                )
                if after == before + 1:
                    return {"tab_count_before": before, "tab_count_after": after}
                if after != before:
                    break
                time.sleep(0.05)
            raise ChromeTabError("new tab was not verified; do not retry automatically")
        finally:
            pythoncom.CoUninitialize()


class ChromeTabExecutor:
    capability_key = "browser:chrome_tab"
    operations = ("open_chrome_tab",)

    def __init__(self, backend=None) -> None:
        # Injected backends support isolated tests only. The native implementation
        # is not qualified until blocking COM work has an enforceable deadline.
        self._execution_enabled = backend is not None
        self._backend = backend if backend is not None else ChromeTabBackend()
        self.descriptor = CapabilityDescriptor.create(
            capability_id="chrome_tab",
            source_id="browser",
            kind=CapabilityKind.NATIVE_API,
            name="Foreground Chrome blank tab",
            description="Open one blank tab in a verified foreground Chrome window.",
            operations=self.operations,
            metadata={"native_uia_only": True, "global_keyboard": False},
            execution_enabled=self._execution_enabled,
        )

    def prepare(self, request: CapabilityRequest) -> PreparedCapability:
        if not self._execution_enabled:
            raise ValueError("Native Chrome tab execution is not qualified")
        if request.operation != "open_chrome_tab" or request.parameters:
            raise ValueError("Chrome tab accepts no external parameters")
        try:
            target = self._backend.foreground()
        except Exception as exc:
            raise ValueError("foreground Chrome window unavailable") from exc
        identity = {
            "hwnd": target.hwnd,
            "pid": target.pid,
            "created_at": target.created_at,
        }
        return PreparedCapability(
            request=request,
            target={"domain": "browser.chrome_tab", **identity},
            parameters={},
            material_summary="Open one blank tab in the identified Chrome window",
            attributes=ActionAttributes(reversible_local_change=True),
            execution_payload=identity,
        )

    def execute(self, prepared: PreparedCapability) -> CapabilityResult:
        started = time.monotonic()
        data = {}
        reason = None
        try:
            if not self._execution_enabled:
                raise ChromeTabError("Native Chrome tab execution is not qualified")
            target = ChromeWindow(**prepared.execution_payload)
            if self._backend.foreground() != target:
                raise ChromeTabError("Chrome window changed after authorization")
            observed = self._backend.open_tab(target)
            before, after = observed["tab_count_before"], observed["tab_count_after"]
            if type(before) is not int or type(after) is not int or after != before + 1:
                raise ChromeTabError("Chrome tab count did not increase by exactly one")
            data = {
                "tab_count_before": before,
                "tab_count_after": after,
                "verification_passed": True,
            }
            status = CapabilityStatus.SUCCEEDED
        except Exception as exc:  # noqa: BLE001 - native boundary fails closed
            status = CapabilityStatus.FAILED
            reason = "Chrome tab action was not verified; do not retry automatically"
            if isinstance(exc, ChromeTabError):
                reason = str(exc)
        return CapabilityResult(
            status=status,
            capability_key=self.capability_key,
            operation=prepared.request.operation,
            data=data,
            reason=reason,
            elapsed_ms=(time.monotonic() - started) * 1000,
            provenance=("Windows UI Automation", "foreground Chrome identity"),
        )
