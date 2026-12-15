"""Window-scoped, bounded interactive UI observations and focus.

No generic content mutation, key injection, external send, or visual fallback.
The existing governed executor calls this after consuming its permit.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from jarvis.computer.structured_windows import StructuredWindowsError, WinAppCliBackend

MAX_CONTROLS = 60
MAX_WALK_NODES = 2000
MAX_CONTROL_CHARS = 300
_ACTIONS = frozenset({"inspect", "search", "get_value", "focus"})


def _positive_int(value: Any) -> bool:
    return type(value) is int and 0 < value < 2**64


def _window_identity(value: Any) -> dict[str, int]:
    if not isinstance(value, dict) or set(value) != {"hwnd", "pid"}:
        raise ValueError("invalid interactive window identity")
    if not all(_positive_int(item) for item in value.values()):
        raise ValueError("invalid interactive window identity")
    return dict(value)


def _control_identity(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"selector", "type", "name"}:
        raise ValueError("invalid interactive control identity")
    if not all(
        isinstance(item, str)
        and len(item) <= MAX_CONTROL_CHARS
        and not any(ord(ch) < 32 for ch in item)
        for item in value.values()
    ):
        raise ValueError("invalid interactive control identity")
    if (
        not value["selector"]
        or value["selector"] != value["selector"].strip()
        or not value["type"]
    ):
        raise ValueError("missing interactive selector or control type")
    return dict(value)


def normalize_scope(raw: Any, plan: tuple[dict[str, Any], ...]) -> dict[str, Any]:
    """Validate scope as part of the canonical permit-bound parameters."""
    if not isinstance(raw, dict) or set(raw) - {"window", "control"}:
        raise ValueError("invalid interactive UI scope")
    if len(plan) != 1 or plan[0]["action"] not in _ACTIONS:
        raise ValueError("interactive UI accepts one observation or focus operation")
    step = plan[0]
    scope: dict[str, Any] = {}
    if raw.get("window") is not None:
        scope["window"] = _window_identity(raw["window"])
    if step["action"] in {"get_value", "focus"}:
        if "window" not in scope:
            raise ValueError("interactive target requires a verified window")
        control = _control_identity(raw.get("control"))
        if control["selector"] != step.get("selector"):
            raise ValueError("interactive target does not match its selector")
        scope["control"] = control
    elif raw.get("control") is not None:
        raise ValueError("unexpected interactive control")
    if step["action"] == "inspect" and step.get("selector") is not None:
        raise ValueError("interactive inspection must observe the whole window")
    return scope


def _checked_payload(result: Any) -> dict[str, Any]:
    payload = result.payload
    if not isinstance(payload, dict) or payload.get("exit_code") != 0:
        raise StructuredWindowsError("interactive UI observation failed")
    return payload


def current_window(ui: WinAppCliBackend, app: str) -> dict[str, int]:
    # v0.7.1 list-windows JSON is an array; the adapter wraps it as "value".
    records = _checked_payload(ui.list_windows(app)).get("value")
    if not isinstance(records, list) or len(records) != 1:
        raise StructuredWindowsError("interactive UI requires exactly one app window")
    record = records[0]
    if not isinstance(record, dict) or record.get("isForeground") is not True:
        raise StructuredWindowsError(
            "the intended application is not in the foreground"
        )
    try:
        return _window_identity(
            {"hwnd": record.get("hwnd"), "pid": record.get("processId")}
        )
    except ValueError as exc:
        raise StructuredWindowsError("interactive window identity unavailable") from exc


def _node_identity(node: dict[str, Any]) -> dict[str, str] | None:
    try:
        return _control_identity(
            {
                "selector": node.get("selector"),
                "type": node.get("type"),
                "name": node.get("name") or "",
            }
        )
    except ValueError:
        return None


def scoped_controls(
    payload: dict[str, Any], window: dict[str, int]
) -> list[dict[str, str]]:
    """Keep exact selectors from the selected window's actual element tree.

    Never convert names/types to selectors, truncate selectors, or traverse
    flattened invokable-ancestor hints. Duplicate selectors are not actionable.
    Refuse a partial walk at the node limit rather than guessing uniqueness.
    """
    windows = payload.get("windows")
    if (
        not isinstance(windows, list)
        or len(windows) != 1
        or not isinstance(windows[0], dict)
        or windows[0].get("hwnd") != window["hwnd"]
    ):
        raise StructuredWindowsError("interactive UI window observation is ambiguous")
    roots = windows[0].get("elements")
    if not isinstance(roots, list):
        raise StructuredWindowsError("interactive UI elements are unavailable")
    pending = list(reversed(roots))
    seen: Counter[str] = Counter()
    candidates: list[dict[str, str]] = []
    walked = 0
    while pending:
        node = pending.pop()
        walked += 1
        if walked > MAX_WALK_NODES or not isinstance(node, dict):
            raise StructuredWindowsError(
                "interactive UI observation exceeds safe bounds"
            )
        selector = node.get("selector")
        if isinstance(selector, str):
            seen[selector] += 1
        control = _node_identity(node)
        if (
            control is not None
            and node.get("isEnabled") is True
            and node.get("isOffscreen") is not True
        ):
            candidates.append(control)
        children = node.get("children") or []
        if not isinstance(children, list):
            raise StructuredWindowsError("invalid interactive UI element tree")
        pending.extend(reversed(children))
    return [control for control in candidates if seen[control["selector"]] == 1][
        :MAX_CONTROLS
    ]


def execute_scoped_ui(
    ui: WinAppCliBackend,
    app: str,
    step: dict[str, Any],
    scope: dict[str, Any],
) -> dict[str, Any]:
    """Run one bounded direct action, with no AI calls or implicit replay."""
    window = current_window(ui, app)
    if "window" in scope and window != scope["window"]:
        raise StructuredWindowsError("the interactive window changed; inspect again")
    hwnd = window["hwnd"]
    snapshot = _checked_payload(
        ui.inspect(app, depth=8, interactive=False, window_handle=hwnd)
    )
    controls = scoped_controls(snapshot, window)
    action = step["action"]
    visible = controls
    value: str | None = None
    if action == "search":
        query = step["query"].casefold()
        visible = [
            item
            for item in controls
            if query in item["name"].casefold() or query in item["selector"].casefold()
        ]
    elif action in {"get_value", "focus"}:
        target = scope["control"]
        if target not in controls:
            raise StructuredWindowsError("the observed control changed; inspect again")
        if current_window(ui, app) != window:
            raise StructuredWindowsError("the interactive window changed before action")
        if action == "get_value":
            payload = _checked_payload(
                ui.get_value(app, target["selector"], window_handle=hwnd)
            )
            value = payload.get("text")
            if not isinstance(value, str):
                raise StructuredWindowsError("interactive UI readback is unavailable")
            if len(value) > 4000:
                raise StructuredWindowsError(
                    "interactive UI value exceeds readback limit"
                )
        else:
            _checked_payload(ui.focus(app, target["selector"], window_handle=hwnd))
            focused = _checked_payload(ui.get_focused(app, window_handle=hwnd))
            element = focused.get("element")
            if (
                focused.get("hasFocus") is not True
                or not isinstance(element, dict)
                or _node_identity(element) != target
            ):
                raise StructuredWindowsError("interactive focus could not be verified")
        visible = [target]
    if current_window(ui, app) != window:
        raise StructuredWindowsError("the interactive window changed during action")
    evidence: dict[str, Any] = {
        "action": action,
        "window": window,
        "controls": visible,
        "bounded": True,
    }
    if value is not None:
        evidence["value"] = value
    return {
        "app": app,
        "interactive_ui": evidence,
        "steps": [{"index": 1, "action": action, "elements": visible}],
        "verification_passed": True,
    }
