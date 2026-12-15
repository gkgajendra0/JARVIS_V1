"""Direct UI context expires and is only acquired from executed evidence."""

import json
from types import SimpleNamespace

import pytest

from jarvis.capabilities.models import CapabilityResult, CapabilityStatus
from jarvis.hands.app_catalog import InstalledApp
from jarvis.hands.entities import AppEntityResolver, EntityResolutionError
from jarvis.voice.interactive_ui import (
    INTERACTIVE_UI_ENV,
    InteractiveDesktopContext,
    direct_proposal,
    execute_interactive_ui,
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


class Catalog:
    def __init__(self):
        self.apps = (
            InstalledApp("Example", "example-id"),
            InstalledApp("Other App", "other-id"),
        )

    def entries(self):
        return self.apps

    def resolve(self, query):
        return next(app for app in self.apps if app.display_name == query)


def test_verified_context_rejects_changed_identity_and_other_app():
    resolver = AppEntityResolver(Catalog())
    kwargs = {"app_id": "example-id", "source_text": "Open Example"}
    result = resolver.resolve_verified_context(
        "Example", latest_user_text="Find Search", **kwargs
    )
    assert result.app_id == "example-id"
    with pytest.raises(EntityResolutionError, match="conflicts"):
        resolver.resolve_verified_context(
            "Example", latest_user_text="Inspect Other App", **kwargs
        )
    with pytest.raises(EntityResolutionError, match="identity changed"):
        resolver.resolve_verified_context(
            "Example",
            app_id="wrong-id",
            source_text="Open Example",
            latest_user_text="Inspect it",
        )


@pytest.mark.asyncio
async def test_direct_followups_use_verified_context_without_planner():
    context = InteractiveDesktopContext()
    opened = SimpleNamespace(
        ok=True,
        data={
            "app": {"display_name": "Example", "app_id": "example-id"},
            "verification_passed": True,
        },
    )
    context.remember_open(1, "Open Example", [("open_app", {}, opened)])
    window = {"hwnd": 123, "pid": 456}
    control = {"selector": "edit-1", "type": "Edit", "name": "Search"}
    calls = []

    def execute_operation(**kwargs):
        calls.append(kwargs)
        params = kwargs["parameters"]
        action = params["plan"][0]["action"]
        return CapabilityResult(
            status=CapabilityStatus.SUCCEEDED,
            capability_key="windows:desktop.control",
            operation="execute_windows_plan",
            data={
                "app": "Example",
                "interactive_ui": {
                    "action": action,
                    "window": window,
                    "controls": [control],
                },
                "verification_passed": True,
            },
        )

    orchestrator = SimpleNamespace(
        _app_resolver=AppEntityResolver(Catalog()),
        _runtime=SimpleNamespace(execute_operation=execute_operation),
        _result_payload=lambda result: {
            "ok": result.ok,
            "operation": result.operation,
            "status": result.status.value,
            "data": result.data,
        },
    )
    first = await execute_interactive_ui(
        orchestrator,
        context,
        session_id="test",
        generation=2,
        transcript="Find Search",
        proposal={
            "parameters": {"action": "search", "query": "Search"},
            "reference": "previous_target",
        },
        is_current=lambda: True,
    )
    assert first["ok"] is True
    assert first["interactive_ui"]["controls"] == [control]
    second = await execute_interactive_ui(
        orchestrator,
        context,
        session_id="test",
        generation=3,
        transcript="Focus Search",
        proposal={
            "parameters": {"action": "focus", "selector": "edit-1"},
            "reference": "previous_target",
        },
        is_current=lambda: True,
    )
    assert second["ok"] is True
    assert calls[1]["parameters"]["interactive_scope"] == {
        "window": window,
        "control": control,
    }
    assert len(calls) == 2
