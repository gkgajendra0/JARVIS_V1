"""Performance batch: stage timing, prewarm, OPA identity, planner and defects."""

from __future__ import annotations

import asyncio
import http.server
import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest

from jarvis.authority.local_opa import LocalOpaError, ManagedOpaServer
from jarvis.authority.policy import OpaPolicyEngine
from jarvis.authority.session import AuthoritySession
from jarvis.authority.types import ActionAttributes, AuthorityEffect
from jarvis.capabilities.authority_bridge import CapabilityAuthorityBroker
from jarvis.capabilities.execution import PreparedCapability
from jarvis.capabilities.models import CapabilityRequest
from jarvis.performance import stages
from jarvis.voice import runtime_prewarm
from jarvis.voice.hands_canonical_commands import (
    incomplete_request_question,
    is_single_request,
)
from jarvis.voice.livekit_session import realtime_silence_duration_ms
from jarvis.voice.turn_latency import VoiceTurnLatencyObserver

SRC = Path(__file__).resolve().parents[1] / "src"


def _perf_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("Perf stages")
    ]


# -- high-resolution stage timing ------------------------------------------------------


def test_stage_timer_uses_high_resolution_clock_and_propagates_to_threads(caplog):
    caplog.set_level(logging.INFO, logger="jarvis.perf")
    timer = stages.StageTimer("unit", operation="x")

    async def body():
        def work():
            with stages.stage("thread_stage"):
                time.sleep(0.002)

        with stages.bound(timer):
            await asyncio.to_thread(work)
            stages.record("direct", 1.25)

    asyncio.run(body())
    # 2 ms is invisible to a 15.6 ms tick; perf_counter resolves it.
    assert 1.5 <= timer.stages["thread_stage"] < 15.0
    timer.emit("ok")
    line = _perf_lines(caplog)[-1]
    assert "scope=unit" in line and "operation=x" in line and "outcome=ok" in line
    assert "direct_ms=1.25" in line and "total_ms=" in line


def test_record_without_active_timer_is_a_noop():
    stages.record("nothing", 5.0)
    with stages.stage("nothing"):
        pass
    assert stages.current() is None


def _prepared(**attrs) -> PreparedCapability:
    request = CapabilityRequest(
        session_id="s1",
        capability_key="local:project.read",
        operation="read_file",
        parameters={},
    )
    return PreparedCapability(
        request=request,
        target={},
        parameters={},
        material_summary="m",
        attributes=ActionAttributes(**attrs),
        execution_payload={},
    )


class _Canonical:
    def evaluate(self, *, proposal, context, approval_id=None):
        return types.SimpleNamespace(
            effect=AuthorityEffect.ALLOW,
            execution_permit=types.SimpleNamespace(permit_id="p"),
            reason_codes=(),
        )


class _Strong:
    def verify_and_resolve(self, *, proposal, session_id):
        time.sleep(0.003)  # stands in for the human Windows Hello wait
        return types.SimpleNamespace(
            granted=True,
            approval=types.SimpleNamespace(approval_id="a"),
            verification=types.SimpleNamespace(reason_codes=()),
        )


def _broker() -> CapabilityAuthorityBroker:
    broker = CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(
            current_session=lambda: AuthoritySession(
                session_id="wts:1",
                windows_session_id=1,
                windows_user_sid_hash=None,
                active_unlocked=True,
                generation=0,
                created_at_monotonic=1.0,
            )
        )
    )
    broker._authority = _Canonical()
    broker._strong = _Strong()
    return broker


def test_authority_stages_separate_lock_wait_human_approval_and_decision():
    broker = _broker()
    timer = stages.StageTimer("capability")
    with stages.bound(timer):
        broker.authorize(_prepared(private_read=True))
    recorded = timer.stages
    for name in (
        "authority_lock_wait",
        "windows_session_check",
        "human_strong_verification",
        "authority_decision",
    ):
        assert name in recorded, name
    assert recorded["human_strong_verification"] >= 2.0


def test_authority_lock_contention_is_measured():
    broker = _broker()
    timer = stages.StageTimer("capability")
    held = threading.Event()

    def hold():
        with broker._lock:
            held.set()
            time.sleep(0.05)

    worker = threading.Thread(target=hold)
    worker.start()
    held.wait()
    with stages.bound(timer):
        broker.authorize(_prepared())
    worker.join()
    assert timer.stages["authority_lock_wait"] >= 30.0


