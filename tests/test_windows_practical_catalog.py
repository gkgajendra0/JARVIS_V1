"""W2/W3: bounded AppsFolder enumeration cost with identity-verified launch."""

from __future__ import annotations

import pytest

from jarvis.hands.app_catalog import AppCatalogError, WindowsAppsFolderCatalog


class Item:
    def __init__(self, name: str, path: str, log: list[str]) -> None:
        self.Name = name
        self.Path = path
        self._log = log

    def InvokeVerb(self) -> None:
        self._log.append(f"invoke:{self.Name}")


class Items:
    def __init__(self, items, log) -> None:
        self._items = items
        self._log = log
        self.Count = len(items)

    def Item(self, index):
        return self._items[index]


class Folder:
    def __init__(self, shell) -> None:
        self._shell = shell

    def Items(self):
        self._shell.log.append("enumerate")
        return Items(list(self._shell.items), self._shell.log)

    def ParseName(self, name):
        self._shell.log.append("parse")
        if not self._shell.parse_supported:
            raise OSError("unsupported parsing name")
        return next((item for item in self._shell.items if item.Path == name), None)


class Shell:
    def __init__(self) -> None:
        self.log: list[str] = []
        self.parse_supported = True
        self.items = [
            Item("Calculator", "Microsoft.WindowsCalculator!App", self.log),
            Item("Notepad", "Microsoft.WindowsNotepad!App", self.log),
        ]

    def NameSpace(self, _):
        return Folder(self)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def catalog(shell, clock=None, **kwargs):
    return WindowsAppsFolderCatalog(
        dispatch=lambda _name: shell, clock=clock or Clock(), **kwargs
    )


def test_entries_are_enumerated_once_within_the_cache_lifetime():
    shell, clock = Shell(), Clock()
    apps = catalog(shell, clock)
    apps.entries()
    apps.resolve("Calculator")
    apps.entries()
    assert shell.log.count("enumerate") == 1
    clock.now += 61
    apps.entries()
    assert shell.log.count("enumerate") == 2


def test_cache_miss_refreshes_once_for_a_newly_installed_app():
    shell = Shell()
    apps = catalog(shell)
    apps.entries()
    shell.items.append(Item("Paint", "Microsoft.Paint!App", shell.log))
    assert apps.resolve("Paint").display_name == "Paint"
    assert shell.log.count("enumerate") == 2
    with pytest.raises(AppCatalogError):
        apps.resolve("Spotify")
    assert shell.log.count("enumerate") == 3  # exactly one refresh per miss


def test_launch_uses_direct_identity_lookup_and_still_verifies_it():
    shell = Shell()
    apps = catalog(shell)
    calculator = apps.resolve("Calculator")
    shell.log.clear()
    apps.launch(calculator)
    assert shell.log == ["parse", "invoke:Calculator"]


def test_launch_falls_back_to_live_enumeration_when_lookup_is_unsupported():
    shell = Shell()
    shell.parse_supported = False
    apps = catalog(shell)
    calculator = apps.resolve("Calculator")
    shell.log.clear()
    apps.launch(calculator)
    assert shell.log == ["parse", "enumerate", "invoke:Calculator"]


def test_launch_rejects_a_changed_identity_even_if_cached():
    shell = Shell()
    apps = catalog(shell)
    calculator = apps.resolve("Calculator")
    # The live item behind the same id now has a different name.
    shell.items[0] = Item("Totally Different", calculator.app_id, shell.log)
    with pytest.raises(AppCatalogError):
        apps.launch(calculator)
    assert not any(entry.startswith("invoke") for entry in shell.log)


def test_cache_can_be_disabled():
    shell = Shell()
    apps = catalog(shell, cache_seconds=0)
    apps.entries()
    apps.entries()
    assert shell.log.count("enumerate") == 2


def test_injected_dispatchers_do_not_share_a_cache():
    first, second = Shell(), Shell()
    catalog(first).entries()
    catalog(second).entries()
    assert first.log.count("enumerate") == 1 and second.log.count("enumerate") == 1
