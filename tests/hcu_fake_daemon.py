"""A fake HCU daemon speaking the v1 records contract to the real HCU SDK.

Shapes follow ``computer-use/internal/core/records.go`` and the public error
codes at the pinned HCU revision: ``AX mode=apps`` returns ``windows``;
``observe`` returns ``app`` (with ``pid``), ``window``, ``elements``,
``snapshot_id`` and compact ``evidence``; ``find`` returns ``matches`` and
``page``; ``read`` returns per-ref ``read`` items; ``act`` returns
``input_emitted``/``completed``/``requested`` and replays a repeated
``request_id`` with ``replayed: true`` without new input. Errors are
``ok: false`` records with ``code``, ``message`` and ``input_emitted``.

This is a test double, not Windows: it proves the JARVIS side of the
contract, not HCU's real accessibility behaviour.
"""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field
from typing import Any

from jarvis.computer.window_identity import ProcessIdentity
from jarvis.third_party import hcu_sdk as hcu


@dataclass
class FakeWindow:
    ref: str
    app_ref: str
    app: str
    title: str
    pid: int
    image: str
    aumid: str = ""
    elements: list[dict[str, Any]] = field(default_factory=list)
    partial: bool = False
    # UWP: HCU reports the ApplicationFrameHost owner's PID, names the app.
    host_pid: int = 0


def el(ref, role, name="", value="", **extra):
    return {
        "ref": ref,
        "role": role,
        "name": name,
        "value": value,
        "states": extra.pop("states", {}),
        "actions": extra.pop("actions", ["click"]),
        **extra,
    }


def notepad() -> FakeWindow:
    return FakeWindow(
        "w1",
        "a1",
        "Notepad",
        "Untitled - Notepad",
        4242,
        r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad\Notepad.exe",
        "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
        [
            el("r2", "textbox", "Text editor", "", actions=["type", "set_value"]),
            el("r3", "menuitem", "File"),
            el("r4", "menuitem", "Edit"),
            el("r5", "button", "Settings"),
        ],
    )


def calculator() -> FakeWindow:
    names = [
        ("r11", "Clear"),
        ("r12", "Three"),
        ("r13", "Multiply by"),
        ("r14", "One"),
        ("r15", "Five"),
        ("r16", "Equals"),
    ]
    return FakeWindow(
        "w2",
        "a2",
        "CalculatorApp",
        "Calculator",
        5151,
        r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator\CalculatorApp.exe",
        "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
        [el("r10", "text", "Display is 0", actions=[])]
        + [el(ref, "button", name) for ref, name in names],
        partial=True,  # keyboard_focus_unsupported in the owner's evidence
        host_pid=900,  # ApplicationFrameHost.exe owns the frame (owner run)
    )


def chat() -> FakeWindow:
    return FakeWindow(
        "w3",
        "a3",
        "FictionalChat",
        "Fictional Chat",
        6161,
        r"C:\Apps\FictionalChat\chat.exe",
        "",
        [
            el("r20", "textbox", "Message", "", actions=["type", "set_value"]),
            el("r21", "button", "Send"),
        ],
    )


def lookalike() -> FakeWindow:
    # A browser tab titled like Notepad: same words, different process.
    return FakeWindow(
        "w4",
        "a4",
        "msedge",
        "Notepad tips - Fictional Browser",
        7171,
        r"C:\Program Files\Fictional\browser.exe",
        "FictionalBrowser",
        [el("r40", "textbox", "Address", "")],
    )


_CALC_DIGITS = {
    "Zero": "0",
    "One": "1",
    "Two": "2",
    "Three": "3",
    "Four": "4",
    "Five": "5",
}
_CALC_OPS = {"Multiply by": "*", "Plus": "+", "Minus": "-"}


