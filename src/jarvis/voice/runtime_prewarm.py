"""Startup prewarm of expensive lazy initialisation (cold-start elimination).

Measured cold costs this removes from the first command (see the performance
report): ``Uroman()`` construction 3.1 s of GIL-bound Python on the first
non-ASCII grounding (the 8.2 s "close it" stall in the Windows acceptance log),
OPA process start + audit store open on the first governed action, the first Shell
AppsFolder enumeration (1,146 ms cold vs 469-598 ms warm), the first winapp CLI
process start, the UI Automation type library, and the Gemini SDK's lazily
imported Interactions client (0.7-1.6 s of import work measured on the first
planner client construction, which the wake-time connection warm-up used to run
on the voice event loop while the owner was speaking: 7bcfc770 log).

Rules:
* Infrastructure only. Nothing here authorises, approves, consumes a permit, trusts
  a session, launches an app or calls a model.
* Independent tasks run concurrently on a bounded thread pool; the caller awaits
  the whole prewarm *before* any audio starts, so GIL-heavy work never competes
  with the audio event loop. A bounded join keeps startup from hanging: a task that
  overruns keeps running in its worker thread but is reported.
* Every task fails soft: the lazy path still exists and still fails closed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)

PREWARM_ENV = "JARVIS_STARTUP_PREWARM"
_MAX_WORKERS = 3
_JOIN_TIMEOUT_SECONDS = 45.0


@dataclass(frozen=True, slots=True)
class PrewarmOutcome:
    name: str
    ok: bool
    elapsed_ms: float
    detail: str = ""


def prewarm_enabled() -> bool:
    return os.environ.get(PREWARM_ENV, "1") != "0"


def warm_romanizer() -> str:
    from jarvis.hands.multilingual import _romanizer, romanize

    if _romanizer() is None:
        return "romanizer_unavailable"
    romanize("नोटपैड")  # exercises the tables once
    return "ready"


def warm_app_catalogue() -> str:
    if platform.system() != "Windows":
        return "skipped_non_windows"
    from jarvis.hands.app_catalog import WindowsAppsFolderCatalog

    return f"entries={len(WindowsAppsFolderCatalog().refresh())}"


def warm_winapp_cli() -> str:
    if platform.system() != "Windows":
        return "skipped_non_windows"
    import subprocess

    from jarvis.computer.structured_windows import resolve_winapp_executable

    executable = resolve_winapp_executable()
    if executable is None:
        return "winapp_unavailable"
    completed = subprocess.run(
        [executable, "--version"],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return f"exit={completed.returncode}"


def warm_uia_typelib() -> str:
    if platform.system() != "Windows":
        return "skipped_non_windows"
    from jarvis.computer.comtypes_cache import configure_comtypes_gen_dir

    configure_comtypes_gen_dir()
    from comtypes.client import GetModule

    GetModule("UIAutomationCore.dll")
    return "ready"


def warm_planner_sdk() -> str:
    """Planner SDK imports, through the approved provider adapter. No network, no key."""

    from jarvis.hands.provider_adapters import prewarm_planner_sdk

    return prewarm_planner_sdk()


def warm_desktop_engine() -> str:
    from jarvis.capabilities.runtime import warm_desktop_engine as warm

    return warm()


def warm_desktop_engine_at_wake() -> None:
    """The engine may have stopped while idle: check while the owner speaks."""

    if not prewarm_enabled() or platform.system() != "Windows":
        return
    threading.Thread(
        target=_run_one,
        args=("desktop_engine", warm_desktop_engine),
        name="jarvis-warm-desktop-engine",
        daemon=True,
    ).start()


def default_tasks(
    capability_runtime: object | None,
) -> list[tuple[str, Callable[[], str]]]:
    from jarvis.voice.gemini_tls import warm_gemini_tls

    tasks: list[tuple[str, Callable[[], str]]] = [
        ("romanizer", warm_romanizer),
    ]
    prewarm_authority = getattr(capability_runtime, "prewarm_authority", None)
    if callable(prewarm_authority):

        def warm_authority() -> str:
            prewarm_authority()
            return "ready"

        tasks.append(("authority", warm_authority))
    tasks += [
        ("gemini_tls", warm_gemini_tls),
        ("planner_sdk", warm_planner_sdk),
        ("app_catalogue", warm_app_catalogue),
        ("winapp_cli", warm_winapp_cli),
        ("uia_typelib", warm_uia_typelib),
        ("desktop_engine", warm_desktop_engine),
    ]
    return tasks


def _run_one(name: str, task: Callable[[], str]) -> PrewarmOutcome:
    started = time.perf_counter()
    try:
        detail = task()
        ok = True
    except Exception as exc:  # noqa: BLE001 - prewarm never blocks startup
        detail = f"error_type={type(exc).__name__}"
        ok = False
    elapsed = (time.perf_counter() - started) * 1000.0
    LOGGER.info(
        "Startup prewarm | task=%s | ok=%s | elapsed_ms=%.1f | %s",
        name,
        ok,
        elapsed,
        detail,
    )
    return PrewarmOutcome(name, ok, elapsed, detail)


async def run_prewarm(
    tasks: list[tuple[str, Callable[[], str]]],
    *,
    max_workers: int = _MAX_WORKERS,
    join_timeout_seconds: float = _JOIN_TIMEOUT_SECONDS,
) -> list[PrewarmOutcome]:
    """Run independent prewarm tasks concurrently and wait (bounded) for all."""

    if not tasks:
        return []
    if not 1 <= max_workers <= 8:
        raise ValueError("prewarm concurrency must be between 1 and 8")
    started = time.perf_counter()
    loop = asyncio.get_running_loop()
    # Daemon threads, not a ThreadPoolExecutor: executor workers are joined at
    # interpreter exit, so one hung prewarm call (COM, a CLI) would block JARVIS
    # shutdown indefinitely (13 Dec stability review). Overrunning tasks are never
    # cancelled (they may hold the broker lock); they just cannot delay exit.
    gate = threading.BoundedSemaphore(min(max_workers, len(tasks)))
    futures: list[asyncio.Future[PrewarmOutcome]] = []

    def start(name: str, task: Callable[[], str]) -> None:
        future: asyncio.Future[PrewarmOutcome] = loop.create_future()
        futures.append(future)

        def settle(outcome: PrewarmOutcome) -> None:
            if not future.done():
                future.set_result(outcome)

        def run() -> None:
            with gate:
                outcome = _run_one(name, task)
            try:
                loop.call_soon_threadsafe(settle, outcome)
            except RuntimeError:  # loop already closed: nobody is waiting
                pass

        threading.Thread(target=run, name=f"jarvis-prewarm-{name}", daemon=True).start()

    for name, task in tasks:
        start(name, task)
    done, pending = await asyncio.wait(futures, timeout=join_timeout_seconds)
    outcomes = [future.result() for future in done]
    if pending:
        LOGGER.warning(
            "Startup prewarm join timed out | pending=%s | timeout_s=%.0f",
            len(pending),
            join_timeout_seconds,
        )
    LOGGER.info(
        "Startup prewarm complete | tasks=%s | ok=%s | wall_ms=%.1f | serial_ms=%.1f",
        len(tasks),
        sum(1 for item in outcomes if item.ok),
        (time.perf_counter() - started) * 1000.0,
        sum(item.elapsed_ms for item in outcomes),
    )
    return outcomes
