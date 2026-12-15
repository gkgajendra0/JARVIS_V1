"""Stall attribution and removal of the measured cold import from the voice loop."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
import time
from pathlib import Path

from jarvis.voice import runtime_prewarm
from jarvis.voice.loop_watchdog import EventLoopWatchdog

SRC = str(Path(__file__).resolve().parents[1] / "src")


def _blocking_jarvis_work(seconds: float) -> None:
    time.sleep(seconds)


def test_watchdog_reports_a_stall_with_its_caller_and_ignores_normal_awaits():
    reports: list[tuple[float, str]] = []

    async def scenario() -> None:
        watchdog = EventLoopWatchdog(
            threshold_seconds=0.1, report=lambda d, s: reports.append((d, s))
        )
        await watchdog.start()
        await asyncio.sleep(0.3)  # awaiting is not a stall
        _blocking_jarvis_work(0.4)
        await asyncio.sleep(0.2)
        await watchdog.aclose()

    asyncio.run(scenario())

    assert len(reports) == 1
    duration, stack = reports[0]
    assert 0.3 <= duration <= 0.6
    assert "_blocking_jarvis_work" in stack


def test_prewarm_includes_the_planner_sdk_before_audio():
    names = [name for name, _ in runtime_prewarm.default_tasks(None)]
    assert "planner_sdk" in names
    assert runtime_prewarm.warm_planner_sdk() == "ready"


_FIRST_CLIENT = textwrap.dedent(
    """
    import os, sys, time, json, asyncio
    sys.path.insert(0, {src!r})
    os.environ["GOOGLE_API_KEY"] = "fictional-key"
    from jarvis.model_routing import invoker
    if {prewarm!r}:
        from jarvis.voice.runtime_prewarm import warm_planner_sdk
        warm_planner_sdk()
    async def main():
        started = time.perf_counter()
        invoker._default_client_factory(
            "gemini", "gemini-3.5-flash", credential_ref="GOOGLE_API_KEY",
            max_output_tokens=1024, pooled_connection=True,
        )
        return (time.perf_counter() - started) * 1000
    print(json.dumps(asyncio.run(main())))
    """
)


def _first_client_ms(prewarm: bool) -> float:
    out = subprocess.run(
        [sys.executable, "-c", _FIRST_CLIENT.format(src=SRC, prewarm=prewarm)],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    ).stdout
    return float(out.strip().splitlines()[-1])


def test_first_planner_client_no_longer_pays_the_cold_sdk_import_on_the_loop():
    cold = _first_client_ms(prewarm=False)
    warmed = _first_client_ms(prewarm=True)
    # Measured here: ~1.2 s cold vs ~60 ms warm (Windows is slower, not faster).
    assert cold > 3 * warmed, (cold, warmed)
    assert warmed < 400, warmed