def test_prewarm_is_infrastructure_only_and_never_after_close(monkeypatch):
    broker = _broker()
    broker._authority = None
    started = []
    monkeypatch.setattr(broker, "_ensure_started", lambda: started.append(1))
    broker.prewarm()
    assert started == [1]
    assert broker._trusted_sessions == {}
    broker.close()
    broker.prewarm()
    assert started == [1]  # closed broker never recreates OPA/audit


# -- OPA telemetry, identity and liveness (real OPA) ----------------------------------


def _real_opa() -> Path:
    binary = os.environ.get("JARVIS_TEST_OPA_BINARY")
    if not binary or not Path(binary).is_file():
        pytest.skip("real OPA binary not configured")
    return Path(binary)


def test_managed_opa_disables_telemetry_and_verifies_its_identity(monkeypatch):
    monkeypatch.setenv("JARVIS_OPA_PATH", str(_real_opa()))
    launched: list[list[str]] = []
    real_popen = subprocess.Popen

    def recording_popen(args, **kwargs):
        launched.append(list(args))
        return real_popen(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", recording_popen)
    server = ManagedOpaServer().start()
    try:
        assert "--disable-telemetry" in launched[0]
        assert server.is_running()
        assert server._identity_verified()
    finally:
        server.close()
    assert not server.is_running()


class _Impostor(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"result":"not-the-nonce"}' if "nonce" in self.path else b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_a_different_listener_on_the_reserved_port_is_rejected(monkeypatch):
    monkeypatch.setenv("JARVIS_OPA_PATH", str(_real_opa()))
    impostor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Impostor)
    thread = threading.Thread(target=impostor.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        "jarvis.authority.local_opa._reserve_loopback_port",
        lambda: impostor.server_address[1],
    )
    try:
        with pytest.raises(LocalOpaError):
            ManagedOpaServer(startup_timeout_seconds=5).start()
    finally:
        impostor.shutdown()


def test_policy_engine_fails_closed_when_the_managed_process_is_gone(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("no HTTP request may be made")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    engine = OpaPolicyEngine(liveness=lambda: False)
    decision = engine.evaluate(types.SimpleNamespace(as_opa_input=dict))
    assert decision.effect is AuthorityEffect.DENY


# -- startup prewarm -----------------------------------------------------------------


def test_prewarm_runs_independent_tasks_concurrently_and_reports_failures():
    def slow():
        time.sleep(0.2)
        return "ready"

    def broken():
        raise OSError("x")

    started = time.perf_counter()
    outcomes = asyncio.run(
        runtime_prewarm.run_prewarm(
            [("a", slow), ("b", slow), ("c", slow), ("d", broken)], max_workers=3
        )
    )
    wall = time.perf_counter() - started
    assert wall < 0.55  # three 0.2 s tasks overlapped (bounded to 3 workers)
    by_name = {item.name: item for item in outcomes}
    assert by_name["d"].ok is False and "OSError" in by_name["d"].detail
    assert all(by_name[name].ok for name in "abc")


def test_prewarm_join_is_bounded():
    outcomes = asyncio.run(
        runtime_prewarm.run_prewarm(
            [("slow", lambda: time.sleep(0.5) or "late")], join_timeout_seconds=0.05
        )
    )
    assert outcomes == []


def test_default_prewarm_never_authorizes():
    calls = []
    runtime = types.SimpleNamespace(prewarm_authority=lambda: calls.append("prewarm"))
    names = [name for name, _ in runtime_prewarm.default_tasks(runtime)]
    assert names[:2] == ["romanizer", "authority"]
    dict(runtime_prewarm.default_tasks(runtime))["authority"]()
    assert calls == ["prewarm"]


_COLD_PROBE = textwrap.dedent(
    """
    import sys, time, json
    sys.path.insert(0, {src!r})
    from jarvis.hands.app_catalog import InstalledApp, AppCatalogError
    from jarvis.hands.entities import AppEntityResolver
    apps = tuple(InstalledApp(display_name=n, app_id=f"id{{i}}") for i, n in
                 enumerate(["Calculator", "Notepad", "Paint", "Microsoft Edge"]))
    class Cat:
        def entries(self): return apps
        def resolve(self, q):
            for a in apps:
                if a.display_name.casefold() == q.casefold(): return a
            raise AppCatalogError(q)
    # The real recent turns from the Windows acceptance log before "Okay. Close it."
    recent = ("Open Notepad.", "jardín", "Jalves, open Notepad.",
              "Jarvis stop. Open calculator.")
    if {prewarm}:
        from jarvis.voice.runtime_prewarm import warm_romanizer
        warm_romanizer()
    started = time.perf_counter()
    try:
        AppEntityResolver(Cat()).resolve("Calculator", latest_user_text="Okay. Close it.",
            recent_user_texts=recent, evidence="Close it")
    except Exception:
        pass  # only the time spent matters here
    print(json.dumps({{"ms": (time.perf_counter() - started) * 1000}}))
    """
)


def _probe(prewarm: bool) -> float:
    code = _COLD_PROBE.format(src=str(SRC), prewarm=prewarm)
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])["ms"]


