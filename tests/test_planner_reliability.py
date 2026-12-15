"""Planner reliability (13 Dec 2026): GenerateContent transport + read-only
planner diagnostic. No network: fake SDK clients, and a real local HTTP server
for the request-phase telemetry."""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

from jarvis.hands.planner import (
    HandsRouteSelection,
)
from jarvis.hands.provider_adapters import (
    GeminiStructuredOutputClient,
    configured_planner_transport,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
import planner_diagnostic as diag

# ------------------------------------------------------- GenerateContent transport


class _Models:
    def __init__(self, text='{"group_indices": [0]}', error=None, delay=0.0):
        self.calls = []
        self.text, self.error, self.delay = text, error, delay

    async def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return types.SimpleNamespace(
            text=self.text,
            usage_metadata=types.SimpleNamespace(
                prompt_token_count=2719,
                candidates_token_count=17,
                total_token_count=2991,
                cached_content_token_count=None,
                thoughts_token_count=255,
            ),
        )


def _gc_client(models):
    return types.SimpleNamespace(aio=types.SimpleNamespace(models=models))


@pytest.mark.asyncio
async def test_generate_content_sends_the_identical_prompt_input_and_schema():
    from jarvis.hands.provider_limits import GEMINI_PLANNER_COOLDOWN

    GEMINI_PLANNER_COOLDOWN.note_success()
    models = _Models()
    client = GeminiStructuredOutputClient(
        client=_gc_client(models),
        model="gemini-test",
        transport="generate_content",
        route_thinking_level="minimal",
        max_output_tokens=512,
    )
    payload = {"goal": "Open Calculator", "groups": ["apps"]}
    telemetry = await client.parse_with_telemetry(
        system_prompt="ROUTER",
        input_payload=payload,
        response_model=HandsRouteSelection,
    )
    assert telemetry.parsed.group_indices == [0]
    assert telemetry.usage["input_tokens"] == 2719
    assert telemetry.usage["reasoning_tokens"] == 255
    call = models.calls[0]
    assert call["model"] == "gemini-test"
    assert json.loads(call["contents"]) == payload
    config = call["config"]
    assert config.system_instruction == "ROUTER"
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == HandsRouteSelection.model_json_schema()
    assert config.thinking_config.thinking_level.value == "MINIMAL"
    assert config.max_output_tokens == 512


@pytest.mark.asyncio
async def test_generate_content_default_thinking_sends_no_thinking_config():
    models = _Models()
    client = GeminiStructuredOutputClient(
        client=_gc_client(models), model="m", transport="generate_content"
    )
    await client.parse_with_telemetry(
        system_prompt="s", input_payload={}, response_model=HandsRouteSelection
    )
    assert models.calls[0]["config"].thinking_config is None


@pytest.mark.asyncio
async def test_generate_content_429_uses_the_same_cooldown_path():
    from google.genai import errors

    from jarvis.hands.provider_limits import (
        GEMINI_PLANNER_COOLDOWN,
        ProviderRateLimited,
    )

    GEMINI_PLANNER_COOLDOWN.note_success()
    body = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "9s",
                }
            ],
        }
    }
    models = _Models(error=errors.ClientError(429, body))
    client = GeminiStructuredOutputClient(
        client=_gc_client(models), model="m", transport="generate_content"
    )
    try:
        with pytest.raises(ProviderRateLimited) as raised:
            await client.parse_with_telemetry(
                system_prompt="s", input_payload={}, response_model=HandsRouteSelection
            )
        assert raised.value.retry_after_s == 9
    finally:
        GEMINI_PLANNER_COOLDOWN.note_success()


def test_transport_configuration(monkeypatch):
    monkeypatch.delenv("JARVIS_HANDS_PLANNER_TRANSPORT", raising=False)
    assert configured_planner_transport() == "interactions"  # production default
    monkeypatch.setenv("JARVIS_HANDS_PLANNER_TRANSPORT", "GENERATE_CONTENT")
    assert configured_planner_transport() == "generate_content"
    monkeypatch.setenv("JARVIS_HANDS_PLANNER_TRANSPORT", "rest")
    with pytest.raises(ValueError):
        configured_planner_transport()
    with pytest.raises(ValueError):
        GeminiStructuredOutputClient(
            client=_gc_client(_Models()), model="m", transport="rest"
        )


def test_failure_classification_of_generate_content_errors():
    from google.genai import errors

    from jarvis.hands.planner import classify_provider_failure

    assert classify_provider_failure(errors.ServerError(503, {})) == "unavailable"
    assert classify_provider_failure(errors.ClientError(429, {})) == "rate_limited"


# ------------------------------------------------------------- diagnostic logic


