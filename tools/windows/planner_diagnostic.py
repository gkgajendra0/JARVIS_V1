"""Standalone, read-only Hands planner diagnostic (owner-run on Windows).

Purpose: establish WHY Gemini planner calls exceed the 8 s application deadline,
with real provider evidence, before any production change is made.

What it does
------------
* Builds the REAL route and plan requests: the production planner code is run
  against this PC's real capability catalogue with a capturing client, so the
  exact system prompts, input payloads and JSON schemas are replayed.
* Sends a small, paced matrix of requests through the PRODUCTION adapter
  (``GeminiStructuredOutputClient.parse_with_telemetry``):
    - minimal request vs real route payload vs real plan payload
    - Interactions API vs GenerateContent API (same prompt, input and schema)
    - default vs minimal/low thinking
    - the pooled Jarvis httpx client vs the SDK-managed client
    - the configured model vs up to two available alternatives (free tier)
* Waits up to a bounded observation deadline (default 30 s) so a response that
  arrives after the production 8 s deadline is still measured.
* Records per request: outcome, HTTP status, attempts, new connection, TCP/TLS/
  request-sent/response-header times, total time, server-timing header, token
  usage (input/output/thought), structured-output validity and whether the route
  / first action were semantically right.

What it never does
------------------
No voice, camera, microphone, Windows Hello, Authority, permits or desktop
execution; no paid tier (``--paid`` switches to the separately bounded,
cost-approved paid benchmark in paid_planner_benchmark.py); SDK retries disabled; the API key is never printed or
written (only "present: yes/no"); user words are fictional test goals.

Output: ``planner-diagnostic-<stamp>.md`` + ``.json`` and, only when the evidence
shows a configuration that answers route AND plan correctly within the
production deadlines, ``planner-recommendation.json`` next to them. The
practical-acceptance launcher applies that file to LAB runs only.
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import os
import platform
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PRODUCTION_CALL_DEADLINE_S = 8.0
PRODUCTION_FIRST_ACTION_S = 11.0
GOAL = "Open Calculator and Notepad"
EXPECTED_FIRST_ACTION = ("open_app", "calculator")
CANDIDATE_ALTERNATIVES = (
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)
_PHASES = (
    ("connect_tcp.complete", "tcp_ms"),
    ("start_tls.complete", "tls_ms"),
    ("send_request_body.complete", "sent_ms"),
    ("receive_response_headers.complete", "headers_ms"),
)
_KEY_PATTERN = re.compile(r"AIza[0-9A-Za-z_\-]{20,}")
_PROBE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "planner_diagnostic_probe", default=None
)


def _installed(module: str) -> str:
    import importlib.util

    return "yes" if importlib.util.find_spec(module) is not None else "no"


def redact(text: object) -> str:
    return _KEY_PATTERN.sub("[redacted]", str(text))


# --------------------------------------------------------------------- telemetry


def instrument(http_client: Any) -> bool:
    """Add per-request phase/status recording to an httpx.AsyncClient."""

    if http_client is None or not hasattr(http_client, "event_hooks"):
        return False

    async def on_request(request: Any) -> None:
        record = _PROBE.get()
        if record is None:
            return
        record["attempts"] = record.get("attempts", 0) + 1
        started = record["_t0"]
        previous = request.extensions.get("trace")

        async def trace(name: str, info: dict[str, Any]) -> None:
            for suffix, key in _PHASES:
                if name.endswith(suffix):
                    record[key] = round((time.perf_counter() - started) * 1000)
            if name.endswith("connect_tcp.started"):
                record["new_connection"] = True
            if previous is not None:
                await previous(name, info)

        request.extensions["trace"] = trace

    async def on_response(response: Any) -> None:
        record = _PROBE.get()
        if record is None:
            return
        record["status"] = response.status_code
        record["http_version"] = getattr(response, "http_version", "")
        timing = response.headers.get("server-timing", "")
        if timing:
            record["server_timing"] = timing[:120]

    hooks = http_client.event_hooks
    hooks["request"] = [*hooks.get("request", []), on_request]
    hooks["response"] = [*hooks.get("response", []), on_response]
    http_client.event_hooks = hooks
    return True


@dataclass
class Probe:
    name: str
    kind: str  # minimal | route | plan
    model: str
    transport: str
    thinking: str
    client: str  # pooled | sdk
    record: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.record.get("outcome") == "ok"

    @property
    def total_ms(self) -> float:
        return float(self.record.get("total_ms", 0.0))

    def within(self, seconds: float) -> bool:
        return self.ok and self.total_ms <= seconds * 1000


async def run_probe(probe: Probe, call, *, deadline_s: float) -> Probe:
    from jarvis.hands.provider_limits import parse_rate_limit, reset_planner_cooldowns

    reset_planner_cooldowns()  # a diagnostic never withholds itself
    record: dict[str, Any] = {"attempts": 0, "new_connection": False}
    record["_t0"] = time.perf_counter()
    token = _PROBE.set(record)
    try:
        result = await asyncio.wait_for(call(), deadline_s)
        record["outcome"] = "ok"
        if isinstance(result, dict):
            record.update(result)
    except TimeoutError:
        record["outcome"] = f"no_response_within_{deadline_s:.0f}s"
    except Exception as exc:  # noqa: BLE001 - every failure is evidence
        info = parse_rate_limit(exc, sdk_code=True)
        record["outcome"] = type(exc).__name__
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        cause = exc.__cause__
        if status is None and cause is not None:
            status = getattr(cause, "status_code", None) or getattr(cause, "code", None)
        if isinstance(status, int):
            record["status"] = status
        record["error"] = redact(exc)[:240]
        if "usage" not in record and getattr(exc, "usage", None):
            record["usage"] = dict(exc.usage)  # answered but unusable: still billed
        if info is not None:
            record["quota_scope"] = info.scope
            record["quota_ids"] = list(info.quota_ids)
            record["retry_after_s"] = info.retry_after_s
        retry_after = getattr(exc, "retry_after_s", None)
        if retry_after is not None and "retry_after_s" not in record:
            record["retry_after_s"] = retry_after
    finally:
        _PROBE.reset(token)
        record["total_ms"] = round((time.perf_counter() - record.pop("_t0")) * 1000)
        reset_planner_cooldowns()
    probe.record = record
    return probe


# ---------------------------------------------------------- real request capture


class _Captured(Exception):
    pass


class CapturingClient:
    provider_name = "gemini"
    model_name = "capture"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def parse(self, *, system_prompt, input_payload, response_model):
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "input_payload": input_payload,
                "response_model": response_model,
            }
        )
        raise _Captured

    async def parse_with_telemetry(self, **kwargs):
        return await self.parse(**kwargs)


async def capture_real_requests(goal: str) -> tuple[dict, dict, dict]:
    """Run the production planner code to obtain the exact route/plan requests."""

    from jarvis.capabilities.runtime import build_default_capability_runtime
    from jarvis.hands.planner import HandsSemanticPlanner
    from jarvis.voice.hands_latency_tool import LatencyOptimizedVoiceHandsOrchestrator

    runtime = build_default_capability_runtime(hands_provider_retries=False)
    try:
        runtime.refresh_catalog()
        capture = CapturingClient()
        planner = HandsSemanticPlanner(capture)
        orchestrator = LatencyOptimizedVoiceHandsOrchestrator(runtime, planner)
        groups = orchestrator._route_groups(orchestrator._available_operations())
        try:
            await planner.route(goal=goal, recent_user_turns=(), route_groups=groups)
        except Exception:  # noqa: BLE001, S110 - the capture raises by design
            pass
        selected = tuple(
            group.key
            for group in groups
            if any(item.operation == "open_app" for item in group.operations)
        )
        candidates = orchestrator._candidate_operations(selected, groups)
        try:
            await planner.next_action(
                goal=goal,
                recent_user_turns=(),
                candidate_operations=candidates,
                observations=(),
            )
        except Exception:  # noqa: BLE001, S110 - the capture raises by design
            pass
        if len(capture.calls) != 2:
            raise RuntimeError("could not capture the real route and plan requests")
        meta = {
            "route_groups": len(groups),
            "candidate_operations": len(candidates),
            "route_payload_chars": len(json.dumps(capture.calls[0]["input_payload"])),
            "plan_payload_chars": len(json.dumps(capture.calls[1]["input_payload"])),
            "route_system_chars": len(capture.calls[0]["system_prompt"]),
            "plan_system_chars": len(capture.calls[1]["system_prompt"]),
            "app_lifecycle_group": [
                index for index, group in enumerate(groups) if group.key in selected
            ],
        }
        return capture.calls[0], capture.calls[1], meta
    finally:
        runtime.close()


# ------------------------------------------------------------------- the matrix


def build_adapter(model: str, *, pooled: bool, transport: str):
    from jarvis.hands.provider_adapters import build_structured_output_client

    adapter = build_structured_output_client(
        provider="gemini",
        model=model,
        provider_retries=False,
        pooled_connection=pooled,
    )
    adapter.transport = transport
    http_client = getattr(
        getattr(adapter._client, "_api_client", None), "_async_httpx_client", None
    )
    instrument(http_client)
    return adapter


def _level(name: str) -> str | None:
    return None if name == "default" else name


def _note_usage(usage) -> None:
    record = _PROBE.get()
    if record is not None and usage:
        record["usage"] = dict(usage)


def route_call(adapter, request: dict, thinking: str, route_group_indices: list[int]):
    async def call():
        adapter.route_thinking_level = _level(thinking)
        telemetry = await adapter.parse_with_telemetry(
            system_prompt=request["system_prompt"],
            input_payload=request["input_payload"],
            response_model=request["response_model"],
        )
        _note_usage(telemetry.usage)
        indices = list(getattr(telemetry.parsed, "group_indices", []) or [])
        return {
            "parse": "valid",
            "correct": any(index in route_group_indices for index in indices),
            "usage": telemetry.usage,
        }

    return call


def plan_call(adapter, request: dict, thinking: str):
    from jarvis.hands.contracts import decode_planner_envelope

    async def call():
        adapter.plan_thinking_level = _level(thinking)
        telemetry = await adapter.parse_with_telemetry(
            system_prompt=request["system_prompt"],
            input_payload=request["input_payload"],
            response_model=request["response_model"],
        )
        # Record billed usage BEFORE semantic validation: a response that fails it
        # (PlannerResponseError) was still answered and charged.
        _note_usage(telemetry.usage)
        names = tuple(
            item["operation"]
            for item in request["input_payload"]["candidate_operations"]
        )
        # The provider answers with the stable envelope; decode it exactly as
        # production does (typed contracts, strict JSON).
        decision = decode_planner_envelope(telemetry.parsed, names)
        action = getattr(decision, "action", None)
        correct = (
            action is not None
            and action.operation == EXPECTED_FIRST_ACTION[0]
            and EXPECTED_FIRST_ACTION[1]
            in str(action.parameters.get("app", "")).casefold()
        )
        return {"parse": "valid", "correct": correct, "usage": telemetry.usage}

    return call


def minimal_call(adapter, transport: str, model: str):
    async def call():
        aio = adapter._client.aio
        if transport == "interactions":
            response = await aio.interactions.create(
                model=model, input="Reply with the single word OK.", store=False
            )
            text = getattr(response, "output_text", "") or ""
        else:
            response = await aio.models.generate_content(
                model=model, contents="Reply with the single word OK."
            )
            text = getattr(response, "text", "") or ""
        return {"parse": "text", "correct": "ok" in text.casefold()}

    return call


async def available_alternatives(adapter, configured: str, limit: int) -> list[str]:
    """Models this key can call (listing uses no generation quota)."""

    names: set[str] = set()
    try:
        pager = await adapter._client.aio.models.list(config={"page_size": 200})
        async for item in pager:
            names.add(str(getattr(item, "name", "")).removeprefix("models/"))
    except Exception as exc:  # noqa: BLE001 - listing is optional evidence
        print("model listing unavailable:", type(exc).__name__)
        return []
    return [m for m in CANDIDATE_ALTERNATIVES if m in names and m != configured][:limit]


def plan_matrix(configured: str, alternatives: list[str]) -> list[Probe]:
    m = configured
    probes = [
        Probe("minimal / interactions", "minimal", m, "interactions", "default", "sdk"),
        Probe(
            "minimal / generate_content",
            "minimal",
            m,
            "generate_content",
            "default",
            "sdk",
        ),
        Probe(
            "route / PRODUCTION replica",
            "route",
            m,
            "interactions",
            "default",
            "pooled",
        ),
        Probe("route / sdk client", "route", m, "interactions", "default", "sdk"),
        Probe(
            "route / generate_content",
            "route",
            m,
            "generate_content",
            "default",
            "pooled",
        ),
        Probe(
            "route / interactions minimal",
            "route",
            m,
            "interactions",
            "minimal",
            "pooled",
        ),
        Probe(
            "route / generate_content minimal",
            "route",
            m,
            "generate_content",
            "minimal",
            "pooled",
        ),
        Probe(
            "plan / PRODUCTION replica", "plan", m, "interactions", "default", "pooled"
        ),
        Probe(
            "plan / generate_content",
            "plan",
            m,
            "generate_content",
            "default",
            "pooled",
        ),
        Probe("plan / interactions low", "plan", m, "interactions", "low", "pooled"),
        Probe(
            "plan / generate_content low",
            "plan",
            m,
            "generate_content",
            "low",
            "pooled",
        ),
    ]
    for alt in alternatives:
        probes += [
            Probe(
                f"route / {alt} generate_content minimal",
                "route",
                alt,
                "generate_content",
                "minimal",
                "pooled",
            ),
            Probe(
                f"route / {alt} interactions minimal",
                "route",
                alt,
                "interactions",
                "minimal",
                "pooled",
            ),
            Probe(
                f"plan / {alt} generate_content low",
                "plan",
                alt,
                "generate_content",
                "low",
                "pooled",
            ),
            Probe(
                f"plan / {alt} interactions low",
                "plan",
                alt,
                "interactions",
                "low",
                "pooled",
            ),
        ]
    return probes


# ------------------------------------------------------------- recommendation


def recommend(probes: list[Probe], configured: str) -> dict[str, Any] | None:
    """Smallest evidence-backed change that answers route AND plan correctly
    within the production per-call (8 s) and first-action (11 s) budgets."""

    routes = [p for p in probes if p.kind == "route" and p.client == "pooled"]
    plans = [p for p in probes if p.kind == "plan" and p.client == "pooled"]
    options = []
    for route in routes:
        if not (
            route.within(PRODUCTION_CALL_DEADLINE_S) and route.record.get("correct")
        ):
            continue
        for plan in plans:
            if plan.model != route.model or plan.transport != route.transport:
                continue
            if not (
                plan.within(PRODUCTION_CALL_DEADLINE_S) and plan.record.get("correct")
            ):
                continue
            total = route.total_ms + plan.total_ms
            if total > PRODUCTION_FIRST_ACTION_S * 1000:
                continue
            changes = (
                (route.model != configured)
                + (route.transport != "interactions")
                + (route.thinking != "default")
                + (plan.thinking != "default")
            )
            options.append((changes, total, route, plan))
    if not options:
        return None
    options.sort(key=lambda item: (item[1] > 6000, item[0], item[1]))
    changes, total, route, plan = options[0]
    return {
        "model": route.model,
        "transport": route.transport,
        "route_thinking": route.thinking,
        "plan_thinking": plan.thinking,
        "evidence": {
            "route_ms": route.total_ms,
            "plan_ms": plan.total_ms,
            "first_action_ms": total,
            "route_probe": route.name,
            "plan_probe": plan.name,
            "changes_from_production": changes,
            "samples_per_configuration": 1,
        },
    }


def findings(probes: list[Probe], configured: str) -> list[str]:
    out = []
    replica = [p for p in probes if "PRODUCTION replica" in p.name]
    for p in replica:
        if p.ok and p.total_ms > PRODUCTION_CALL_DEADLINE_S * 1000:
            out.append(
                f"{p.kind}: the production configuration ANSWERED, but after "
                f"{p.total_ms / 1000:.1f} s - later than the 8 s application deadline."
            )
        elif p.ok:
            out.append(
                f"{p.kind}: the production configuration answered in {p.total_ms / 1000:.1f} s."
            )
        else:
            out.append(
                f"{p.kind}: the production configuration got no usable answer "
                f"({p.record.get('outcome')}, status {p.record.get('status', '-')}, "
                f"request sent at {p.record.get('sent_ms', '-')} ms, headers "
                f"{p.record.get('headers_ms', 'never')})."
            )

    def pair(kind, a, b, label):
        x = next(
            (p for p in probes if p.kind == kind and p.model == configured and a(p)),
            None,
        )
        y = next(
            (p for p in probes if p.kind == kind and p.model == configured and b(p)),
            None,
        )
        if x and y:
            out.append(
                f"{kind} {label}: {x.record.get('outcome')} {x.total_ms / 1000:.1f} s vs "
                f"{y.record.get('outcome')} {y.total_ms / 1000:.1f} s."
            )

    pair(
        "route",
        lambda p: (
            p.transport == "interactions"
            and p.thinking == "default"
            and p.client == "pooled"
        ),
        lambda p: p.transport == "generate_content" and p.thinking == "default",
        "Interactions vs GenerateContent (default thinking)",
    )
    pair(
        "route",
        lambda p: (
            p.transport == "interactions"
            and p.thinking == "default"
            and p.client == "pooled"
        ),
        lambda p: p.transport == "interactions" and p.thinking == "minimal",
        "default vs minimal thinking (Interactions)",
    )
    pair(
        "route",
        lambda p: (
            p.client == "pooled"
            and p.transport == "interactions"
            and p.thinking == "default"
        ),
        lambda p: p.client == "sdk",
        "Jarvis pooled client vs SDK-managed client",
    )
    pair(
        "plan",
        lambda p: p.transport == "interactions" and p.thinking == "default",
        lambda p: p.transport == "generate_content" and p.thinking == "low",
        "production vs GenerateContent+low",
    )
    minimal = [p for p in probes if p.kind == "minimal"]
    if minimal:
        out.append(
            "minimal requests: "
            + "; ".join(
                f"{p.transport} {p.record.get('outcome')} {p.total_ms / 1000:.1f} s"
                for p in minimal
            )
        )
    statuses = [p.record.get("status") for p in probes if p.record.get("status")]
    for code in sorted({s for s in statuses if isinstance(s, int) and s >= 400}):
        out.append(f"HTTP {code} responses: {statuses.count(code)}.")
    late = [
        p for p in probes if p.ok and p.total_ms > PRODUCTION_CALL_DEADLINE_S * 1000
    ]
    if late:
        out.append(
            f"{len(late)} answer(s) arrived only after 8 s (would be cancelled in production)."
        )
    silent = [
        p for p in probes if str(p.record.get("outcome", "")).startswith("no_response")
    ]
    if silent:
        sent = sum(1 for p in silent if "sent_ms" in p.record)
        out.append(
            f"{len(silent)} request(s) got no response within the observation deadline; "
            f"{sent} of them had been fully sent (the provider was not answering)."
        )
    return out


def report(
    env: dict, meta: dict, probes: list[Probe], rec: dict | None, configured: str
) -> str:
    lines = [
        "# Hands planner diagnostic",
        "",
        "Read-only: no voice, Hello, Authority or desktop execution. SDK retries off.",
        "",
        "## Environment",
        "",
    ]
    lines += [f"- {key}: {value}" for key, value in env.items()]
    lines += ["", "## Captured real requests", ""]
    lines += [f"- {key}: {value}" for key, value in meta.items()]
    lines += [
        "",
        "## Measurements",
        "",
        "| # | probe | model | transport | thinking | client | outcome | status | total ms | new conn | tcp | tls | sent | headers | tokens in/out/thought | valid | correct | server-timing |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for index, p in enumerate(probes, 1):
        r = p.record
        usage = r.get("usage") or {}
        tokens = (
            f"{usage.get('input_tokens', '-')}/{usage.get('output_tokens', '-')}/"
            f"{usage.get('reasoning_tokens', '-')}"
        )
        lines.append(
            f"| {index} | {p.name} | {p.model} | {p.transport} | {p.thinking} | {p.client} | "
            f"{r.get('outcome', 'skipped')} | {r.get('status', '-')} | {r.get('total_ms', '-')} | "
            f"{r.get('new_connection', '-')} | {r.get('tcp_ms', '-')} | {r.get('tls_ms', '-')} | "
            f"{r.get('sent_ms', '-')} | {r.get('headers_ms', '-')} | {tokens} | "
            f"{r.get('parse', '-')} | {r.get('correct', '-')} | {r.get('server_timing', '-')} |"
        )
    errors = [(i, p) for i, p in enumerate(probes, 1) if p.record.get("error")]
    if errors:
        lines += ["", "## Provider errors (redacted)", ""]
        lines += [
            f"- #{i} {p.name}: {p.record['error']}"
            + (
                f" | quota scope={p.record.get('quota_scope')} ids={p.record.get('quota_ids')} retry_after={p.record.get('retry_after_s')}"
                if p.record.get("quota_scope")
                else ""
            )
            for i, p in errors
        ]
    lines += ["", "## Findings", ""]
    lines += [f"- {item}" for item in findings(probes, configured)]
    lines += ["", "## Recommendation", ""]
    if rec is None:
        lines.append(
            "No measured configuration answered route AND plan correctly within the "
            "production deadlines. No recommendation file was written; do not change "
            "production. Re-run later to separate a provider incident from a stable "
            "condition, and share this report."
        )
    else:
        lines.append("```json")
        lines.append(json.dumps(rec, indent=2))
        lines.append("```")
        lines.append(
            "Written to planner-recommendation.json. The practical-acceptance launcher "
            "applies it to LAB runs only; production stays unchanged until the owner "
            "adopts it. One sample per configuration: confirm in the acceptance run."
        )
    return "\n".join(lines)


async def run(args) -> int:
    import google.genai
    import httpx

    from jarvis.ai_provider import provider_api_key

    configured = args.model
    env = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "google-genai": getattr(google.genai, "__version__", "?"),
        "httpx": httpx.__version__,
        "configured planner model": configured,
        # With aiohttp installed, the SDK-managed client sends GenerateContent via
        # aiohttp (no phase timings); Interactions always uses httpx.
        "aiohttp installed": _installed("aiohttp"),
        "GOOGLE API key present": "yes" if provider_api_key("gemini") else "NO",
        "proxy variables set": ", ".join(
            name
            for name in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "NO_PROXY",
                "SSL_CERT_FILE",
                "REQUESTS_CA_BUNDLE",
            )
            if os.environ.get(name) or os.environ.get(name.lower())
        )
        or "none",
        "observation deadline": f"{args.observe:.0f} s (production per call: {PRODUCTION_CALL_DEADLINE_S:.0f} s)",
        "pacing": f"{args.interval:.0f} s between requests",
    }
    if env["GOOGLE API key present"] != "yes":
        print("No Gemini API key in this environment; nothing was sent.")
        return 2
    route_request, plan_request, meta = await capture_real_requests(args.goal)
    route_group_indices = meta["app_lifecycle_group"]

    adapters: dict[tuple[str, str, bool], Any] = {}

    def adapter_for(model: str, transport: str, pooled: bool):
        key = (model, transport, pooled)
        if key not in adapters:
            adapters[key] = build_adapter(model, pooled=pooled, transport=transport)
        return adapters[key]

    probe_adapter = adapter_for(configured, "interactions", False)
    alternatives = await available_alternatives(
        probe_adapter, configured, args.alternatives
    )
    env["alternatives measured"] = ", ".join(alternatives) or "none available"
    probes = plan_matrix(configured, alternatives)
    if args.repeat > 1:
        probes = [
            Probe(
                p.name + f" (run {n + 1})",
                p.kind,
                p.model,
                p.transport,
                p.thinking,
                p.client,
            )
            for n in range(args.repeat)
            for p in plan_matrix(configured, alternatives)
        ]
    # Warm pooled connections as production does (HEAD, no quota).
    for model, transport in {
        (p.model, p.transport) for p in probes if p.client == "pooled"
    }:
        await adapter_for(model, transport, True).warm_connection(
            min_interval_seconds=0
        )
    exhausted: set[str] = set()
    for index, probe in enumerate(probes, 1):
        if probe.model in exhausted:
            probe.record = {"outcome": "skipped_daily_quota"}
            continue
        adapter = adapter_for(probe.model, probe.transport, probe.client == "pooled")
        if probe.kind == "minimal":
            call = minimal_call(adapter, probe.transport, probe.model)
        elif probe.kind == "route":
            call = route_call(
                adapter, route_request, probe.thinking, route_group_indices
            )
        else:
            call = plan_call(adapter, plan_request, probe.thinking)
        print(f"[{index}/{len(probes)}] {probe.name} ...", flush=True)
        await run_probe(probe, call, deadline_s=args.observe)
        r = probe.record
        print(
            f"    -> {r.get('outcome')} status={r.get('status', '-')} total={r.get('total_ms')} ms "
            f"sent={r.get('sent_ms', '-')} headers={r.get('headers_ms', '-')} correct={r.get('correct', '-')}",
            flush=True,
        )
        if r.get("quota_scope") == "per_day":
            exhausted.add(probe.model)
        wait = args.interval
        if r.get("retry_after_s"):
            wait = max(wait, min(float(r["retry_after_s"]), 65.0))
        if index < len(probes):
            await asyncio.sleep(wait)
    for adapter in adapters.values():
        try:
            await adapter.aclose()
        except Exception:  # noqa: BLE001, S110 - best-effort close
            pass
    rec = recommend(probes, configured)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_md = args.out_dir / f"planner-diagnostic-{stamp}.md"
    out_md.write_text(report(env, meta, probes, rec, configured), encoding="utf-8")
    out_md.with_suffix(".json").write_text(
        json.dumps(
            {
                "environment": env,
                "captured": meta,
                "probes": [
                    {
                        "name": p.name,
                        "kind": p.kind,
                        "model": p.model,
                        "transport": p.transport,
                        "thinking": p.thinking,
                        "client": p.client,
                        **p.record,
                    }
                    for p in probes
                ],
                "recommendation": rec,
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    rec_path = args.out_dir / "planner-recommendation.json"
    if rec is not None:
        rec_path.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    elif rec_path.exists():
        rec_path.unlink()  # never leave a stale recommendation behind
    print(out_md)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--paid" in argv:
        # Paid mode: JARVIS_GEMINI_PAID_API_KEY only, bounded and cost-approved
        # (see paid_planner_benchmark.py). The free credential is not used.
        argv.remove("--paid")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import paid_planner_benchmark

        return paid_planner_benchmark.main(argv)
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--model", default="gemini-3.5-flash")
    parser.add_argument("--goal", default=GOAL)
    parser.add_argument("--observe", type=float, default=30.0)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--alternatives", type=int, default=2)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args(argv)
    if not 10 <= args.observe <= 60:
        raise SystemExit("--observe must be 10-60 s")
    if args.interval < 4:
        raise SystemExit("--interval below 4 s risks free-tier rate limits")
    if not 0 <= args.alternatives <= 2 or not 1 <= args.repeat <= 3:
        raise SystemExit("--alternatives 0-2, --repeat 1-3")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
