"""Generic installed-application discovery for JARVIS Hands on Windows."""

from __future__ import annotations

import logging
import platform
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

_APPS_FOLDER = "shell:::{4234d49b-0245-4df3-b780-3893943456e1}"
_MAX_APP_NAME = 160
_MAX_CATALOG_ITEMS = 2_000
# A Shell AppsFolder enumeration costs about a second on the acceptance PC and one
# voice "close it" previously enumerated three times. Names are cached briefly for
# grounding/resolution only; a miss refreshes once, and launch re-verifies identity
# against the live Shell item.
_ENTRY_CACHE_SECONDS = 60.0
# 12 Dec acceptance: an expired cache cost 639-661 ms on the request path
# ("Close Notepad", "Calculator kholo"). Serve names up to 10 min old while
# refreshing in the background.
_ENTRY_STALE_SECONDS = 600.0

LOGGER = logging.getLogger(__name__)
_RESERVED_HIGH_RISK_APPS = {
    "cmd",
    "command prompt",
    "powershell",
    "powershell ise",
    "registry editor",
    "regedit",
    "terminal",
    "windows powershell",
    "windows terminal",
    "windows terminal preview",
}
_RESERVED_HIGH_RISK_PREFIXES = (
    "powershell ",
    "windows powershell ",
    "windows terminal ",
)


class AppCatalogError(RuntimeError):
    """Raised when the bounded installed-app catalogue cannot resolve a target."""


class _AppNotFound(AppCatalogError):
    """No catalogue entry matched (as opposed to an ambiguous match)."""