def _probe(
    name,
    kind,
    transport="interactions",
    thinking="default",
    model="m",
    ms=1000,
    ok=True,
    correct=True,
    client="pooled",
):
    p = diag.Probe(name, kind, model, transport, thinking, client)
    p.record = {
        "outcome": "ok" if ok else "no_response_within_30s",
        "total_ms": ms,
        "correct": correct,
    }
    return p


def test_recommend_keeps_production_when_it_meets_the_deadlines():
    probes = [
        _probe("route / PRODUCTION replica", "route", ms=2000),
        _probe("plan / PRODUCTION replica", "plan", ms=3000),
        _probe("route gc", "route", "generate_content", ms=900),
        _probe("plan gc", "plan", "generate_content", ms=1200),
    ]
    rec = diag.recommend(probes, "m")
    # Production fits comfortably (<6 s first action): the smallest change wins.
    assert (
        rec["transport"] == "interactions"
        and rec["evidence"]["changes_from_production"] == 0
    )


def test_recommend_picks_the_measured_fix_when_production_misses_the_deadline():
    probes = [
        _probe("route / PRODUCTION replica", "route", ms=12000),
        _probe("plan / PRODUCTION replica", "plan", ok=False, ms=30000),
        _probe("route int min", "route", thinking="minimal", ms=9000),
        _probe("route gc min", "route", "generate_content", "minimal", ms=1500),
        _probe("plan gc low", "plan", "generate_content", "low", ms=2500),
        _probe(
            "plan gc low wrong",
            "plan",
            "generate_content",
            "low",
            ms=900,
            correct=False,
        ),
    ]
    rec = diag.recommend(probes, "m")
    assert rec == {
        "model": "m",
        "transport": "generate_content",
        "route_thinking": "minimal",
        "plan_thinking": "low",
        "evidence": rec["evidence"],
    }
    assert rec["evidence"]["first_action_ms"] == 4000


def test_recommend_refuses_without_evidence():
    probes = [
        _probe("route / PRODUCTION replica", "route", ok=False, ms=30000),
        _probe("plan / PRODUCTION replica", "plan", ok=False, ms=30000),
        _probe("route alt", "route", model="alt", ms=7000),
        _probe("plan alt", "plan", model="alt", ms=6000),  # 13 s > 11 s first-action
    ]
    assert diag.recommend(probes, "m") is None


def test_redact_never_leaks_api_keys():
    secret = "AIza" + "S" * 35
    assert secret not in diag.redact(f"400 bad key={secret} x")


@pytest.mark.asyncio
async def test_run_probe_records_timeout_error_status_and_quota():
    from google.genai import errors

    async def slow():
        await asyncio.sleep(5)

    p = await diag.run_probe(
        diag.Probe("t", "route", "m", "i", "d", "pooled"), slow, deadline_s=0.05
    )
    assert p.record["outcome"] == "no_response_within_0s"

    async def overloaded():
        raise errors.ServerError(
            503, {"error": {"code": 503, "message": "The model is overloaded."}}
        )

    p = await diag.run_probe(
        diag.Probe("o", "route", "m", "i", "d", "pooled"), overloaded, deadline_s=1
    )
    assert p.record["status"] == 503 and "overloaded" in p.record["error"]

    async def quota():
        raise errors.ClientError(
            429,
            {
                "error": {
                    "code": 429,
                    "details": [
                        {
                            "@type": "x.QuotaFailure",
                            "violations": [
                                {
                                    "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                                    "quotaValue": "250",
                                }
                            ],
                        }
                    ],
                }
            },
        )

    p = await diag.run_probe(
        diag.Probe("q", "route", "m", "i", "d", "pooled"), quota, deadline_s=1
    )
    assert p.record["status"] == 429 and p.record["quota_scope"] == "per_day"


@pytest.mark.asyncio
async def test_instrument_records_phases_status_and_server_timing():
    import threading
    import time as _time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import httpx

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            _time.sleep(0.2)
            self.send_response(503)
            self.send_header("server-timing", "gfet4t7; dur=187")
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = httpx.AsyncClient()
    assert diag.instrument(client)

    async def call():
        await client.post(
            f"http://127.0.0.1:{server.server_address[1]}/x", content=b"{}"
        )

    try:
        p = await diag.run_probe(
            diag.Probe("h", "route", "m", "i", "d", "sdk"), call, deadline_s=5
        )
    finally:
        await client.aclose()
        server.shutdown()
    r = p.record
    assert r["status"] == 503 and r["server_timing"] == "gfet4t7; dur=187"
    assert r["new_connection"] is True and r["attempts"] == 1
    assert r["sent_ms"] <= r["headers_ms"] and r["headers_ms"] >= 150


