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


def test_sdk_prewarm_removes_the_cold_import_from_first_client_construction():
    cold = _first_client_ms(prewarm=False)
    warmed = _first_client_ms(prewarm=True)
    # Measured: Linux 1,198 -> 61-130 ms; Windows CI 1,179 -> 433 ms (the rest is
    # per-client TLS context setup, moved off the loop below); a fast Linux CI
    # runner 403 -> 18 ms. The import cost varies by runner, so the effect is
    # asserted relative to this runner's own cold measurement.
    assert warmed < cold * 0.5, (cold, warmed)


def test_warm_up_constructs_the_planner_client_off_the_event_loop():
    from jarvis.model_routing.invoker import StructuredOutputModelAdapter
    from jarvis.model_routing.models import BenchmarkStatus, ModelLocality, ModelTarget

    class Client:
        provider_name = "openai"
        model_name = "model-x"

    def slow_factory(*, target, max_output_tokens):
        time.sleep(0.4)  # TLS contexts + SDK client, as on Windows
        return Client()

    adapter = StructuredOutputModelAdapter(
        adapter_id="a",
        provider_id="openai",
        client_factory=lambda *_a, **_k: None,  # credentials stay out of the test
        target_client_factory=slow_factory,
    )
    target = ModelTarget(
        target_id="x",
        adapter_id="a",
        provider_id="openai",
        model_id="model-x",
        locality=ModelLocality.CLOUD,
        capabilities=("structured_output",),
        roles=("efficient",),
        max_context_tokens=64_000,
        supports_structured_output=True,
        supports_tools=False,
        supports_streaming=False,
        latency_class="standard",
        benchmark_status=BenchmarkStatus.ACCEPTED,
        registry_version=1,
        credential_ref="config:api_key",
    )
    reports: list[float] = []

    async def scenario():
        watchdog = EventLoopWatchdog(
            threshold_seconds=0.1, report=lambda d, _s: reports.append(d)
        )
        await watchdog.start()
        built = await adapter.client_for_off_loop(target, max_output_tokens=256)
        cached = adapter._client_for(target, max_output_tokens=256)
        await asyncio.sleep(0.15)
        await watchdog.aclose()
        return built, cached

    built, cached = asyncio.run(scenario())

    assert built is cached  # the identical cache entry the planner call uses
    assert reports == []  # the 400 ms construction never stalled the loop
