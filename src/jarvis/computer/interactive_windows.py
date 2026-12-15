"""Window-scoped, bounded interactive UI observations and focus.

No generic content mutation, key injection, external send, or visual fallback.
The existing governed executor calls this after consuming its permit.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from jarvis.computer.structured_windows import StructuredWindowsError, WinAppCliBackend
from jarvis.computer.ui_elements import NO_EFFECT_ERROR_CODES

# Controls REPORTED for one inspection. Matching never uses a truncated list.
MAX_CONTROLS = 60
MAX_SEARCH_RESULTS = 25
MAX_WALK_NODES = 2000
MAX_CONTROL_CHARS = 300
_ACTIONS = frozenset({"inspect", "search", "get_value", "focus"})


class InteractiveNoEffect(StructuredWindowsError):
    """Refused or failed before any UI-changing command could have had an effect."""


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


def current_window(
    ui: WinAppCliBackend, app: str, *, after_change: bool = False
) -> dict[str, int]:
    """The app's single FOREGROUND window: the one the owner is looking at.

    v0.7.1 ``list-windows --json`` is an array (the adapter wraps it as
    ``value``) of every visible top-level window of the matched processes, each
    with ``hwnd``, ``processId`` and ``isForeground``. Several windows (another
    document, an owned dialog) are normal; exactly one may be in the foreground.
    """
    error = StructuredWindowsError if after_change else InteractiveNoEffect
    try:
        records = _checked_payload(ui.list_windows(app)).get("value")
    except StructuredWindowsError as exc:
        raise error(str(exc), code=exc.code) from exc
    if not isinstance(records, list) or not records:
        raise error("the intended application has no open window")
    foreground = [
        item
        for item in records
        if isinstance(item, dict) and item.get("isForeground") is True
    ]
    if len(foreground) != 1:
        raise error("the intended application is not in the foreground")
    record = foreground[0]
    try:
        return _window_identity(
            {"hwnd": record.get("hwnd"), "pid": record.get("processId")}
        )
    except ValueError as exc:
        raise error("interactive window identity unavailable") from exc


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


def _actionable(node: dict[str, Any]) -> dict[str, str] | None:
    control = _node_identity(node)
    if (
        control is None
        or node.get("isEnabled") is not True
        or node.get("isOffscreen") is not False
    ):
        return None
    return control


def scoped_controls(
    payload: dict[str, Any], window: dict[str, int]
) -> list[dict[str, str]]:
    """Every exact, unique, actionable selector in the selected window's tree.

    Never convert names/types to selectors, truncate selectors, or traverse
    flattened invokable-ancestor hints. Duplicate selectors are not actionable.
    Refuse a partial walk at the node limit rather than guessing uniqueness.
    The result is complete: callers truncate only what they report.
    """
    windows = payload.get("windows")
    if (
        not isinstance(windows, list)
        or len(windows) != 1
        or not isinstance(windows[0], dict)
        or windows[0].get("hwnd") != window["hwnd"]
    ):
        raise InteractiveNoEffect("interactive UI window observation is ambiguous")
    roots = windows[0].get("elements")
    if not isinstance(roots, list):
        raise InteractiveNoEffect("interactive UI elements are unavailable")
    pending = list(reversed(roots))
    seen: Counter[str] = Counter()
    candidates: list[dict[str, str]] = []
    walked = 0
    while pending:
        node = pending.pop()
        walked += 1
        if walked > MAX_WALK_NODES or not isinstance(node, dict):
            raise InteractiveNoEffect("interactive UI observation exceeds safe bounds")
        selector = node.get("selector")
        if isinstance(selector, str):
            seen[selector] += 1
        control = _actionable(node)
        if control is not None:
            candidates.append(control)
        children = node.get("children") or []
        if not isinstance(children, list):
            raise InteractiveNoEffect("invalid interactive UI element tree")
        pending.extend(reversed(children))
    return [control for control in candidates if seen[control["selector"]] == 1]


def _search_window(
    ui: WinAppCliBackend, app: str, hwnd: int, query: str, limit: int
) -> tuple[list[dict[str, str]], bool]:
    """winapp's own search of the whole window tree (v0.7.1 ``ui search -w``).

    Complete regardless of depth, exact for a slug (zero or one element) and
    exact-AutomationId-first otherwise. Exit code 1 with ``matchCount`` 0 means
    no match; any other failure is an error. Read-only.
    """
    try:
        payload = ui.search(app, query, max_results=limit, window_handle=hwnd).payload
    except (StructuredWindowsError, ValueError) as exc:
        raise InteractiveNoEffect(f"interactive UI search failed: {exc}") from exc
    matches = payload.get("matches")
    code = payload.get("exit_code")
    if (
        not isinstance(matches, list)
        or code not in {0, 1}
        or (code == 1 and (matches or payload.get("matchCount") != 0))
    ):
        raise InteractiveNoEffect("interactive UI search failed")
    seen = Counter(
        item.get("selector")
        for item in matches
        if isinstance(item, dict) and isinstance(item.get("selector"), str)
    )
    found = [
        control
        for item in matches
        if isinstance(item, dict)
        for control in [_actionable(item)]
        if control is not None and seen[control["selector"]] == 1
    ]
    return found, payload.get("hasMore") is True


def execute_scoped_ui(
    ui: WinAppCliBackend,
    app: str,
    step: dict[str, Any],
    scope: dict[str, Any],
) -> dict[str, Any]:
    """Run one bounded direct action, with no AI calls or implicit replay.

    Every failure before ``ui focus`` runs raises :class:`InteractiveNoEffect`.
    """
    window = current_window(ui, app)
    if "window" in scope and window != scope["window"]:
        raise InteractiveNoEffect("the interactive window changed; inspect again")
    hwnd = window["hwnd"]
    action = step["action"]
    value: str | None = None
    truncated = False
    if action == "inspect":
        try:
            snapshot = _checked_payload(
                ui.inspect(app, depth=8, interactive=False, window_handle=hwnd)
            )
        except StructuredWindowsError as exc:
            if exc.code == "output_limit":
                raise InteractiveNoEffect(
                    "this window is too large to list completely; ask me to find "
                    "a specific element instead"
                ) from exc
            raise InteractiveNoEffect(str(exc), code=exc.code) from exc
        controls = scoped_controls(snapshot, window)
        truncated = len(controls) > MAX_CONTROLS
        visible = controls[:MAX_CONTROLS]
    elif action == "search":
        visible, truncated = _search_window(
            ui, app, hwnd, step["query"], MAX_SEARCH_RESULTS
        )
    else:
        target = scope["control"]
        # Fresh, exact revalidation of this one selector in this window.
        current, _ = _search_window(ui, app, hwnd, target["selector"], 2)
        if current != [target]:
            raise InteractiveNoEffect("the observed control changed; inspect again")
        if action == "get_value":
            try:
                payload = _checked_payload(
                    ui.get_value(app, target["selector"], window_handle=hwnd)
                )
            except StructuredWindowsError as exc:
                raise InteractiveNoEffect(str(exc), code=exc.code) from exc
            value = payload.get("text")
            if not isinstance(value, str):
                raise InteractiveNoEffect("interactive UI readback is unavailable")
            if len(value) > 4000:
                raise InteractiveNoEffect("interactive UI value exceeds readback limit")
        else:
            try:
                _checked_payload(ui.focus(app, target["selector"], window_handle=hwnd))
            except StructuredWindowsError as exc:
                if exc.code in NO_EFFECT_ERROR_CODES:
                    raise InteractiveNoEffect(str(exc), code=exc.code) from exc
                raise
            focused = _checked_payload(ui.get_focused(app, window_handle=hwnd))
            element = focused.get("element")
            if (
                focused.get("hasFocus") is not True
                or not isinstance(element, dict)
                or _node_identity(element) != target
            ):
                raise StructuredWindowsError("interactive focus could not be verified")
        visible = [target]
    if current_window(ui, app, after_change=action == "focus") != window:
        error = StructuredWindowsError if action == "focus" else InteractiveNoEffect
        raise error("the interactive window changed during action")
    evidence: dict[str, Any] = {
        "action": action,
        "window": window,
        "controls": visible,
        "bounded": True,
        "truncated": truncated,
    }
    if value is not None:
        evidence["value"] = value
    return {
        "app": app,
        "interactive_ui": evidence,
        "steps": [{"index": 1, "action": action, "elements": visible}],
        "verification_passed": True,
    }