@pytest.mark.asyncio
async def test_diagnostic_end_to_end_with_fake_provider(tmp_path, monkeypatch):
    """The whole tool with a fake provider: matrix, pacing, report, JSON and a
    recommendation file - and no API key in any output."""

    monkeypatch.setenv("GOOGLE_API_KEY", "AIza" + "K" * 35)
    from jarvis.hands.contracts import HandsPlannerEnvelope

    plan_model = HandsPlannerEnvelope
    route_req = {
        "system_prompt": "R",
        "input_payload": {"g": 1},
        "response_model": HandsRouteSelection,
    }
    plan_req = {
        "system_prompt": "P",
        "input_payload": {
            "candidate_operations": [
                {"operation": "open_app"},
                {"operation": "close_app"},
            ]
        },
        "response_model": plan_model,
    }

    async def fake_capture(goal):
        return route_req, plan_req, {"app_lifecycle_group": [2], "route_groups": 6}

    class FakeAdapter:
        def __init__(self, model, transport):
            self.model, self.transport = model, transport
            self.route_thinking_level = self.plan_thinking_level = None
            self._client = types.SimpleNamespace(
                aio=types.SimpleNamespace(
                    interactions=types.SimpleNamespace(create=self._create_raw),
                    models=types.SimpleNamespace(generate_content=self._gc_raw),
                )
            )

        async def _create_raw(self, **kwargs):
            return types.SimpleNamespace(output_text="OK")

        async def _gc_raw(self, **kwargs):
            return types.SimpleNamespace(text="OK")

        async def warm_connection(self, **kwargs):
            return True

        async def aclose(self):
            pass

        async def parse_with_telemetry(
            self, *, system_prompt, input_payload, response_model
        ):
            slow = self.transport == "interactions" and self.model == "gemini-3.5-flash"
            thinking = (
                self.route_thinking_level
                if system_prompt == "R"
                else self.plan_thinking_level
            )
            await asyncio.sleep(0.3 if slow and thinking is None else 0.01)
            if system_prompt == "R":
                parsed = HandsRouteSelection(group_indices=[2])
            else:
                parsed = HandsPlannerEnvelope.model_validate(
                    {
                        "decision": "action",
                        "operation": "open_app",
                        "parameters_json": '{"app": "Calculator"}',
                        "evidence": "Open Calculator",
                        "clarification_question": None,
                        "goal_requirements_json": None,
                    }
                )
            return types.SimpleNamespace(parsed=parsed, usage={"input_tokens": 10})

    monkeypatch.setattr(diag, "capture_real_requests", fake_capture)
    monkeypatch.setattr(
        diag,
        "build_adapter",
        lambda model, pooled, transport: FakeAdapter(model, transport),
    )

    async def alternatives(adapter, configured, limit):
        return ["gemini-3.8-flash"]

    monkeypatch.setattr(diag, "available_alternatives", alternatives)
    monkeypatch.setattr(diag, "PRODUCTION_CALL_DEADLINE_S", 0.2)
    monkeypatch.setattr(diag, "PRODUCTION_FIRST_ACTION_S", 0.3)
    args = types.SimpleNamespace(
        out_dir=tmp_path,
        model="gemini-3.5-flash",
        goal=diag.GOAL,
        observe=10.0,
        interval=0.0,
        alternatives=1,
        repeat=1,
    )
    assert await diag.run(args) == 0
    report = next(tmp_path.glob("planner-diagnostic-*.md")).read_text(encoding="utf-8")
    data = json.loads(
        next(tmp_path.glob("planner-diagnostic-*.json")).read_text(encoding="utf-8")
    )
    rec = json.loads(
        (tmp_path / "planner-recommendation.json").read_text(encoding="utf-8")
    )
    assert len(data["probes"]) == 11 + 4
    assert "PRODUCTION replica" in report and "Findings" in report
    assert rec["model"] == "gemini-3.5-flash"
    assert rec["transport"] == "generate_content" or rec["route_thinking"] != "default"
    everything = report + json.dumps(data) + json.dumps(rec)
    assert "KKKKKKKK" not in everything


def test_lab_applies_recommendation_only_when_given(tmp_path):
    source = (
        Path(__file__).resolve().parents[1]
        / "tools"
        / "windows"
        / "practical_acceptance_lab.py"
    )
    text = source.read_text(encoding="utf-8")
    assert "--planner-recommendation" in text and "lab only" in text
    launcher = source.with_name("Start-JarvisPracticalAcceptance.ps1").read_text(
        encoding="utf-8"
    )
    assert "PlannerDiagnostic" in launcher and "NoPlannerRecommendation" in launcher