class _EntryCache:
    """Shared names cache with refresh coalescing (single flight)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: tuple | None = None
        self._at = 0.0
        self._refreshing: threading.Event | None = None

    def get(self, now: float, ttl: float):
        with self._lock:
            if self._entries is not None and 0 <= now - self._at <= ttl:
                return self._entries
            return None

    def get_with_age(self, now: float):
        with self._lock:
            if self._entries is None:
                return None, None
            return self._entries, now - self._at

    def put(self, entries: tuple, now: float) -> None:
        with self._lock:
            self._entries = entries
            self._at = now

    def clear(self) -> None:
        with self._lock:
            self._entries = None

    def begin_refresh(self) -> tuple[bool, threading.Event]:
        """(owner, event): only the owner enumerates; others wait on ``event``."""

        with self._lock:
            if self._refreshing is not None:
                return False, self._refreshing
            self._refreshing = threading.Event()
            return True, self._refreshing

    def end_refresh(self) -> None:
        with self._lock:
            event, self._refreshing = self._refreshing, None
        if event is not None:
            event.set()


# Shared by the grounding resolver and the lifecycle executor in one process.
_SHARED_ENTRY_CACHE = _EntryCache()


@dataclass(frozen=True, slots=True)
class InstalledApp:
    """One Windows Start/AppsFolder application identity."""

    display_name: str
    app_id: str
    source: str = "windows_apps_folder"

    @property
    def ui_target(self) -> str:
        """Human-readable target suitable for winapp fuzzy app matching."""

        return self.display_name

    def payload(self) -> dict[str, str]:
        return {
            "display_name": self.display_name,
            "app_id": self.app_id,
            "source": self.source,
            "ui_target": self.ui_target,
        }


class AppCatalog(Protocol):
    def entries(self) -> tuple[InstalledApp, ...]: ...

    def resolve(self, query: str) -> InstalledApp: ...

    def launch(self, app: InstalledApp) -> None: ...


def _normalized(value: object) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(value).casefold()).split())


_KIND_WORDS = frozenset(
    {
        "app",
        "apps",
        "application",
        "browser",
        "program",
        "software",
        "window",
        "ऐप",
        "एप",
        "एप्लीकेशन",
        "ब्राउज़र",
        "ब्राउजर",
    }
)


def without_kind_words(value: object) -> str:
    """ "brave browser" -> "brave": generic words people add after an app name.

    Only trailing kind words are removed, and never the last remaining word,
    so a display name that itself ends in one ("Tor Browser") still matches
    exactly before this fallback is consulted.
    """

    tokens = _normalized(value).split()
    if tokens and tokens[0] == "the" and len(tokens) > 1:
        tokens = tokens[1:]
    while len(tokens) > 1 and tokens[-1] in _KIND_WORDS:
        tokens.pop()
    return " ".join(tokens)


# A product renamed by its maker that people still call by the old name: spoken
# word -> how the installed name now starts (owner PC, 26 Dec 2026: "close FIFA").
_RENAMED_PRODUCTS = {"fifa": "ea sports fc"}


def renamed_product_named(text: object, display_name: object) -> bool:
    """Whether ``text`` names this app by the name its product used to have.

    A spoken edition must be this one: "FIFA 23" never means FC 26.
    """

    spoken = _normalized(text).split()
    name = _normalized(display_name)
    for old, current in _RENAMED_PRODUCTS.items():
        if old not in spoken or not name.startswith(f"{current} "):
            continue
        after = spoken[spoken.index(old) + 1 :][:1]
        if after and after[0].isdigit() and after[0] not in name.split():
            continue
        return True
    return False


def validate_app_name(value: object) -> str:
    """Validate a user-facing app name without turning it into executable authority."""

    app = " ".join(str(value).split())
    if not app or len(app) > _MAX_APP_NAME:
        raise ValueError("application name must be a non-empty bounded string")
    normalized = _normalized(app)
    if normalized in _RESERVED_HIGH_RISK_APPS or any(
        normalized.startswith(prefix) for prefix in _RESERVED_HIGH_RISK_PREFIXES
    ):
        raise ValueError(
            "application belongs to a reserved shell/admin domain and requires a "
            "separate higher-risk capability"
        )
    return app


def _bounded_query(value: object) -> str:
    return validate_app_name(value)


def _score(query: str, app: InstalledApp) -> int:
    needle = _normalized(query)
    name = _normalized(app.display_name)
    if not needle or not name:
        return -1
    if name == needle:
        return 1_000
    if name.startswith(f"{needle} ") or needle.startswith(f"{name} "):
        return 850
    query_tokens = tuple(needle.split())
    name_tokens = set(name.split())
    if query_tokens and all(token in name_tokens for token in query_tokens):
        return 700
    if needle in name:
        return 600
    return -1


class WindowsAppsFolderCatalog:
    """Discover and launch Start-menu apps through the Windows Shell AppsFolder.

    The model never supplies an executable, path, shell command, verb, or arguments.
    JARVIS resolves a user-facing app name against Windows-owned Shell items, then
    invokes only that resolved item's default verb.
    """

    def __init__(
        self,
        *,
        dispatch: Callable[[str], Any] | None = None,
        cache_seconds: float = _ENTRY_CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        stale_seconds: float = _ENTRY_STALE_SECONDS,
        background_refresh: bool = True,
    ) -> None:
        if not 0 <= cache_seconds <= 300:
            raise ValueError("catalogue cache lifetime must be between 0 and 300 s")
        self._dispatch = dispatch
        self._cache_seconds = float(cache_seconds)
        self._clock = clock
        # Injected dispatchers (tests/diagnostics) never share the process cache.
        self._cache = _SHARED_ENTRY_CACHE if dispatch is None else _EntryCache()
        # Names older than the fresh lifetime but younger than this are served
        # while a background refresh runs; older names force a synchronous refresh,
        # so an uninstalled app's identity is never retained indefinitely.
        self._stale_seconds = max(self._cache_seconds, stale_seconds)
        self._background_refresh = background_refresh

    def _shell(self):
        if platform.system() != "Windows" and self._dispatch is None:
            raise AppCatalogError("Windows installed-app discovery requires Windows")
        if self._dispatch is not None:
            return self._dispatch("Shell.Application")
        try:
            from win32com.client import Dispatch
        except ImportError as exc:
            raise AppCatalogError(
                "installed-app discovery requires the jarvis[windows-hands] extra"
            ) from exc
        return Dispatch("Shell.Application")

    def _folder(self):
        shell = self._shell()
        folder = shell.NameSpace(_APPS_FOLDER)
        if folder is None:
            raise AppCatalogError("Windows AppsFolder is unavailable")
        return folder

    @staticmethod
    def _collection_items(collection: Any) -> tuple[Any, ...]:
        count = int(getattr(collection, "Count", 0) or 0)
        if count < 0 or count > _MAX_CATALOG_ITEMS:
            raise AppCatalogError("Windows AppsFolder returned an invalid item count")
        return tuple(collection.Item(index) for index in range(count))

    def entries(self) -> tuple[InstalledApp, ...]:
        return self._entries_with_freshness()[0]

    def refresh(self, *, background: bool = False) -> tuple[InstalledApp, ...]:
        """Enumerate the live AppsFolder and replace the cached names.

        Coalesced: if another thread is already enumerating, wait for its result
        instead of starting a second full COM enumeration.
        """

        owner, event = self._cache.begin_refresh()
        if not owner:
            event.wait(timeout=30.0)
            entries, _age = self._cache.get_with_age(self._clock())
            if entries is not None:
                return entries
            owner, event = self._cache.begin_refresh()
            if not owner:
                raise AppCatalogError("installed-app catalogue refresh is busy")
        started = time.perf_counter()
        try:
            fresh = self._enumerate()
            self._cache.put(fresh, self._clock())
        finally:
            self._cache.end_refresh()
        LOGGER.info(
            "App catalogue enumerated | entries=%s | elapsed_ms=%.1f | background=%s",
            len(fresh),
            (time.perf_counter() - started) * 1000,
            background,
        )
        return fresh

    def _refresh_in_background(self) -> None:
        def run() -> None:
            com = None
            if self._dispatch is None:
                try:
                    import pythoncom

                    pythoncom.CoInitialize()
                    com = pythoncom
                except ImportError:  # pragma: no cover - non-Windows
                    com = None
            try:
                self.refresh(background=True)
            except Exception as exc:  # noqa: BLE001 - stale names stay usable
                LOGGER.info(
                    "Background app catalogue refresh failed | %s", type(exc).__name__
                )
            finally:
                if com is not None:
                    com.CoUninitialize()

        threading.Thread(
            target=run, name="jarvis-app-catalogue-refresh", daemon=True
        ).start()

    def _entries_with_freshness(self) -> tuple[tuple[InstalledApp, ...], bool]:
        if self._cache_seconds > 0:
            entries, age = self._cache.get_with_age(self._clock())
            if entries is not None and 0 <= age <= self._cache_seconds:
                return entries, False
            if entries is not None and 0 <= age <= self._stale_seconds:
                # Stale-while-revalidate: names are only for grounding/resolution;
                # launch re-verifies the live Shell identity. Refresh off the
                # request path (single flight).
                if self._background_refresh:
                    self._refresh_in_background()
                return entries, False
        return self.refresh(), True

    def _enumerate(self) -> tuple[InstalledApp, ...]:
        try:
            items = self._collection_items(self._folder().Items())
        except AppCatalogError:
            raise
        except Exception as exc:  # COM failures surface through pywin32-specific types.
            raise AppCatalogError(
                f"Windows AppsFolder enumeration failed: {exc}"
            ) from exc

        discovered: dict[tuple[str, str], InstalledApp] = {}
        for item in items:
            display_name = " ".join(str(getattr(item, "Name", "") or "").split())
            app_id = str(getattr(item, "Path", "") or "").strip()
            if not display_name or not app_id:
                continue
            app = InstalledApp(display_name=display_name, app_id=app_id)
            discovered[(_normalized(display_name), app_id.casefold())] = app
        return tuple(
            sorted(discovered.values(), key=lambda item: item.display_name.casefold())
        )

    def resolve(self, query: str) -> InstalledApp:
        bounded = _bounded_query(query)
        entries, fresh = self._entries_with_freshness()
        try:
            return self._resolve_in(entries, bounded)
        except _AppNotFound:
            if fresh:
                raise
        # A newly installed app is not in the cached names yet: refresh once.
        return self._resolve_in(self.refresh(), bounded)

    def identify(self, name: str) -> str:
        """App id for a name among the known entries, without a live refresh."""

        return self._resolve_in(self.entries(), _bounded_query(name)).app_id

    @staticmethod
    def _resolve_in(entries: tuple[InstalledApp, ...], bounded: str) -> InstalledApp:
        ranked = sorted(
            ((score, app) for app in entries if (score := _score(bounded, app)) >= 0),
            key=lambda pair: (-pair[0], pair[1].display_name.casefold()),
        )
        if not ranked:
            renamed = [
                app
                for app in entries
                if len(_normalized(bounded).split()) <= 2
                and renamed_product_named(bounded, app.display_name)
            ]
            if len(renamed) == 1:
                return renamed[0]
            raise _AppNotFound(f"installed application was not found: {bounded}")
        best_score = ranked[0][0]
        best = tuple(app for score, app in ranked if score == best_score)
        if len(best) != 1:
            names = ", ".join(item.display_name for item in best[:5])
            raise AppCatalogError(
                f"installed application name is ambiguous: {bounded}; matches={names}"
            )
        return best[0]

    def launch(self, app: InstalledApp) -> None:
        if not isinstance(app, InstalledApp):
            raise TypeError("app must be an InstalledApp resolved by the catalogue")
        try:
            folder = self._folder()
            direct = self._parse_name(folder, app.app_id)
            if direct is not None and self._same_identity(direct, app):
                # Direct Shell lookup of the resolved identity; still verified by
                # path and display name, without enumerating every installed app.
                direct.InvokeVerb()
                return
            items = self._collection_items(folder.Items())
            for item in items:
                item_path = str(getattr(item, "Path", "") or "").strip()
                item_name = " ".join(str(getattr(item, "Name", "") or "").split())
                if item_path == app.app_id and _normalized(item_name) == _normalized(
                    app.display_name
                ):
                    item.InvokeVerb()
                    return
        except AppCatalogError:
            raise
        except Exception as exc:
            raise AppCatalogError(
                f"Windows AppsFolder launch failed for {app.display_name}: {exc}"
            ) from exc
        self._cache.clear()
        raise AppCatalogError(
            f"resolved application disappeared before launch: {app.display_name}"
        )

    @staticmethod
    def _parse_name(folder: Any, app_id: str) -> Any | None:
        parse = getattr(folder, "ParseName", None)
        if parse is None:
            return None
        try:
            return parse(app_id)
        except Exception:  # noqa: BLE001 - COM errors: fall back to enumeration.
            return None

    @staticmethod
    def _same_identity(item: Any, app: InstalledApp) -> bool:
        try:
            item_path = str(getattr(item, "Path", "") or "").strip()
            item_name = " ".join(str(getattr(item, "Name", "") or "").split())
        except Exception:  # noqa: BLE001 - COM property failure means no match.
            return False
        return item_path == app.app_id and _normalized(item_name) == _normalized(
            app.display_name
        )
