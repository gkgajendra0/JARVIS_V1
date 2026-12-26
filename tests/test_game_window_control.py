"""Closing/maximising "EA SPORTS FC™ 26" and its old name (owner PC, 26 Dec 2026)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jarvis.capabilities.windows_native import (
    NativeWindowsError,
    PyWin32WindowBackend,
    WindowSnapshot,
)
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