class FakeHcuDaemon:
    """Callable transport ``(method, params) -> record`` plus inspection."""

    def __init__(self, *windows: FakeWindow, active: str = "w1") -> None:
        self.windows = {w.ref: w for w in windows}
        self.active = active
        self.instance = "inst-1"
        self.hello = {"instance_id": self.instance}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.inputs: list[dict[str, Any]] = []
        self.replays: dict[str, dict[str, Any]] = {}
        self.stale_next: set[str] = set()
        self.transport_drop_after_input = False
        self.calc_expr = ""
        self._ref_ids = itertools.count(100)
        self._snapshots = itertools.count(1)
        self.closed = False

    # -- helpers -----------------------------------------------------------

    def _window_of(self, ref: str) -> FakeWindow | None:
        for window in self.windows.values():
            if any(e["ref"] == ref for e in window.elements):
                return window
        return None

    def _element(self, ref: str) -> dict[str, Any] | None:
        window = self._window_of(ref)
        if window is None:
            return None
        return next(e for e in window.elements if e["ref"] == ref)

    def identity(self, pid: int, *, title: str = "", app: str = ""):
        """Like window_identity.process_identity: a frame host resolves to
        the hosted app whose frame has this title."""

        for window in self.windows.values():
            if window.host_pid and window.host_pid == pid:
                if window.title == title and window.app == app:
                    return ProcessIdentity(
                        window.pid, window.image, 1000 + window.pid, window.aumid
                    )
                return ProcessIdentity(pid, r"C:\Windows\ApplicationFrameHost.exe", 1)
            if window.pid == pid:
                return ProcessIdentity(pid, window.image, 1000 + pid, window.aumid)
        return None

    @staticmethod
    def _record_element(element: dict[str, Any]) -> dict[str, Any]:
        shown = copy.deepcopy(element)
        if shown.pop("text_only", False):
            shown["value"] = ""  # TextPattern-only document
        # HCU records collapse whitespace in names and values.
        shown["value"] = " ".join(str(shown["value"]).split())
        shown["name"] = " ".join(str(shown["name"]).split())
        return shown

    def rebuild(self, ref: str) -> str:
        """The app replaced a control: same control, new identity/ref."""

        element = self._element(ref)
        new = f"r{next(self._ref_ids)}"
        element["ref"] = new
        return new

    def restart_engine(self) -> None:
        self.instance = f"inst-{next(self._ref_ids)}"
        self.hello = {"instance_id": self.instance}
        for window in self.windows.values():
            for element in window.elements:
                self.rebuild(element["ref"])

    @staticmethod
    def _error(code, message, *, emitted=False, completed=0, requested=1, **ev):
        return {
            "ok": False,
            "tool": "AX",
            "code": code,
            "message": message,
            "input_emitted": emitted,
            "completed": completed,
            "requested": requested,
            **({"evidence": ev} if ev else {}),
        }

    # -- transport ---------------------------------------------------------

    def close(self) -> None:
        self.closed = True

    def __call__(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "call", method
        assert params["format"] == "records"
        if params["tool"] == "GUI":
            return self._gui(params)
        assert params["tool"] == "AX"
        args = params["args"]
        self.calls.append((args["mode"], copy.deepcopy(args)))
        mode = args["mode"]
        if mode == "apps":
            return {
                "ok": True,
                "tool": "AX",
                "mode": "apps",
                "windows": [
                    {
                        "ref": w.ref,
                        "title": w.title,
                        "app": w.app,
                        "app_ref": w.app_ref,
                        "active": w.ref == self.active,
                    }
                    for w in self.windows.values()
                ],
            }
        if mode == "observe" and "read_text" in args:
            element = self._element(args["root"])
            if element is None:
                return self._error("stale_ref", "ref is not live")
            return {
                "ok": True,
                "tool": "AX",
                "mode": "observe",
                "evidence": {"text_page": {"text": element["value"], "complete": True}},
            }
        if mode == "observe":
            window = self.windows.get(args.get("window_ref", ""))
            if window is None:
                return self._error("stale_ref", "window ref is not live")
            return {
                "ok": True,
                "tool": "AX",
                "mode": "observe",
                "snapshot_id": f"s{next(self._snapshots)}",
                "app": {
                    "ref": window.app_ref,
                    "name": window.app,
                    "pid": window.host_pid or window.pid,
                },
                "window": {
                    "ref": window.ref,
                    "title": window.title,
                    "active": window.ref == self.active,
                },
                "elements": [self._record_element(e) for e in window.elements],
                "evidence": {"coverage": "partial" if window.partial else "complete"},
            }
        if mode == "find":
            window = self.windows[args["window_ref"]]
            query = args["query"]
            needle = query.get("name_contains") or query.get("text_contains") or ""
            matches = [
                self._record_element(e)
                for e in window.elements
                if needle.casefold() in (e["name"] + " " + e["value"]).casefold()
                and (not query.get("role") or e["role"] == query["role"])
            ]
            return {
                "ok": True,
                "tool": "AX",
                "mode": "find",
                "matches": matches[: args.get("limit", 20)],
                "page": {"total": len(matches)},
                "evidence": {"coverage": "partial" if window.partial else "complete"},
            }
        if mode == "read":
            out = []
            for ref in args["refs"]:
                element = self._element(ref)
                if element is None:
                    out.append({"ref": ref, "ok": False, "code": "stale_ref"})
                else:
                    shown = self._record_element(element)
                    out.append({"ref": ref, "ok": True, "element": shown})
            return {"ok": True, "tool": "AX", "mode": "read", "read": out}
        if mode == "act":
            return self._act(args, params.get("request_id"))
        raise AssertionError(f"unexpected mode {mode}")

    def _act(self, args, request_id):
        assert len(args["actions"]) == 1, "JARVIS sends one input step per call"
        assert args.get("observe") == "none"
        if request_id and request_id in self.replays:
            return {**self.replays[request_id], "replayed": True}
        action = args["actions"][0]
        kind = action["type"]
        if kind == "wait":
            window = self.windows[args["window_ref"]]
            present = any(
                action["text"].casefold() in (e["name"] + e["value"]).casefold()
                for e in window.elements
            )
            if not present:
                return self._error("wait_timeout", "text did not appear")
            return {"ok": True, "tool": "AX", "mode": "act", "input_emitted": False}
        ref = action.get("ref", "")
        if ref and ref in self.stale_next:
            self.stale_next.discard(ref)
            self.rebuild(ref)
            return self._error(
                "stale_ref", f'short AX ref "{ref}" is superseded', emitted=False
            )
        if kind == "activate":
            self.active = ref
        elif ref and self._element(ref) is None:
            return self._error("stale_ref", "ref is not live", emitted=False)
        else:
            self._apply(kind, action)
        self.inputs.append(copy.deepcopy(action))
        if self.transport_drop_after_input:
            self.transport_drop_after_input = False
            raise hcu.TransportClosed("socket reset after input")
        record = {
            "ok": True,
            "tool": "AX",
            "mode": "act",
            "input_emitted": True,
            "completed": 1,
            "requested": 1,
            "timing_ms": {"total": 42},
        }
        if request_id:
            self.replays[request_id] = record
        return record

    def _apply(self, kind, action):
        element = self._element(action.get("ref", "")) if action.get("ref") else None
        window = self._window_of(action["ref"]) if element else None
        if window is not None:
            self.active = window.ref
        if kind == "select" and element is not None:
            self.selection = (element["ref"], action["text"])
        elif kind == "type" and element is not None:
            selection = getattr(self, "selection", None)
            if selection and selection[0] == element["ref"]:
                # Typing over a selection replaces the selected text.
                element["value"] = element["value"].replace(
                    selection[1], action["text"], 1
                )
                self.selection = None
            else:
                element["value"] += action["text"]
        elif kind == "set_value" and element is not None:
            element["value"] = action["value"]
            self.selection = None
        elif kind == "click" and element is not None and window.app == "CalculatorApp":
            self._calculator(window, element["name"])
        elif (
            kind == "keypress"
            and action.get("keys") == ["ENTER"]
            and self.active in self.windows
        ):
            # A chat sends with Enter: the message box empties and the message
            # appears in the conversation (like a real chat app).
            chat = self.windows[self.active]
            for box in chat.elements:
                if (
                    box["role"] == "textbox"
                    and box["name"] == "Message"
                    and box["value"]
                ):
                    chat.elements.append(
                        el(f"r{900 + len(chat.elements)}", "listitem", box["value"], "")
                    )
                    box["value"] = ""

    def _calculator(self, window, name):
        display = window.elements[0]
        if name == "Clear":
            self.calc_expr = ""
            shown = "0"
        elif name in _CALC_DIGITS:
            self.calc_expr += _CALC_DIGITS[name]
            shown = self.calc_expr.split("*")[-1]
        elif name in _CALC_OPS:
            self.calc_expr += _CALC_OPS[name]
            shown = display["name"].removeprefix("Display is ")
        elif name == "Equals":
            a, op, b = self.calc_expr.partition("*")
            shown = str(int(a) * int(b)) if op and a and b else (a or "0")
            self.calc_expr = shown
        else:
            return
        display["name"] = f"Display is {shown}"

    # -- GUI (pictures and pointer input) ------------------------------------

    screen_size = (1366, 572)
    picture_path = ""

    def _gui(self, params: dict[str, Any]) -> dict[str, Any]:
        actions = params["args"]["actions"]
        self.calls.append(("gui:" + actions[0]["type"], copy.deepcopy(params["args"])))
        kind = actions[0]["type"]
        if kind == "screenshot":
            width, height = self.screen_size
            return {
                "ok": True,
                "tool": "GUI",
                "screen": {
                    "width": width,
                    "height": height,
                    "coordinate_space": "image_pixels",
                    "image": self.picture_path,
                },
                "input_emitted": False,
            }
        if kind == "zoom":
            x0, y0, x1, y1 = actions[0]["region"]
            scale = 2.0
            return {
                "ok": True,
                "tool": "GUI",
                "images": [self.picture_path],
                "evidence": {
                    "zoom": {
                        "region": [x0, y0, x1, y1],
                        "width": int((x1 - x0) * scale),
                        "height": int((y1 - y0) * scale),
                        "scale_x": scale,
                        "scale_y": scale,
                    }
                },
                "input_emitted": False,
            }
        request_id = params.get("request_id")
        if request_id and request_id in self.replays:
            return {**self.replays[request_id], "replayed": True}
        for action in actions:
            self.inputs.append(
                {
                    "gui": action["type"],
                    "x": action["x"],
                    "y": action["y"],
                    **({"button": action["button"]} if "button" in action else {}),
                }
            )
        window = self.windows.get(self.active)
        if window is not None and not any(
            e["name"] == "Save as" for e in window.elements
        ):
            # A pointer click opened a menu (the File menu, in the fixture).
            window.elements.append(el(f"r{next(self._ref_ids)}", "menuitem", "Save as"))
        record = {"ok": True, "tool": "GUI", "input_emitted": True}
        if request_id:
            self.replays[request_id] = record
        return record

    def input_count(self) -> int:
        return len(self.inputs)
