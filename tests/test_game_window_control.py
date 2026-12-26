"""Closing/maximising "EA SPORTS FC™ 26" and its old name (owner PC, 26 Dec 2026)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar

import pytest

from jarvis.capabilities import windows_native
from jarvis.capabilities.windows_native import (
    CatalogAppLifecycleBackend,
    NativeWindowsError,
    PyWin32WindowBackend,
    WindowSnapshot,
)
from jarvis.computer.structured_windows import StructuredWindowsError
from jarvis.computer.window_identity import ProcessIdentity, identity_matches_app
from jarvis.hands.app_catalog import AppCatalogError, InstalledApp
from jarvis.hands.app_catalog import WindowsAppsFolderCatalog as Catalog
from jarvis.hands.entities import AppEntityResolver, EntityResolutionError

FC26 = InstalledApp("EA SPORTS FC™ 26", "ea.fc26")
FC25 = InstalledApp("EA SPORTS FC™ 25", "ea.fc25")
OTHERS = (
    InstalledApp("EA Error Reporter", "ea.err"),
    InstalledApp("Steam", "steam"),
)


def window(hwnd: int, title: str, process: str) -> WindowSnapshot:
    return WindowSnapshot(
        hwnd, title, process, (0, 0, 1, 1), True, False, False, hwnd == 1
    )


class Backend(PyWin32WindowBackend):
    def __init__(self, *windows: WindowSnapshot) -> None:
        self.windows = list(windows)

    def list_windows(self):
        return list(self.windows)

    def _app_id(self, app):
        return self.ids.get(app, "")

    ids: ClassVar[dict[str, str]] = {}

    def _modules(self):
        def post(hwnd, *_args):
            self.windows = [w for w in self.windows if w.hwnd != hwnd]

        con = SimpleNamespace(WM_CLOSE=16)
        return None, None, con, SimpleNamespace(PostMessage=post), None


def test_title_without_the_trademark_sign_is_closed_and_the_browser_tab_is_not():
    tab = window(1, "EA SPORTS FC 26 trailer - Brave", "brave.exe")
    backend = Backend(tab, window(2, "EA SPORTS FC 26", "FC26.exe"))

    assert backend.snapshot("EA SPORTS FC™ 26").hwnd == 2
    result = backend.close("EA SPORTS FC™ 26")

    assert result["closed"] is True
    assert result["requested_windows"] == 1
    assert backend.windows == [tab]


def test_a_tab_that_only_mentions_the_game_is_not_the_game():
    backend = Backend(window(1, "EA SPORTS FC 26 trailer - Brave", "brave.exe"))
    with pytest.raises(NativeWindowsError):
        backend.close("EA SPORTS FC™ 26")


@pytest.mark.parametrize("name", ["FIFA", "fifa 26", "FIFA game"])
def test_old_name_finds_the_installed_game(name):
    assert Catalog._resolve_in((*OTHERS, FC26), name) is FC26


def test_old_name_never_picks_another_edition_or_guesses_between_two():
    for entries, name in (
        ((*OTHERS, FC26), "FIFA 23"),
        ((*OTHERS, FC25, FC26), "FIFA"),
    ):
        with pytest.raises(AppCatalogError):
            Catalog._resolve_in(entries, name)


class FakeCatalog:
    def entries(self):
        return (*OTHERS, FC26)

    def resolve(self, query):
        return Catalog._resolve_in(self.entries(), query)


@pytest.mark.parametrize("query", ["FIFA", "EA SPORTS FC 26", "EA SPORTS FC™ 26"])
def test_close_fifa_is_grounded_in_the_owners_words(query):
    resolved = AppEntityResolver(FakeCatalog()).resolve(
        query, latest_user_text="close FIFA"
    )
    assert resolved.app_id == FC26.app_id


@pytest.mark.parametrize("spoken", ["close FIFA 23", "close it now"])
def test_other_words_do_not_authorise_the_game(spoken):
    with pytest.raises(EntityResolutionError):
        AppEntityResolver(FakeCatalog()).resolve(
            "EA SPORTS FC 26", latest_user_text=spoken
        )


# --- every app, not only this game -------------------------------------------


def owned(monkeypatch, paths: dict[int, str]) -> None:
    monkeypatch.setattr(
        windows_native,
        "process_identity",
        lambda pid, title="": ProcessIdentity(pid, paths[pid], 1),
    )


def test_the_process_decides_whatever_the_title_says(monkeypatch):
    app_id = r"C:\Apps\Player\player.exe"
    owned(monkeypatch, {1: r"C:\Brave\brave.exe", 2: app_id})
    tab = WindowSnapshot(
        1, "Player - Brave", "brave.exe", (0,) * 4, True, False, False, True, 1
    )
    real = WindowSnapshot(
        2, "Song 3", "player.exe", (0,) * 4, True, False, False, False, 2
    )
    backend = Backend(tab, real)
    backend.ids = {"Player": app_id}

    assert backend.snapshot("Player") is real
    assert backend.close("Player")["closed"] is True
    assert backend.windows == [tab]


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("Spotify - Web Player - Brave", "brave.exe"),
        ("Spotify - Google Chrome", "chrome.exe"),
        ("Spotify and 3 more pages - Personal - Microsoft\u200b Edge", "msedge.exe"),
    ],
)
def test_closing_an_app_never_closes_a_browser_that_mentions_it(title, process):
    backend = Backend(window(1, title, process))
    with pytest.raises(NativeWindowsError):
        backend.close("Spotify")
    assert len(backend.windows) == 1


def test_browsers_and_installed_web_apps_still_close():
    assert Backend(window(1, "News - Google Chrome", "chrome.exe")).close(
        "Google Chrome"
    )["closed"]
    assert Backend(window(1, "YouTube Music", "brave.exe")).close("YouTube Music")[
        "closed"
    ]


def test_a_shared_program_or_the_desktop_is_never_taken_as_the_app(monkeypatch):
    app_id = r"C:\Windows\explorer.exe"
    owned(monkeypatch, {1: app_id})
    desktop = WindowSnapshot(
        1, "Program Manager", "explorer.exe", (0,) * 4, True, False, False, True, 1
    )
    backend = Backend(desktop)
    backend.ids = {"File Explorer": app_id}
    for name in ("File Explorer", "explorer", "Program Manager"):
        with pytest.raises(NativeWindowsError):
            backend.close(name)


def test_steam_helper_window_is_unproven_but_neighbours_stay_other_apps():
    steam = r"C:\Steam\steam.exe"
    helper = ProcessIdentity(1, r"C:\Steam\bin\cef\steamwebhelper.exe", 1)
    neighbour = ProcessIdentity(1, r"C:\Steam\other.exe", 1)
    assert identity_matches_app(steam, helper) is None
    assert identity_matches_app(steam, neighbour) is False


class UI:
    def status(self, app, *, check=True):
        return SimpleNamespace(payload={"exit_code": 1})

    def wait_until_running(self, app, *, timeout_seconds):
        raise StructuredWindowsError("winapp could not attach")


class Launcher:
    launched = 0

    def launch(self, app):
        self.launched += 1


def lifecycle(windows, catalog):
    return CatalogAppLifecycleBackend(
        catalog, ui_factory=UI, window_backend_factory=lambda: windows
    )


def test_open_game_is_seen_and_not_started_twice(monkeypatch):
    game = window(1, "EA SPORTS FC 26", "FC26.exe")
    windows, catalog = Backend(), Launcher()
    windows.focus = lambda app: windows.snapshot(app)
    catalog.launch = lambda app: windows.windows.append(game)
    assert lifecycle(windows, catalog).open(FC26)["running"] is True

    again = Launcher()
    assert lifecycle(windows, again).open(FC26)["launched"] is False
    assert again.launched == 0


def test_the_question_names_the_app_it_has_in_mind():
    with pytest.raises(EntityResolutionError) as caught:
        AppEntityResolver(FakeCatalog()).resolve(
            "Steam", latest_user_text="close the game shop"
        )
    assert caught.value.suggestion == "Steam"
