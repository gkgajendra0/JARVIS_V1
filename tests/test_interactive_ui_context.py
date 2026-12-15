"""Direct UI context expires and is only acquired from executed evidence."""

import json
from types import SimpleNamespace

import pytest

from jarvis.voice.interactive_ui import (
    INTERACTIVE_UI_ENV,
    InteractiveDesktopContext,
    direct_proposal,
)


def test_marker_is_opt_in_and_does_not_change_existing_proposals(monkeypatch):
    raw = json.dumps(
        [{"operation": "interactive_ui", "parameters": {"action": "inspect"}}]
    )
    monkeypatch.delenv(INTERACTIVE_UI_ENV, raising=False)
    assert direct_proposal(raw) is None
    monkeypatch.setenv(INTERACTIVE_UI_ENV, "1")
    assert direct_proposal(raw)["operation"] == "interactive_ui"
    assert direct_proposal('[{"operation":"open_app"}]') is None


def test_marker_rejects_multiple_actions(monkeypatch):
    monkeypatch.setenv(INTERACTIVE_UI_ENV, "1")
    with pytest.raises(ValueError):
        direct_proposal('[{"operation":"interactive_ui"},{"operation":"open_app"}]')


def test_context_requires_verified_open_and_expires():
    clock = [0.0]
    context = InteractiveDesktopContext(clock=lambda: clock[0])
    result = SimpleNamespace(
        ok=True,
        data={
            "app": {"display_name": "Example", "app_id": "app-id"},
            "verification_passed": True,
        },
    )
    context.remember_open(1, "Open Example", [("open_app", {}, result)])
    assert context.current(2).app_id == "app-id"
    assert context.current(4) is None
    clock[0] = 61.0
    assert context.current(2) is None
    result.data["verification_passed"] = False
    context.remember_open(2, "Open Example", [("open_app", {}, result)])
    assert context.current(3) is None