def test_reproduces_the_close_it_stall_and_prewarm_removes_it():
    cold = _probe(prewarm=False)
    warm = _probe(prewarm=True)
    # Cold: the first non-ASCII recent turn ("jardín") loads uroman inside the
    # request (3.1 s in this environment; 8.2 s gap on the Windows PC).
    assert cold > 1000
    assert warm < 300
    assert cold > 5 * warm


# -- planner: thinking levels and connection reuse ----------------------------------


class _FakeInteractions:
    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return types.SimpleNamespace(
            output_text='{"group_keys": ["audio"]}',
            usage=types.SimpleNamespace(
                total_input_tokens=10, total_output_tokens=3, total_thought_tokens=7
            ),
        )


def test_thinking_levels_are_per_call_kind_and_default_is_unchanged(caplog):
    from pydantic import BaseModel

    from jarvis.hands.provider_adapters import GeminiStructuredOutputClient

    class HandsRouteSelection(BaseModel):
        group_keys: list[str]

    class HandsPlannerTurn(BaseModel):
        group_keys: list[str]

    interactions = _FakeInteractions()
    fake = types.SimpleNamespace(aio=types.SimpleNamespace(interactions=interactions))
    caplog.set_level(logging.INFO)
    client = GeminiStructuredOutputClient(
        client=fake,
        model="m",
        route_thinking_level="minimal",
        plan_thinking_level="low",
    )
    asyncio.run(
        client.parse(
            system_prompt="s", input_payload={}, response_model=HandsRouteSelection
        )
    )
    asyncio.run(
        client.parse(
            system_prompt="s", input_payload={}, response_model=HandsPlannerTurn
        )
    )
    assert interactions.calls[0]["generation_config"] == {"thinking_level": "minimal"}
    assert interactions.calls[1]["generation_config"] == {"thinking_level": "low"}
    default = GeminiStructuredOutputClient(client=fake, model="m")
    asyncio.run(
        default.parse(
            system_prompt="s", input_payload={}, response_model=HandsPlannerTurn
        )
    )
    assert "generation_config" not in interactions.calls[2]
    logged = [
        r.getMessage()
        for r in caplog.records
        if "Hands provider parse" in r.getMessage()
    ]
    assert "thought_tokens=7" in logged[0] and "thinking_level=minimal" in logged[0]
    with pytest.raises(ValueError):
        GeminiStructuredOutputClient(client=fake, model="m", route_thinking_level="max")


def test_thinking_level_environment_is_validated(monkeypatch):
    from jarvis.hands.provider_adapters import configured_thinking_level

    monkeypatch.delenv("JARVIS_HANDS_ROUTE_THINKING_LEVEL", raising=False)
    assert configured_thinking_level("route") is None
    monkeypatch.setenv("JARVIS_HANDS_ROUTE_THINKING_LEVEL", "Minimal")
    assert configured_thinking_level("route") == "minimal"
    monkeypatch.setenv("JARVIS_HANDS_ROUTE_THINKING_LEVEL", "huge")
    with pytest.raises(ValueError):
        configured_thinking_level("route")


