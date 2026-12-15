"""Pinned winapp JSON shapes and scoped UI pre/postconditions."""

from types import SimpleNamespace

import pytest

from jarvis.computer.interactive_windows import (
    execute_scoped_ui,
    normalize_scope,
    scoped_controls,
)
from jarvis.computer.structured_windows import StructuredWindowsError

WINDOW = {"hwnd": 123, "pid": 456}
CONTROL = {"selector": "edit-1", "type": "Edit", "name": "Search"}
NODE = {**CONTROL, "isEnabled": True, "isOffscreen": False}


class FakeUI:
    def __init__(self):
        self.calls = []
        self.window = dict(WINDOW)
        self.nodes = [dict(NODE)]
        self.focused = dict(NODE)
        self.foreground = True

    @staticmethod
    def result(**payload):
        return SimpleNamespace(payload={"exit_code": 0, **payload})

    def list_windows(self, app):
        self.calls.append(("windows", app))
        return self.result(
            value=[
                {
                    "hwnd": self.window["hwnd"],
                    "processId": self.window["pid"],
                    "isForeground": self.foreground,
                }
            ]
        )

    def inspect(self, app, **kwargs):
        self.calls.append(("inspect", kwargs["window_handle"]))
        return self.result(
            windows=[{"hwnd": self.window["hwnd"], "elements": self.nodes}]
        )

    def get_value(self, app, selector, **kwargs):
        self.calls.append(("read", selector, kwargs["window_handle"]))
        return self.result(text="Exact text")

    def focus(self, app, selector, **kwargs):
        self.calls.append(("focus", selector, kwargs["window_handle"]))
        return self.result()

    def get_focused(self, app, **kwargs):
        self.calls.append(("focused", kwargs["window_handle"]))
        return self.result(hasFocus=True, element=self.focused)


def test_scoped_search_uses_local_tree_and_returns_real_selector():
    ui = FakeUI()
    result = execute_scoped_ui(
        ui, "Example", {"action": "search", "query": "Search"}, {}
    )
    assert result["verification_passed"] is True
    assert result["interactive_ui"]["controls"] == [CONTROL]
    assert ui.calls == [
        ("windows", "Example"),
        ("inspect", 123),
        ("windows", "Example"),
    ]


def test_scoped_focus_requires_matching_fresh_control_and_readback():
    ui = FakeUI()
    step = {"action": "focus", "selector": "edit-1"}
    scope = normalize_scope({"window": WINDOW, "control": CONTROL}, (step,))
    result = execute_scoped_ui(ui, "Example", step, scope)
    assert result["verification_passed"] is True
    assert ("focus", "edit-1", 123) in ui.calls
    assert ("focused", 123) in ui.calls


@pytest.mark.parametrize("change", ["window", "control", "foreground", "duplicate"])
def test_stale_or_ambiguous_evidence_never_focuses(change):
    ui = FakeUI()
    if change == "window":
        ui.window["pid"] = 999
    elif change == "control":
        ui.nodes[0]["name"] = "Different field"
    elif change == "foreground":
        ui.foreground = False
    else:
        ui.nodes.append(dict(NODE))
    with pytest.raises(StructuredWindowsError):
        execute_scoped_ui(
            ui,
            "Example",
            {"action": "focus", "selector": "edit-1"},
            {"window": WINDOW, "control": CONTROL},
        )
    assert not any(call[0] == "focus" for call in ui.calls)


def test_focus_acknowledgement_alone_is_not_verification():
    ui = FakeUI()
    ui.focused["selector"] = "other"
    with pytest.raises(StructuredWindowsError, match="could not be verified"):
        execute_scoped_ui(
            ui,
            "Example",
            {"action": "focus", "selector": "edit-1"},
            {"window": WINDOW, "control": CONTROL},
        )
    assert sum(call[0] == "focus" for call in ui.calls) == 1


def test_scope_refuses_content_mutation_and_multiple_steps():
    with pytest.raises(ValueError):
        normalize_scope({}, ({"action": "send_text", "text": "hi"},))
    with pytest.raises(ValueError):
        normalize_scope({}, ({"action": "inspect"}, {"action": "inspect"}))


def test_selectors_are_exact_and_not_ancestor_hints():
    node = {
        **NODE,
        "selector": "A" * 130 + " B",
        "invokableAncestor": {**NODE, "selector": "hint"},
    }
    result = scoped_controls({"windows": [{"hwnd": 123, "elements": [node]}]}, WINDOW)
    assert [item["selector"] for item in result] == ["A" * 130 + " B"]


def test_popup_window_is_not_silently_selected():
    with pytest.raises(StructuredWindowsError):
        scoped_controls(
            {"windows": [{"hwnd": 123, "elements": []}, {"hwnd": 789}]}, WINDOW
        )
