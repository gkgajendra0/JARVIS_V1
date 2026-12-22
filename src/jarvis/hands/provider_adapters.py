"""Approved cloud-provider adapter boundary for JARVIS Hands structured planning."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from jarvis.ai_provider import (
    gemini_credential_ref,
    normalize_ai_provider,
    require_provider_api_key,
    resolve_credential_api_key,
)
from jarvis.chatgpt_plan import (
    ChatGPTPlanError,
    ChatGPTPlanSessionManager,
)
from jarvis.hands.provider_limits import (
    GEMINI_PLANNER_COOLDOWN,
    ProviderCooldown,
    ProviderRateLimited,
    parse_rate_limit,
    planner_cooldown,
)
from jarvis.performance import stages as perf_timing

LOGGER = logging.getLogger(__name__)


class StructuredOutputError(ValueError):
    """Raised when a provider cannot produce validated structured output."""

    response_contract_invalid = True


@dataclass(frozen=True, slots=True)
class StructuredOutputTelemetry:
    """Validated structured output plus provider-observed usage metadata."""

    parsed: BaseModel
    usage: dict[str, int]
    usage_observed: bool
    latency_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.parsed, BaseModel):
            raise TypeError("parsed must be a Pydantic BaseModel")
        normalized_usage: dict[str, int] = {}
        for key, value in self.usage.items():
            normalized_key = str(key).strip().casefold()
            if not normalized_key:
                raise ValueError("usage keys must not be empty")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("usage values must be non-negative integers")
            normalized_usage[normalized_key] = value
        object.__setattr__(self, "usage", normalized_usage)
        if not isinstance(self.usage_observed, bool):
            raise TypeError("usage_observed must be a bool")
        latency = float(self.latency_ms)
        if latency < 0:
            raise ValueError("latency_ms must not be negative")
        object.__setattr__(self, "latency_ms", latency)


def _field(value: Any, name: str) -> Any:
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def _usage_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _record_usage(target: dict[str, int], key: str, value: Any) -> None:
    normalized = _usage_int(value)
    if normalized is not None:
        target[key] = normalized


def _openai_usage(response: Any) -> tuple[dict[str, int], bool]:
    usage = _field(response, "usage")
    if usage is None:
        return {}, False
    result: dict[str, int] = {}
    _record_usage(result, "input_tokens", _field(usage, "input_tokens"))
    _record_usage(result, "output_tokens", _field(usage, "output_tokens"))
    _record_usage(result, "total_tokens", _field(usage, "total_tokens"))
    input_details = _field(usage, "input_tokens_details")
    output_details = _field(usage, "output_tokens_details")
    _record_usage(
        result,
        "cached_input_tokens",
        _field(input_details, "cached_tokens"),
    )
    _record_usage(
        result,
        "reasoning_tokens",
        _field(output_details, "reasoning_tokens"),
    )
    return result, True


THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high"})
GEMINI_API_ORIGIN = "https://generativelanguage.googleapis.com/"
# Planner calls are minutes apart in voice use; httpx's default 5 s keep-alive
# closes the pooled TLS connection between them.
_KEEPALIVE_SECONDS = 120.0
_CONNECTION_STATE: ContextVar[dict[str, Any] | None] = ContextVar(
    "jarvis_provider_connection", default=None
)


_TRACE_PHASES = (
    ("connect_tcp.complete", "tcp_ms"),
    ("start_tls.complete", "tls_ms"),
    ("send_request_body.complete", "sent_ms"),
    ("receive_response_headers.complete", "headers_ms"),
)


def _phase_summary(connection: dict[str, Any]) -> str:
    """``new_connection | tcp_ms | tls_ms | sent_ms | headers_ms`` (or ``-``)."""

    def fmt(key: str) -> str:
        return f"{connection[key]:.0f}" if key in connection else "-"

    return (
        f"new_connection={connection.get('new', 'unknown')} | tcp_ms={fmt('tcp_ms')} | "
        f"tls_ms={fmt('tls_ms')} | sent_ms={fmt('sent_ms')} | "
        f"headers_ms={fmt('headers_ms')}"
    )


def build_gemini_http_client() -> Any:
    """A persistent httpx client that reports whether a request opened a connection."""

    import httpx

    async def trace(event_name: str, info: dict[str, Any]) -> None:
        state = _CONNECTION_STATE.get()
        if state is None:
            return
        # Phase timeline (ms since the request hook) for timeout diagnosis:
        # connect / TLS / request sent / response headers. Names only.
        for suffix, key in _TRACE_PHASES:
            if event_name.endswith(suffix):
                state.setdefault(key, (time.perf_counter() - state["_t0"]) * 1000.0)
        if event_name == "connection.connect_tcp.started":
            state["new"] = True
            state["_started"] = time.perf_counter()
        elif (
            event_name
            in {
                "connection.start_tls.complete",
                "connection.connect_tcp.complete",
            }
            and "_started" in state
        ):
            state["connect_ms"] = (time.perf_counter() - state["_started"]) * 1000.0

    async def on_request(request: Any) -> None:
        state: dict[str, Any] = {"new": False, "_t0": time.perf_counter()}
        _CONNECTION_STATE.set(state)
        request.extensions["trace"] = trace

    from jarvis.voice.gemini_tls import shared_ssl_context

    return httpx.AsyncClient(
        # One prewarmed TLS context: building a new one blocked the voice event
        # loop for ~1 s on the owner PC (22 Dec 2026, mic lag 1,046 ms).
        verify=shared_ssl_context(),
        follow_redirects=True,
        # httpx defaults to a 5 s timeout, unlike google-genai's own client
        # (timeout=None). On 12 Dec 2026 that cut two planner calls at 5.0 s
        # (APITimeoutError). The application deadline (LeaseAwareHandsPlanner,
        # 8 s per call / 11 s first action) is the real bound; these only stop a
        # dead connection from hanging forever.
        timeout=httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0),
        limits=httpx.Limits(
            max_connections=8,
            max_keepalive_connections=4,
            keepalive_expiry=_KEEPALIVE_SECONDS,
        ),
        event_hooks={"request": [on_request]},
    )


def configured_thinking_level(kind: str) -> str | None:
    """``JARVIS_HANDS_{ROUTE,PLAN}_THINKING_LEVEL``; unset keeps the model default."""

    value = os.environ.get(f"JARVIS_HANDS_{kind.upper()}_THINKING_LEVEL", "").strip()
    if not value:
        return None
    value = value.lower()
    if value not in THINKING_LEVELS:
        raise ValueError(f"unsupported Hands {kind} thinking level: {value}")
    return value


# Documented exceptions to the four Gemini 3 thinking levels (ai.google.dev,
# 2026-12-13): "minimal is not supported on Gemini 3.8 Flash" (HTTP 400 observed
# in the owner's free-tier diagnostic).
_UNSUPPORTED_THINKING = {"gemini-3.8-flash": frozenset({"minimal"})}
PAID_THINKING_ENV = "JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL"
PAID_CREDENTIAL_REF = "JARVIS_GEMINI_PAID_API_KEY"


def thinking_level_supported(model: str, level: str | None) -> bool:
    if level is None:
        return True
    return level in THINKING_LEVELS and level not in _UNSUPPORTED_THINKING.get(
        str(model).strip(), frozenset()
    )


def configured_paid_thinking_level() -> str | None:
    """``JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL`` for both paid Hands calls.

    The paid planner may run a different model than the free one, so it never
    inherits the free ``JARVIS_HANDS_*_THINKING_LEVEL`` values (a free-tier
    ``minimal`` would be an HTTP 400 on Gemini 3.8 Flash).
    """

    value = os.environ.get(PAID_THINKING_ENV, "").strip().lower()
    if not value:
        return None
    if value not in THINKING_LEVELS:
        raise ValueError(f"unsupported paid Hands thinking level: {value}")
    return value


PLANNER_TRANSPORTS = frozenset({"interactions", "generate_content"})
PLANNER_TRANSPORT_ENV = "JARVIS_HANDS_PLANNER_TRANSPORT"


def configured_planner_transport() -> str:
    """``JARVIS_HANDS_PLANNER_TRANSPORT``; unset keeps the Interactions API.

    ``generate_content`` sends the identical system prompt, input and JSON schema
    through ``models.generate_content`` instead of ``/v1beta/interactions``. Which
    transport is used is decided from owner-run provider evidence
    (``tools/windows/planner_diagnostic.py``), not by default.
    """

    value = os.environ.get(PLANNER_TRANSPORT_ENV, "").strip().lower()
    if not value:
        return "interactions"
    if value not in PLANNER_TRANSPORTS:
        raise ValueError(f"unsupported Hands planner transport: {value}")
    return value


class _GenerateContentResult:
    """``generate_content`` response in the shape the planner adapter reads."""

    def __init__(self, response: Any) -> None:
        self.output_text = getattr(response, "text", None)
        metadata = getattr(response, "usage_metadata", None)
        self.usage = (
            None
            if metadata is None
            else {
                "total_input_tokens": getattr(metadata, "prompt_token_count", None),
                "total_output_tokens": getattr(
                    metadata, "candidates_token_count", None
                ),
                "total_tokens": getattr(metadata, "total_token_count", None),
                "total_cached_tokens": getattr(
                    metadata, "cached_content_token_count", None
                ),
                "total_thought_tokens": getattr(metadata, "thoughts_token_count", None),
            }
        )


def _gemini_usage(response: Any) -> tuple[dict[str, int], bool]:
    usage = _field(response, "usage")
    if usage is None:
        return {}, False
    result: dict[str, int] = {}
    _record_usage(result, "input_tokens", _field(usage, "total_input_tokens"))
    _record_usage(result, "output_tokens", _field(usage, "total_output_tokens"))
    _record_usage(result, "total_tokens", _field(usage, "total_tokens"))
    _record_usage(
        result,
        "cached_input_tokens",
        _field(usage, "total_cached_tokens"),
    )
    _record_usage(
        result,
        "reasoning_tokens",
        _field(usage, "total_thought_tokens"),
    )
    _record_usage(
        result,
        "tool_use_tokens",
        _field(usage, "total_tool_use_tokens"),
    )
    return result, True


def _with_usage(error: Exception, usage: dict[str, int], observed: bool) -> Exception:
    """An answered-but-unusable response was still billed: keep its token usage
    (counts only, no content) so paid accounting settles the real cost."""

    error.usage = dict(usage)  # type: ignore[attr-defined]
    error.usage_observed = bool(observed)  # type: ignore[attr-defined]
    return error


class StructuredOutputClient(Protocol):
    provider_name: str
    model_name: str

    async def parse(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> BaseModel: ...

    async def parse_with_telemetry(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> StructuredOutputTelemetry: ...


def _openai_reasoning_effort(response_model: type[BaseModel]) -> str:
    """Use classification-grade reasoning for routing, low reasoning for planning."""

    if response_model.__name__ == "HandsRouteSelection":
        return "none"
    return "low"


class OpenAIStructuredOutputClient:
    """OpenAI Responses structured-output adapter for the Hands planner.

    Hands is an interactive voice path. Semantic route selection is a bounded
    classification problem and uses no reasoning; action planning uses low reasoning.
    Correctness remains in JARVIS-owned typed contracts, grounding, Authority, execution
    verification and bounded recovery.
    """

    provider_name = "openai"

    def __init__(self, *, client: Any, model: str) -> None:
        responses = getattr(client, "responses", None)
        if responses is None or not callable(getattr(responses, "parse", None)):
            raise TypeError("client must expose responses.parse")
        self._client = client
        self.model_name = str(model).strip()
        if not self.model_name:
            raise ValueError("Hands planner model must not be empty")

    async def aclose(self):
        await self._client.close()

    async def parse(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> BaseModel:
        result = await self.parse_with_telemetry(
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
        )
        return result.parsed

    async def parse_with_telemetry(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> StructuredOutputTelemetry:
        started = time.perf_counter()
        reasoning_effort = _openai_reasoning_effort(response_model)
        response = await self._client.responses.parse(
            model=self.model_name,
            input=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps(
                        input_payload,
                        ensure_ascii=False,
                        sort_keys=True,
                        default=str,
                    ),
                },
            ],
            reasoning={"effort": reasoning_effort},
            text_format=response_model,
            store=False,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        LOGGER.info(
            "Hands provider parse | provider=openai | model=%s | schema=%s | "
            "reasoning=%s | elapsed_ms=%.1f",
            self.model_name,
            response_model.__name__,
            reasoning_effort,
            elapsed_ms,
        )
        parsed = getattr(response, "output_parsed", None)
        if not isinstance(parsed, response_model):
            raise StructuredOutputError(
                "OpenAI returned no validated Hands planner output"
            )
        usage, usage_observed = _openai_usage(response)
        return StructuredOutputTelemetry(
            parsed=parsed,
            usage=usage,
            usage_observed=usage_observed,
            latency_ms=elapsed_ms,
        )


class ChatGPTPlanStructuredOutputClient:
    """Structured-output client backed by the user's ChatGPT plan allowance."""

    provider_name = "chatgpt_plan"

    def __init__(
        self,
        *,
        session_manager: ChatGPTPlanSessionManager,
        model: str,
    ) -> None:
        self._session_manager = session_manager
        self.model_name = str(model).strip()
        if not self.model_name:
            raise ValueError("ChatGPT plan model must not be empty")

    async def parse(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> BaseModel:
        result = await self.parse_with_telemetry(
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
        )
        return result.parsed

    async def parse_with_telemetry(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> StructuredOutputTelemetry:
        started = time.perf_counter()
        response = await asyncio.to_thread(
            self._session_manager.invoke_structured,
            model=self.model_name,
            instructions=system_prompt,
            input_payload=input_payload,
            schema_name=response_model.__name__,
            schema=response_model.model_json_schema(),
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
        try:
            parsed = response_model.model_validate_json(response.output_text)
        except ValidationError as exc:
            raise StructuredOutputError(
                "ChatGPT plan returned invalid structured output"
            ) from exc
        LOGGER.info(
            "Hands provider parse | provider=chatgpt_plan | model=%s | "
            "schema=%s | elapsed_ms=%.1f",
            self.model_name,
            response_model.__name__,
            elapsed_ms,
        )
        return StructuredOutputTelemetry(
            parsed=parsed,
            usage=response.usage,
            usage_observed=response.usage_observed,
            latency_ms=elapsed_ms,
        )


class FallbackStructuredOutputClient:
    """Prefer ChatGPT-plan inference and use the configured paid provider on failure."""

    provider_name = "chatgpt_plan"

    def __init__(
        self,
        *,
        primary: ChatGPTPlanStructuredOutputClient,
        fallback: StructuredOutputClient,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self.model_name = primary.model_name

    async def parse(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> BaseModel:
        result = await self.parse_with_telemetry(
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
        )
        return result.parsed

    async def parse_with_telemetry(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> StructuredOutputTelemetry:
        try:
            return await self._primary.parse_with_telemetry(
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
            )
        except (ChatGPTPlanError, StructuredOutputError) as exc:
            LOGGER.warning(
                "ChatGPT-plan structured inference unavailable; "
                "falling back to provider=%s | error=%s",
                self._fallback.provider_name,
                type(exc).__name__,
            )
            return await self._fallback.parse_with_telemetry(
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
            )


class GeminiStructuredOutputClient:
    """Gemini Interactions JSON-schema adapter for the Hands planner."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        client: Any,
        model: str,
        max_output_tokens: int | None = None,
        route_thinking_level: str | None = None,
        plan_thinking_level: str | None = None,
        http_client: Any | None = None,
        transport: str = "interactions",
        cooldown: ProviderCooldown | None = None,
    ) -> None:
        if transport not in PLANNER_TRANSPORTS:
            raise ValueError(f"unsupported Hands planner transport: {transport}")
        aio = getattr(client, "aio", None)
        if transport == "interactions":
            interactions = getattr(aio, "interactions", None)
            if interactions is None or not callable(
                getattr(interactions, "create", None)
            ):
                raise TypeError("client must expose aio.interactions.create")
        else:
            models = getattr(aio, "models", None)
            if models is None or not callable(
                getattr(models, "generate_content", None)
            ):
                raise TypeError("client must expose aio.models.generate_content")
        self.transport = transport
        # Per credential/model gate (routed free and paid clients never share one).
        self.cooldown = GEMINI_PLANNER_COOLDOWN if cooldown is None else cooldown
        for level in (route_thinking_level, plan_thinking_level):
            if level is not None and level not in THINKING_LEVELS:
                raise ValueError(f"unsupported Gemini thinking level: {level}")
        # None keeps the model default (unchanged behaviour). Explicit levels are
        # selected only from benchmark evidence (tools/windows/planner_benchmark.py).
        self.route_thinking_level = route_thinking_level
        self.plan_thinking_level = plan_thinking_level
        self._http_client = http_client
        self._last_warm = 0.0
        if max_output_tokens is not None and (
            type(max_output_tokens) is not int or max_output_tokens <= 0
        ):
            raise ValueError("Output bound must be a positive integer")
        self.max_output_tokens = max_output_tokens
        self._client = client
        self.model_name = str(model).strip()
        if not self.model_name:
            raise ValueError("Hands planner model must not be empty")

    async def _create(
        self,
        *,
        input_payload: dict[str, Any],
        system_prompt: str,
        response_model: type[BaseModel],
        bounded: dict[str, Any],
    ) -> Any:
        if self.transport == "generate_content":
            return await self._generate_content(
                input_payload=input_payload,
                system_prompt=system_prompt,
                response_model=response_model,
                bounded=bounded,
            )
        return await self._client.aio.interactions.create(
            model=self.model_name,
            input=json.dumps(
                input_payload,
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            ),
            system_instruction=system_prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": response_model.model_json_schema(),
            },
            store=False,
            **bounded,
        )

    async def _generate_content(
        self,
        *,
        input_payload: dict[str, Any],
        system_prompt: str,
        response_model: type[BaseModel],
        bounded: dict[str, Any],
    ) -> Any:
        from google.genai import types

        generation = dict(bounded.get("generation_config") or {})
        config: dict[str, Any] = {
            "system_instruction": system_prompt,
            "response_mime_type": "application/json",
            "response_json_schema": response_model.model_json_schema(),
        }
        if "max_output_tokens" in generation:
            config["max_output_tokens"] = generation["max_output_tokens"]
        if "thinking_level" in generation:
            config["thinking_config"] = types.ThinkingConfig(
                thinking_level=generation["thinking_level"]
            )
        response = await self._client.aio.models.generate_content(
            model=self.model_name,
            contents=json.dumps(
                input_payload, ensure_ascii=False, sort_keys=True, default=str
            ),
            config=types.GenerateContentConfig(**config),
        )
        return _GenerateContentResult(response)

    async def aclose(self):
        await self._client.aio.aclose()
        if self._http_client is not None:
            await self._http_client.aclose()

    async def warm_connection(self, *, min_interval_seconds: float = 30.0) -> bool:
        """Open (or keep) the pooled TLS connection to the Gemini API host.

        Sends one unauthenticated HEAD to the API origin: no key, no model call, no
        quota. Bounded and rate-limited; failures are ignored (the planner call
        simply opens its own connection, as before).
        """

        if self._http_client is None:
            return False
        now = time.monotonic()
        if now - self._last_warm < min_interval_seconds:
            return False
        self._last_warm = now
        try:
            await self._http_client.head(GEMINI_API_ORIGIN, timeout=3.0)
        except Exception as exc:  # noqa: BLE001 - warm-up is best effort
            LOGGER.info(
                "Hands provider connection warm skipped | %s", type(exc).__name__
            )
            return False
        state = _CONNECTION_STATE.get() or {}
        LOGGER.info(
            "Hands provider connection warm | new_connection=%s",
            state.get("new", "unknown"),
        )
        return True

    async def parse(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> BaseModel:
        result = await self.parse_with_telemetry(
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
        )
        return result.parsed

    async def parse_with_telemetry(
        self,
        *,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
    ) -> StructuredOutputTelemetry:
        started = time.perf_counter()
        is_route = response_model.__name__ == "HandsRouteSelection"
        thinking = self.route_thinking_level if is_route else self.plan_thinking_level
        generation_config: dict[str, Any] = {}
        if self.max_output_tokens is not None:
            generation_config["max_output_tokens"] = self.max_output_tokens
        if thinking is not None:
            generation_config["thinking_level"] = thinking
        bounded = {"generation_config": generation_config} if generation_config else {}
        _CONNECTION_STATE.set(None)
        gate = self.cooldown
        cooldown = gate.remaining_s()
        if cooldown > 0:
            # The provider already said it will refuse: do not send (no quota use,
            # no added latency) and report the remaining wait honestly.
            LOGGER.info(
                "Hands provider request withheld during rate-limit cooldown | "
                "remaining_s=%.1f",
                cooldown,
            )
            last = gate.last
            raise ProviderRateLimited(
                cooldown,
                sent=False,
                quota_scope="unknown" if last is None else last.scope,
            )
        cooldown_epoch = gate.begin()
        try:
            response = await self._create(
                input_payload=input_payload,
                system_prompt=system_prompt,
                response_model=response_model,
                bounded=bounded,
            )
        except BaseException as exc:
            # Where did the call stop? Distinguishes a provider that was still
            # computing (request sent, no headers yet) from connection setup or
            # send problems (13 Dec: six planner calls hit their deadline with no
            # evidence of which).
            connection = _CONNECTION_STATE.get() or {}
            LOGGER.info(
                "Hands provider call ended without a response | outcome=%s | "
                "transport=%s | model=%s | schema=%s | elapsed_ms=%.1f | %s",
                "cancelled"
                if isinstance(exc, asyncio.CancelledError)
                else type(exc).__name__,
                self.transport,
                self.model_name,
                response_model.__name__,
                (time.perf_counter() - started) * 1000,
                _phase_summary(connection),
            )
            if not isinstance(exc, Exception):
                raise
            info = parse_rate_limit(exc, sdk_code=self.transport == "generate_content")
            if info is not None:
                wait = gate.note_rate_limit(info)
                raise ProviderRateLimited(
                    wait, sent=True, quota_scope=info.scope
                ) from exc
            raise
        gate.note_success(cooldown_epoch)
        elapsed_ms = (time.perf_counter() - started) * 1000
        usage, usage_seen = _gemini_usage(response)
        connection = _CONNECTION_STATE.get() or {}
        LOGGER.info(
            "Hands provider parse | provider=gemini | transport=%s | model=%s | "
            "schema=%s | "
            "elapsed_ms=%.1f | thinking_level=%s | input_tokens=%s | "
            "output_tokens=%s | thought_tokens=%s | new_connection=%s | "
            "connect_ms=%s | sent_ms=%s | headers_ms=%s",
            self.transport,
            self.model_name,
            response_model.__name__,
            elapsed_ms,
            thinking or "default",
            usage.get("input_tokens", "-") if usage_seen else "-",
            usage.get("output_tokens", "-") if usage_seen else "-",
            usage.get("reasoning_tokens", "-") if usage_seen else "-",
            connection.get("new", "unknown"),
            f"{connection['connect_ms']:.1f}" if "connect_ms" in connection else "-",
            f"{connection['sent_ms']:.0f}" if "sent_ms" in connection else "-",
            f"{connection['headers_ms']:.0f}" if "headers_ms" in connection else "-",
        )
        perf_timing.record("provider_call", elapsed_ms)
        output_text = getattr(response, "output_text", None)
        if not isinstance(output_text, str) or not output_text.strip():
            raise _with_usage(
                StructuredOutputError(
                    "Gemini returned no structured Hands planner output"
                ),
                usage,
                usage_seen,
            )
        try:
            parsed = response_model.model_validate_json(output_text)
        except ValidationError as exc:
            raise _with_usage(
                StructuredOutputError("Gemini returned invalid Hands planner output"),
                usage,
                usage_seen,
            ) from exc
        usage, usage_observed = _gemini_usage(response)
        return StructuredOutputTelemetry(
            parsed=parsed,
            usage=usage,
            usage_observed=usage_observed,
            latency_ms=elapsed_ms,
        )


class RoutedStructuredOutputClient:
    """Inference-only adapter; ModelRouter remains the sole target selector."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        routing_runtime,
        role,
        model,
        max_output_tokens=4096,
        free_output_tokens=None,
        chatgpt_plan_model=None,
        pooled_connection=False,
    ):
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError(
                "Paid structured output requires an explicit positive bound"
            )
        self.runtime = routing_runtime
        self.role = role
        self.provider_name = (
            "chatgpt_plan" if chatgpt_plan_model is not None else "gemini"
        )
        self.model_name = chatgpt_plan_model or model
        self.max_output_tokens = max_output_tokens
        self.free_output_tokens = free_output_tokens
        self.pooled_connection = bool(pooled_connection)
        self.router = routing_runtime.router_for(
            role, model, chatgpt_plan_model=chatgpt_plan_model
        )

    def _gemini_targets(self):
        return tuple(
            t for t in self.router.target_registry.all() if t.provider_id == "gemini"
        )

    async def warm_connection(self, *, min_interval_seconds: float = 30.0) -> bool:
        """Warm the pooled connection of each routed Gemini client (free and, when
        configured, paid): an unauthenticated HEAD, never a model call or quota."""

        if not self.pooled_connection:
            return False
        from jarvis.model_routing.invoker import ROUTED_POOLED_CONNECTION

        token = ROUTED_POOLED_CONNECTION.set(True)
        warmed = False
        try:
            for target in self._gemini_targets():
                try:
                    adapter = self.router.adapter_registry.require(target.adapter_id)
                    # Built off the voice event loop (TLS contexts, SDK client).
                    off_loop = getattr(adapter, "client_for_off_loop", None)
                    client = (
                        await off_loop(target, max_output_tokens=self.max_output_tokens)
                        if callable(off_loop)
                        else adapter._client_for(
                            target, max_output_tokens=self.max_output_tokens
                        )
                    )
                    warm = getattr(client, "warm_connection", None)
                    if callable(warm):
                        warmed = (
                            bool(await warm(min_interval_seconds=min_interval_seconds))
                            or warmed
                        )
                except Exception as exc:  # noqa: BLE001 - warm-up is best effort
                    LOGGER.info(
                        "Routed planner warm skipped | slot=%s | %s",
                        "paid"
                        if target.credential_ref == "JARVIS_GEMINI_PAID_API_KEY"
                        else "free",
                        type(exc).__name__,
                    )
        finally:
            ROUTED_POOLED_CONNECTION.reset(token)
        return warmed

    async def parse(self, **kwargs):
        return (await self.parse_with_telemetry(**kwargs)).parsed

    async def parse_with_telemetry(
        self,
        *,
        system_prompt,
        input_payload,
        response_model,
        scope_id=None,
        operation_id=None,
        before_dispatch=None,
    ):
        from jarvis.model_routing.models import (
            EvidenceSizeClass,
            LocalityRequirement,
            PrivacyClass,
            ScopedRoutingRequest,
        )
        from jarvis.model_routing.pricing import PaidExposure

        scope_id = scope_id or str(uuid4())
        scope_kind = "hands" if self.role == "hands" else "memory"
        operation_id = operation_id or str(uuid4())
        request_id = (
            "inference:"
            + hashlib.sha256(
                f"{scope_kind}|{scope_id}|{operation_id}|{self.role}".encode()
            ).hexdigest()
        )
        targets = self.router.target_registry.all()
        primary = next((t for t in targets if t.provider_id == "chatgpt_plan"), None)
        if primary is None:
            primary = next(
                t for t in targets if t.credential_ref == gemini_credential_ref("free")
            )
        wire_bytes = (
            len(
                (
                    system_prompt
                    + json.dumps(
                        input_payload, ensure_ascii=False, sort_keys=True, default=str
                    )
                    + json.dumps(response_model.model_json_schema(), ensure_ascii=False)
                ).encode()
            )
            + 1024
        )
        request = ScopedRoutingRequest(
            routing_request_id=request_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            task_kind=self.role,
            strategy_key="engineering_stage",
            strategy_version=1,
            required_capabilities=primary.capabilities,
            privacy_class=PrivacyClass.STANDARD,
            locality_requirement=LocalityRequirement.ANY,
            estimated_context_tokens=max(1, (wire_bytes - 1024 + 3) // 4),
            evidence_size_class=EvidenceSizeClass.SMALL,
            recent_progress_signals=(),
            recent_failure_signals=(),
            latency_preference="balanced",
            cost_preference="low",
            affinity_key=f"{scope_kind}:{scope_id}",
            routing_features={"affinity_target_id": primary.target_id},
        )
        exposure = PaidExposure(
            usage_bounds={
                "input_tokens": wire_bytes,
                "output_tokens": self.max_output_tokens,
            },
            scope_kind=scope_kind,
            scope_id=scope_id,
        )
        from jarvis.model_routing.invoker import ROUTED_POOLED_CONNECTION

        token = ROUTED_POOLED_CONNECTION.set(self.pooled_connection)
        try:
            return await self._invoke(
                request=request,
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
                exposure=exposure,
                before_dispatch=before_dispatch,
                scope_kind=scope_kind,
            )
        finally:
            ROUTED_POOLED_CONNECTION.reset(token)

    async def _invoke(
        self,
        *,
        request,
        system_prompt,
        input_payload,
        response_model,
        exposure,
        before_dispatch,
        scope_kind,
    ):
        return await self.runtime.invoker.invoke_scoped_structured(
            router=self.router,
            request=request,
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
            exposure=exposure,
            free_output_tokens=self.free_output_tokens,
            before_dispatch=before_dispatch,
            **(
                {"free_attempt_timeout_seconds": timeout}
                if scope_kind == "hands"
                and (
                    timeout := getattr(
                        getattr(self.runtime, "config", None),
                        "free_attempt_timeout_seconds",
                        None,
                    )
                )
                is not None
                else {}
            ),
        )


def prewarm_planner_sdk() -> str:
    """Import what the first planner client construction imports lazily.

    ``google.genai.Client.interactions`` imports the Interactions client on first
    access (google-genai 2.22.0): 0.7-1.6 s of import work that otherwise runs on
    the voice event loop at wake. No client, key or network is involved here.
    """

    try:
        from google.genai._gaos import google_genai  # noqa: F401
    except ImportError:
        return "interactions_unavailable"
    return "ready"


def build_structured_output_client(
    *,
    provider: str,
    model: str,
    provider_retries: bool = True,
    pooled_connection: bool = False,
    credential_ref: str | None = None,
    max_output_tokens: int | None = None,
) -> StructuredOutputClient:
    """Build one Hands planner client inside the approved SDK-import boundary."""

    normalized_provider = normalize_ai_provider(provider)
    model_name = str(model).strip()
    if not model_name:
        raise ValueError("Hands planner model must not be empty")
    api_key = (
        require_provider_api_key(normalized_provider, purpose="Hands semantic planning")
        if credential_ref is None
        else resolve_credential_api_key(normalized_provider, credential_ref)
    )
    if max_output_tokens is not None and (
        type(max_output_tokens) is not int or max_output_tokens <= 0
    ):
        raise ValueError("Output bound must be a positive integer")
    if max_output_tokens is not None and normalized_provider != "gemini":
        raise ValueError("This bounded credential path requires Gemini")

    if not isinstance(provider_retries, bool):
        raise TypeError("provider_retries must be a boolean")

    if normalized_provider == "openai":
        from openai import AsyncOpenAI

        client_kwargs: dict[str, Any] = {"api_key": api_key}
        if not provider_retries:
            client_kwargs["max_retries"] = 0
        return OpenAIStructuredOutputClient(
            client=AsyncOpenAI(**client_kwargs),
            model=model_name,
        )

    if normalized_provider == "gemini":
        from google import genai

        # The pooled client (long keep-alive + connection telemetry) is only for
        # the long-lived voice event loop; other callers keep the SDK's own client,
        # because a pooled connection must not be reused across event loops.
        http_client = build_gemini_http_client() if pooled_connection else None
        from jarvis.voice.gemini_tls import shared_ssl_context

        context = shared_ssl_context()
        # google-genai otherwise builds up to three TLS contexts per client.
        http_options: dict[str, Any] = {
            "client_args": {"verify": context},
            "async_client_args": {"verify": context, "ssl": context},
        }
        if http_client is not None:
            http_options["httpx_async_client"] = http_client
        if not provider_retries:
            http_options["retry_options"] = {"attempts": 0}
        client_kwargs: dict[str, Any] = {"api_key": api_key}
        if http_options:
            client_kwargs["http_options"] = http_options
        if credential_ref == PAID_CREDENTIAL_REF:
            paid_level = configured_paid_thinking_level()
            route_level = plan_level = paid_level
        else:
            route_level = configured_thinking_level("route")
            plan_level = configured_thinking_level("plan")
        for level in (route_level, plan_level):
            if not thinking_level_supported(model_name, level):
                raise ValueError(
                    f"thinking level {level} is not supported on {model_name}"
                )
        gemini_client = genai.Client(**client_kwargs)
        if not provider_retries:
            # Pinned Interactions resource normalizes attempts=0 back to its default.
            # The nullable resource policy is the effective no-retry switch.
            gemini_client.aio.interactions.sdk_configuration.retry_config = None
        return GeminiStructuredOutputClient(
            client=gemini_client,
            model=model_name,
            max_output_tokens=max_output_tokens,
            route_thinking_level=route_level,
            plan_thinking_level=plan_level,
            http_client=http_client,
            transport=configured_planner_transport(),
            cooldown=planner_cooldown(credential_ref, model_name),
        )

    raise AssertionError(f"Unhandled Hands planner provider: {normalized_provider}")


def build_chatgpt_plan_structured_output_client(
    *,
    model: str,
    fallback_provider: str | None = None,
    fallback_model: str | None = None,
    session_manager: ChatGPTPlanSessionManager | None = None,
    provider_retries: bool = True,
) -> StructuredOutputClient:
    """Build ChatGPT-plan primary structured inference with optional paid fallback."""

    model_name = str(model).strip()
    if not model_name:
        raise ValueError("ChatGPT plan model must not be empty")
    primary = ChatGPTPlanStructuredOutputClient(
        session_manager=session_manager or ChatGPTPlanSessionManager(),
        model=model_name,
    )
    if fallback_provider is None:
        return primary
    fallback_name = str(fallback_model or "").strip()
    if not fallback_name:
        raise ValueError("fallback_model is required with fallback_provider")
    fallback = build_structured_output_client(
        provider=fallback_provider,
        model=fallback_name,
        provider_retries=provider_retries,
    )
    return FallbackStructuredOutputClient(primary=primary, fallback=fallback)