class _Ok(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_HEAD(self):
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_pooled_client_reuses_connections_and_reports_it():
    from jarvis.hands import provider_adapters

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"

    async def body():
        client = provider_adapters.build_gemini_http_client()
        states = []
        for _ in range(2):
            await client.head(url)
            states.append(dict(provider_adapters._CONNECTION_STATE.get() or {}))
        await client.aclose()
        return states

    try:
        first, second = asyncio.run(body())
    finally:
        server.shutdown()
    assert first["new"] is True and "connect_ms" in first
    assert second["new"] is False


def test_connection_warm_is_rate_limited_and_never_a_model_call():
    from jarvis.hands.provider_adapters import GeminiStructuredOutputClient

    interactions = _FakeInteractions()
    heads = []

    class Http:
        async def head(self, url, timeout):
            heads.append(url)

    client = GeminiStructuredOutputClient(
        client=types.SimpleNamespace(
            aio=types.SimpleNamespace(interactions=interactions)
        ),
        model="m",
        http_client=Http(),
    )
    assert asyncio.run(client.warm_connection()) is True
    assert asyncio.run(client.warm_connection()) is False
    assert heads == ["https://generativelanguage.googleapis.com/"]
    assert interactions.calls == []


# -- defects: single-request routing and incomplete transcripts ----------------------


@pytest.mark.parametrize(
    ("text", "single"),
    [
        ("नोटपैड बंद करो", True),
        ("Jarvis, open the settings page in Notepad", True),
        ("Jarvis stop. Open calculator.", True),
        ("open Notepad and Calculator", False),
        ("close Notepad, then open Paint", False),
        ("don't close Notepad", False),
        ("jueves", False),
    ],
)
def test_single_request_detection(text, single):
    assert is_single_request(text) is single


@pytest.mark.parametrize(
    ("text", "question"),
    [
        ("jueves", "didn't catch"),
        ("jardín", "didn't catch"),
        ("Jarvis.", "didn't catch"),
        ("Jarvis, open", "open?"),
        ("close", "close?"),
        ("set volume", "volume level"),
    ],
)
def test_incomplete_requests_get_a_clarification(text, question):
    asked = incomplete_request_question(text)
    assert asked is not None and question in asked


def test_complete_requests_are_not_flagged_incomplete():
    assert incomplete_request_question("open Notepad") is None
    assert incomplete_request_question("what is the weather") is None


# -- voice: endpointing A/B and end-to-end turn latency ------------------------------


def test_endpointing_default_unchanged_and_ab_value_bounded(monkeypatch):
    monkeypatch.delenv("JARVIS_GEMINI_SILENCE_MS", raising=False)
    assert realtime_silence_duration_ms() == 800
    monkeypatch.setenv("JARVIS_GEMINI_SILENCE_MS", "600")
    assert realtime_silence_duration_ms() == 600
    monkeypatch.setenv("JARVIS_GEMINI_SILENCE_MS", "200")
    with pytest.raises(ValueError):
        realtime_silence_duration_ms()


class _Session:
    def __init__(self):
        self.handlers = {}

    def on(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)

    def emit(self, name, **fields):
        for handler in self.handlers.get(name, []):
            handler(types.SimpleNamespace(**fields))


def test_turn_latency_measures_speech_end_to_reply_audio(caplog):
    caplog.set_level(logging.INFO, logger="jarvis.perf")
    session = _Session()
    VoiceTurnLatencyObserver(session)
    session.emit("user_state_changed", old_state="speaking", new_state="listening")
    time.sleep(0.01)
    session.emit("user_input_transcribed", is_final=True, transcript="x")
    session.emit("function_tools_executed", function_calls=[object()])
    time.sleep(0.01)
    session.emit("agent_state_changed", new_state="speaking")
    line = _perf_lines(caplog)[-1]
    assert "scope=voice_turn" in line and "tool_calls=1" in line
    for field in (
        "transcript_ms",
        "tools_done_ms",
        "reply_audio_ms",
        "tools_to_audio_ms",
    ):
        assert field in line


def test_turn_latency_ignores_a_pause_inside_one_utterance(caplog):
    caplog.set_level(logging.INFO, logger="jarvis.perf")
    session = _Session()
    VoiceTurnLatencyObserver(session)
    session.emit("user_state_changed", old_state="speaking", new_state="listening")
    session.emit("user_state_changed", old_state="listening", new_state="speaking")
    session.emit("agent_state_changed", new_state="speaking")
    assert _perf_lines(caplog) == []
