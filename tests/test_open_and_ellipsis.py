"""Owner run 19 Dec: "close calculator and notepad" and a tray-hidden app."""

from __future__ import annotations

import types

import pytest

from jarvis.capabilities.windows_native import CatalogAppLifecycleBackend
from jarvis.hands.app_catalog import InstalledApp
from jarvis.voice.hands_proposals import bind, request_clauses


def _candidates(*pairs):
    return [(operation, {"app": app}, None) for operation, app in pairs]


@pytest.mark.parametrize(
    ("transcript", "pairs"),
    [
        (
            "close calculator and notepad",
            (("close_app", "Calculator"), ("close_app", "Notepad")),
        ),
        (
            "open notepad and calculator",
            (("open_app", "Notepad"), ("open_app", "Calculator")),
        ),
        (
            "Close calculator and notepad both.",
            (("close_app", "Calculator"), ("close_app", "Notepad")),
        ),
        (
            "close both calculator and notepad",
            (("close_app", "Calculator"), ("close_app", "Notepad")),
        ),
    ],
)
def test_a_bare_target_shares_the_previous_verb(transcript, pairs):
    clauses = request_clauses(transcript)
    order, _ = bind(_candidates(*pairs), clauses)
    assert order == [0, 1]


def test_the_shared_verb_never_changes_the_operation():
    # "notepad" may not become an open_app when the spoken verb was close.
    clauses = request_clauses("close calculator and notepad")
    order, _ = bind(
        _candidates(("close_app", "Calculator"), ("open_app", "Notepad")), clauses
    )
    assert order is None


def test_a_bare_target_with_no_previous_clause_is_not_guessed():
    clauses = request_clauses("notepad")
    order, _ = bind(_candidates(("close_app", "Notepad")), clauses)
    assert order is None


class _UI:
    def __init__(self, *, running: bool, windows: list):
        self.running = running
        self.windows = windows
        self.calls: list[str] = []

    def status(self, app, *, check=True):
        self.calls.append("status")
        return types.SimpleNamespace(payload={"exit_code": 0 if self.running else 1})

    def list_windows(self, app):
        self.calls.append("list_windows")
        return types.SimpleNamespace(payload={"exit_code": 0, "value": self.windows})

    def wait_until_running(self, app, *, timeout_seconds):
        self.calls.append("wait")
        return types.SimpleNamespace(payload={"exit_code": 0})


class _Catalog:
    def __init__(self):
        self.launched: list[str] = []

    def launch(self, app):
        self.launched.append(app.app_id)


APP = InstalledApp(display_name="WhatsApp", app_id="5319275A.WhatsAppDesktop_x!App")


@pytest.mark.parametrize(
    ("running", "windows", "launch"),
    [
        (True, [{"hwnd": 1, "title": "WhatsApp"}], False),  # open and visible
        (True, [], True),  # running in the tray: show it
        (False, [], True),  # not running: start it
    ],
)
def test_open_shows_a_running_app_that_has_no_window(running, windows, launch):
    ui = _UI(running=running, windows=windows)
    catalog = _Catalog()
    backend = CatalogAppLifecycleBackend(catalog, ui_factory=lambda: ui)
    result = backend.open(APP)
    assert result["launched"] is launch
    assert bool(catalog.launched) is launch


class _Windows:
    """Window appears on the second look, then comes to the front."""

    def __init__(self, appear_after: int = 1, comes_forward: bool = True):
        self.calls = 0
        self.appear_after = appear_after
        self.comes_forward = comes_forward

    def focus(self, app):
        from jarvis.capabilities.windows_native import NativeWindowsError

        self.calls += 1
        if self.calls <= self.appear_after:
            raise NativeWindowsError(f"no visible window matched application: {app}")
        return type("Snap", (), {"foreground": self.comes_forward})()


@pytest.mark.parametrize(
    ("running", "windows"),
    [(False, []), (True, [{"hwnd": 1, "title": "WhatsApp"}])],
)
def test_opened_app_is_brought_in_front_of_the_current_window(running, windows):
    # Owner PC, 23 Dec 2026: WhatsApp opened behind the Claude window.
    seen = _Windows()
    backend = CatalogAppLifecycleBackend(
        _Catalog(),
        ui_factory=lambda: _UI(running=running, windows=windows),
        window_backend_factory=lambda: seen,
    )
    result = backend.open(APP)
    assert result["foreground"] is True
    assert seen.calls == 2


def test_open_still_succeeds_when_windows_keeps_it_behind():
    seen = _Windows(appear_after=0, comes_forward=False)
    backend = CatalogAppLifecycleBackend(
        _Catalog(),
        ui_factory=lambda: _UI(running=False, windows=[]),
        window_backend_factory=lambda: seen,
    )
    result = backend.open(APP)
    assert result["launched"] is True
    assert result["foreground"] is False
