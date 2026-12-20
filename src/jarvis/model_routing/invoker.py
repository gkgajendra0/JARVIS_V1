"""Provider-neutral model invocation boundary for routed background reasoning."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel

from jarvis.ai_provider import (
    gemini_credential_ref,
    require_provider_api_key,
    resolve_target_api_key,
)
from jarvis.chatgpt_plan import ChatGPTPlanSessionManager
from jarvis.hands.provider_adapters import (
    StructuredOutputClient,
    StructuredOutputTelemetry,
    build_chatgpt_plan_structured_output_client,
    build_structured_output_client,
)
from jarvis.model_routing.budget import PaidBudgetDenied, PaidOutcomeUnknown
from jarvis.model_routing.local_residency import LocalModelResidencyManager
from jarvis.model_routing.models import ModelTarget
from jarvis.model_routing.ollama import OllamaStructuredOutputAdapter
from jarvis.model_routing.pricing import PaidExposure
from jarvis.model_routing.registry import ModelAdapterRegistry

LOGGER = logging.getLogger(__name__)


def _required_text(value: object, *, field: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


@dataclass(frozen=True, slots=True)
class ModelInvocationContext:
    work_id: str
    routing_request_id: str
    decision_id: str
    attempt_id: str
    correlation_key: str

    def __post_init__(self) -> None:
        for field_name in (
            "work_id",
            "routing_request_id",
            "decision_id",
            "attempt_id",
            "correlation_key",
        ):
            object.__setattr__(
                self,
                field_name,
                _required_text(getattr(self, field_name), field=field_name),
            )


@dataclass(frozen=True, slots=True)
class ScopedModelInvocationContext:
    scope_kind: str
    scope_id: str
    routing_request_id: str
    decision_id: str
    attempt_id: str
    correlation_key: str

    def __post_init__(self):
        if self.scope_kind not in {"voice", "hands", "memory"}:
            raise ValueError("Invalid invocation scope")
        for name in (
            "scope_id",
            "routing_request_id",
            "decision_id",
            "attempt_id",
            "correlation_key",
        ):
            _required_text(getattr(self, name), field=name)


# Recorded free-attempt outcomes that admit exactly one paid Hands attempt in the
# same invocation (no persistent pressure).
HANDS_ONE_SHOT_FAILURE_CLASSES = frozenset(
    {
        "service_unavailable_http_503",
        "hands_free_attempt_timeout",
        "hands_free_service_unavailable",
        "hands_free_provider_server_error",
        "hands_free_connection_lost",
        "hands_free_response_contract_invalid",
    }
)


_HANDS_UNUSABLE_FREE_KINDS = frozenset(
    {
        "service_unavailable",
        "provider_server_error",
        "connection_lost",
        "response_contract_invalid",
        "timeout",
    }
)


def _hands_free_unusable(target, pressure, now: float) -> bool:
    """Hands only: the paired free target is in an active non-quota cooldown.

    The router then excludes free; without this, Hands would have no usable
    target at all (paid demanded quota evidence). The paid attempt stays bounded
    by the same reservation, caps and once-only invocation rules.
    """

    from jarvis.model_routing.eligibility import TargetHealthEligibility

    return (
        "hands_planning" in target.capabilities
        and pressure is not None
        and pressure.state is TargetHealthEligibility.COOLDOWN
        and pressure.last_failure_kind in _HANDS_UNUSABLE_FREE_KINDS
        and pressure.cooldown_until_epoch is not None
        and now < pressure.cooldown_until_epoch
    )


class FreeAttemptDeadlineExceeded(RuntimeError):
    """The bounded free Hands attempt did not answer in time (no provider status)."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        super().__init__(f"free attempt deadline exceeded after {seconds:.1f}s")


_PLANNING_FAILURE_KINDS = {
    "timeout": "timeout",
    "rate_limited": "rate_limited",
    "quota_exhausted": "rate_limited",
    "service_unavailable": "unavailable",
    "provider_server_error": "unavailable",
    "connection_lost": "unavailable",
    "response_contract_invalid": "invalid_response",
    "request_rejected": "rejected",
}


class RoutedInferenceFailure(RuntimeError):
    def __init__(self, failure):
        self.failure = failure
        # Content-free classification the Hands planner reports and logs.
        self.failure_kind = _PLANNING_FAILURE_KINDS.get(failure.kind.value, "failed")
        super().__init__(f"Routed inference unavailable: {failure.kind.value}")


StructuredClientFactory = Callable[[str, str], StructuredOutputClient]


# Set by the Hands routed client running on the long-lived voice event loop: the
# routed free/paid planner clients then use the same pooled keep-alive TLS
# connection as the direct planner (the paid benchmark measured pooled clients;
# SDK-managed clients drop idle connections after ~5 s, so each voice command
# minutes apart paid a new TCP+TLS handshake). Keyed by event loop: a pooled
# connection is never reused across loops.
ROUTED_POOLED_CONNECTION: ContextVar[bool] = ContextVar(
    "jarvis_routed_pooled_connection", default=False
)


def _loop_token(loop) -> str:
    """Stable identity of one event loop (``id()`` can be reused after a loop is
    garbage-collected; a pooled connection must never outlive its loop)."""

    token = getattr(loop, "_jarvis_pool_token", None)
    if token is None:
        token = uuid.uuid4().hex
        loop._jarvis_pool_token = token
    return token


def _default_client_factory(
    provider: str,
    model: str,
    *,
    credential_ref: str | None = None,
    max_output_tokens: int | None = None,
    pooled_connection: bool = False,
) -> StructuredOutputClient:
    options = {}
    if pooled_connection:
        options["pooled_connection"] = True
    if credential_ref is not None:
        options["credential_ref"] = credential_ref
    if max_output_tokens is not None:
        options["max_output_tokens"] = max_output_tokens
    return build_structured_output_client(
        provider=provider,
        model=model,
        provider_retries=False,
        **options,
    )


class StructuredOutputModelAdapter:
    """Invoke one provider family; routing remains entirely outside this adapter."""

    def __init__(
        self,
        *,
        adapter_id: str,
        provider_id: str,
        client_factory: StructuredClientFactory = _default_client_factory,
        target_client_factory: Callable | None = None,
    ) -> None:
        self.adapter_id = _required_text(adapter_id, field="adapter_id").casefold()
        self.provider_id = _required_text(provider_id, field="provider_id").casefold()
        self._client_factory = client_factory
        self._target_client_factory = target_client_factory
        self._clients: dict[tuple, StructuredOutputClient] = {}

    async def aclose(self):
        clients = tuple(
            {id(client): client for client in self._clients.values()}.values()
        )
        self._clients.clear()
        for client in clients:
            close = getattr(client, "aclose", None)
            if callable(close):
                try:
                    await close()
                except Exception:  # noqa: BLE001 - cleanup continues without private provider bodies
                    logging.getLogger(__name__).warning(
                        "Routed provider client cleanup unavailable"
                    )

    def _client_key(
        self, target: ModelTarget, max_output_tokens: int | None
    ) -> tuple[tuple, bool, bool]:
        """Cache key, pooled flag and default-factory flag for one target (on loop)."""

        if target.adapter_id != self.adapter_id:
            raise ValueError("target adapter_id does not match invocation adapter")
        if target.provider_id != self.provider_id:
            raise ValueError("target provider_id does not match invocation adapter")
        default = self._client_factory is _default_client_factory
        generation = None
        if default:
            key = (
                require_provider_api_key(
                    target.provider_id, purpose="routed model invocation"
                )
                if target.registry_version == 1 and target.credential_ref is None
                else resolve_target_api_key(target)
            )
            generation = hashlib.sha256(key.encode()).digest()
        pooled = default and ROUTED_POOLED_CONNECTION.get()
        cache_key = (
            target.target_id,
            target.model_id,
            target.credential_ref,
            target.registry_version,
            generation,
            max_output_tokens,
        )
        if pooled:
            try:
                cache_key += ("pooled", _loop_token(asyncio.get_running_loop()))
            except RuntimeError:
                pooled = False
        return cache_key, pooled, default

    def _construct_client(
        self,
        target: ModelTarget,
        max_output_tokens: int | None,
        *,
        pooled: bool,
        default: bool,
    ) -> StructuredOutputClient:
        if self._target_client_factory is not None:
            return self._target_client_factory(
                target=target, max_output_tokens=max_output_tokens
            )
        if default:
            return self._client_factory(
                target.provider_id,
                target.model_id,
                credential_ref=target.credential_ref,
                max_output_tokens=max_output_tokens,
                **({"pooled_connection": True} if pooled else {}),
            )
        if (
            target.credential_ref == "JARVIS_GEMINI_PAID_API_KEY"
            or max_output_tokens is not None
        ):
            raise PaidBudgetDenied(
                "Legacy client factory cannot attest Paid credential/output bounds"
            )
        return self._client_factory(target.provider_id, target.model_id)

    @staticmethod
    def _checked(client: StructuredOutputClient, target: ModelTarget):
        if client.provider_name.strip().casefold() != target.provider_id:
            raise ValueError("structured client provider does not match target")
        if client.model_name.strip() != target.model_id:
            raise ValueError("structured client model does not match target")
        return client

    def _client_for(
        self, target: ModelTarget, *, max_output_tokens: int | None = None
    ) -> StructuredOutputClient:
        cache_key, pooled, default = self._client_key(target, max_output_tokens)
        client = self._clients.get(cache_key)
        if client is None:
            client = self._construct_client(
                target, max_output_tokens, pooled=pooled, default=default
            )
            self._clients[cache_key] = client
        return self._checked(client, target)

    async def client_for_off_loop(
        self, target: ModelTarget, *, max_output_tokens: int | None = None
    ) -> StructuredOutputClient:
        """The same cached client as ``_client_for``, constructed in a worker thread.

        Construction builds several TLS contexts (certificate loading) and the
        SDK client: 60-130 ms here and 433 ms on the Windows CI runner even
        after the SDK prewarm. The wake-time warm-up must not spend that on the
        voice event loop. The cache key (including the pooled loop token) is
        still computed on the loop, so the result is the identical cache entry.
        """

        cache_key, pooled, default = self._client_key(target, max_output_tokens)
        client = self._clients.get(cache_key)
        if client is None:
            built = await asyncio.to_thread(
                self._construct_client,
                target,
                max_output_tokens,
                pooled=pooled,
                default=default,
            )
            client = self._clients.setdefault(cache_key, built)
        return self._checked(client, target)

    async def invoke_structured(
        self,
        *,
        target: ModelTarget,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
        request_context: ModelInvocationContext,
    ) -> BaseModel:
        result = await self.invoke_structured_with_telemetry(
            target=target,
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
            request_context=request_context,
        )
        return result.parsed

    async def invoke_structured_with_telemetry(
        self,
        *,
        target: ModelTarget,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
        request_context: ModelInvocationContext | ScopedModelInvocationContext,
        max_output_tokens: int | None = None,
    ) -> StructuredOutputTelemetry:
        if not isinstance(target, ModelTarget):
            raise TypeError("target must be a ModelTarget")
        if not isinstance(
            request_context, (ModelInvocationContext, ScopedModelInvocationContext)
        ):
            raise TypeError("request_context must be a ModelInvocationContext")
        client = self._client_for(target, max_output_tokens=max_output_tokens)
        telemetry = getattr(client, "parse_with_telemetry", None)
        if callable(telemetry):
            result = await telemetry(
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
            )
            if not isinstance(result, StructuredOutputTelemetry):
                raise TypeError("provider telemetry method returned unexpected type")
            return result

        started = time.perf_counter()
        parsed = await client.parse(
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
        )
        return StructuredOutputTelemetry(
            parsed=parsed,
            usage={},
            usage_observed=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )


class ModelInvoker:
    """Dispatch to the adapter for an already-selected target."""

    def __init__(
        self,
        adapter_registry: ModelAdapterRegistry,
        *,
        paid_budget=None,
        pricing=None,
        clock=time.time,
    ) -> None:
        if not isinstance(adapter_registry, ModelAdapterRegistry):
            raise TypeError("adapter_registry must be a ModelAdapterRegistry")
        self._adapters = adapter_registry
        self.paid_budget = paid_budget
        self.pricing = pricing
        self._clock = clock

    async def invoke_structured(
        self,
        *,
        target: ModelTarget,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
        request_context: ModelInvocationContext | ScopedModelInvocationContext,
        exposure: PaidExposure | None = None,
    ) -> BaseModel:
        result = await self.invoke_structured_with_telemetry(
            target=target,
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
            request_context=request_context,
            exposure=exposure,
        )
        return result.parsed

    async def invoke_structured_with_telemetry(
        self,
        *,
        target,
        system_prompt,
        input_payload,
        response_model,
        request_context,
        exposure=None,
        max_output_tokens=None,
    ) -> StructuredOutputTelemetry:
        if target.credential_ref != "JARVIS_GEMINI_PAID_API_KEY":
            return await self._dispatch_structured(
                target=target,
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
                request_context=request_context,
                max_output_tokens=max_output_tokens,
            )
        if (
            target.provider_id != "gemini"
            or self.paid_budget is None
            or (self.paid_budget.config.budget_enforced and self.pricing is None)
            or not isinstance(exposure, PaidExposure)
        ):
            raise PaidBudgetDenied(
                "Paid inference requires a governor, reviewed pricing and bounded exposure"
            )
        scope = (
            ("work", request_context.work_id)
            if isinstance(request_context, ModelInvocationContext)
            else (request_context.scope_kind, request_context.scope_id)
        )
        if (exposure.scope_kind, exposure.scope_id) != scope:
            raise PaidBudgetDenied("Paid exposure does not match invocation identity")
        if self.paid_budget.store.credential_blocked(target.credential_ref):
            raise PaidBudgetDenied("Paid credential is unavailable")
        free_id = target.target_id.replace(".gemini.paid.", ".gemini.free.")
        pressure = self.paid_budget.store.get_health(free_id)
        hands_503_admitted = False
        if (
            isinstance(request_context, ScopedModelInvocationContext)
            and request_context.scope_kind == "hands"
            and "hands_planning" in target.capabilities
        ):
            attempts = self.paid_budget.store.list_scoped_attempts(
                request_context.decision_id
            )
            hands_503_admitted = bool(attempts) and (
                attempts[-1].target_id == free_id
                and attempts[-1].failure_class in HANDS_ONE_SHOT_FAILURE_CLASSES
                and attempts[-1].scope_id == request_context.scope_id
                and request_context.attempt_id
                == f"{request_context.decision_id}:{attempts[-1].attempt_ordinal + 1}"
            )
        if not hands_503_admitted and (
            pressure is None
            or (
                pressure.last_failure_kind not in {"quota_exhausted", "rate_limited"}
                and not _hands_free_unusable(target, pressure, float(self._clock()))
            )
        ):
            raise PaidBudgetDenied(
                "No eligible Free pressure authorizes Paid admission"
            )
        if set(exposure.usage_bounds) != {"input_tokens", "output_tokens"}:
            raise PaidBudgetDenied(
                "Structured Paid inference requires priced text-only bounds"
            )
        # A UTF-8 byte bound conservatively covers text tokens; include schema/envelope.
        wire_bytes = (
            len(
                (
                    system_prompt
                    + json.dumps(
                        input_payload, ensure_ascii=False, sort_keys=True, default=str
                    )
                    + json.dumps(response_model.model_json_schema(), ensure_ascii=False)
                ).encode("utf-8")
            )
            + 1024
        )
        if exposure.usage_bounds["input_tokens"] < wire_bytes:
            raise PaidBudgetDenied(
                "Input exposure is smaller than the complete request envelope"
            )
        if sum(exposure.usage_bounds.values()) > target.max_context_tokens:
            raise PaidBudgetDenied("Paid exposure exceeds target context limit")
        if not self.paid_budget.config.budget_enforced:
            if not self.paid_budget.config.enabled:
                raise PaidBudgetDenied("Paid fallback is disabled")
            return await self._dispatch_structured(
                target=target,
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
                request_context=request_context,
                max_output_tokens=max_output_tokens
                or exposure.usage_bounds.get("output_tokens"),
            )
        adapter = self._adapters.require(target.adapter_id)
        if not isinstance(adapter, StructuredOutputModelAdapter):
            raise PaidBudgetDenied("Adapter cannot attest bounded Paid output")
        bound = exposure.usage_bounds["output_tokens"]
        pricing = self.pricing(target) if callable(self.pricing) else self.pricing
        if pricing is None:
            raise PaidBudgetDenied("Reviewed price for selected target unavailable")
        reservation = self.paid_budget.reserve(
            invocation_id=request_context.attempt_id,
            target=target,
            exposure=exposure,
            pricing=pricing,
        )
        try:
            adapter._client_for(target, max_output_tokens=bound)
        except BaseException:
            self.paid_budget.cancel_unsent(reservation.reservation_id)
            raise
        self.paid_budget.mark_dispatched(reservation.reservation_id)
        try:
            result = await self._dispatch_structured(
                target=target,
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
                request_context=request_context,
                max_output_tokens=bound,
            )
        except BaseException as exc:
            from jarvis.provider_resilience import (
                gemini_confirmed_unbilled_rejection,
                provider_error_summary,
            )

            if gemini_confirmed_unbilled_rejection(exc):
                # The provider RECEIVED the request and answered HTTP 400/500,
                # which it documents as not charged. Settle at zero with that
                # evidence instead of leaving an uncertain reservation that would
                # block every later paid request. Timeouts, dropped connections
                # and every other status stay uncertain (below).
                summary = provider_error_summary(exc)
                LOGGER.info(
                    "Paid request rejected by provider (unbilled) | status=%s | "
                    "provider_status=%s | message=%s",
                    summary.get("http_status"),
                    summary.get("provider_status", "-"),
                    summary.get("message", "-"),
                )
                self.paid_budget.settle(
                    reservation_id=reservation.reservation_id,
                    usage={"input_tokens": 0, "output_tokens": 0},
                    usage_complete=True,
                    event_id=request_context.attempt_id + ":provider_rejected",
                    evidence={
                        "basis": "received_http_status_documented_unbilled",
                        "http_status": summary.get("http_status"),
                        "provider_status": summary.get("provider_status"),
                        "source": "ai.google.dev/gemini-api/docs/billing",
                    },
                )
                raise
            # An answered but unusable response (HTTP 200, invalid structure) is
            # billed: settle its observed usage. Without complete usage the
            # reservation stays fully counted and the budget needs reconciliation.
            usage, complete = _paid_structured_usage(
                SimpleNamespace(
                    usage={
                        k: v
                        for k, v in dict(getattr(exc, "usage", None) or {}).items()
                        if type(v) is int and v >= 0
                    },
                    usage_observed=getattr(exc, "usage_observed", False) is True,
                )
            )
            self.paid_budget.settle(
                reservation_id=reservation.reservation_id,
                usage=usage if complete else {},
                usage_complete=complete,
                event_id=request_context.attempt_id
                + (":invalid_response" if complete else ":unavailable"),
            )
            raise
        usage, complete = _paid_structured_usage(result)
        self.paid_budget.settle(
            reservation_id=reservation.reservation_id,
            usage=usage,
            usage_complete=complete,
            event_id=request_context.attempt_id + ":result",
        )
        return result

    async def invoke_scoped_structured(
        self,
        *,
        router,
        request,
        system_prompt,
        input_payload,
        response_model,
        exposure,
        free_output_tokens=None,
        before_dispatch=None,
        free_attempt_timeout_seconds=None,
    ):
        from jarvis.chatgpt_plan import ChatGPTPlanError
        from jarvis.model_routing.cost import estimate_usage_cost_usd
        from jarvis.model_routing.eligibility import TargetHealthEligibility
        from jarvis.model_routing.gemini import (
            GeminiFallbackConfig,
            gemini_one_shot_fallback,
            gemini_paid_fallback_allowed,
        )
        from jarvis.model_routing.health import (
            HealthAction,
            TargetHealthRecord,
            apply_provider_failure,
        )
        from jarvis.model_routing.models import (
            ResponseContractResult,
            RoutingAttemptKind,
            ScopedRoutingAttempt,
            ScopedRoutingRequest,
        )
        from jarvis.provider_resilience import (
            ProviderFailureKind,
            classify_provider_failure,
        )

        if (
            not isinstance(request, ScopedRoutingRequest)
            or not isinstance(exposure, PaidExposure)
            or (request.scope_kind, request.scope_id)
            != (exposure.scope_kind, exposure.scope_id)
        ):
            raise ValueError("Scoped request and exposure identities must match")
        selection = router.route(request)
        store = router.routing_store
        decision = selection.decision
        registry = selection.registry or router.target_registry
        binding = hashlib.sha256(
            json.dumps(
                {
                    "prompt": system_prompt,
                    "payload": input_payload,
                    "schema": response_model.model_json_schema(),
                    "exposure": exposure.to_payload(),
                },
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            ).encode()
        ).hexdigest()
        if not store.claim_scoped_invocation(
            decision_id=decision.decision_id, binding_digest=binding
        ):
            raise PaidOutcomeUnknown(
                "Scoped inference already dispatched or outcome unknown; automatic replay blocked"
            )
        previous_failure = None
        previous_target = None
        total_limit = min(3, decision.fallback_budget + 1)
        pending = list(enumerate(decision.ordered_target_ids[:total_limit], 1))
        ordinal = 0
        retry_used = False
        while pending and ordinal < total_limit + 1:
            visit, target_id = pending.pop(0)
            ordinal += 1
            target = registry.require(target_id)
            now = float(self._clock())
            if target.credential_ref == "JARVIS_GEMINI_PAID_API_KEY":
                free = next(
                    (
                        t
                        for t in registry.all()
                        if t.target_id
                        == target.target_id.replace(".gemini.paid.", ".gemini.free.")
                    ),
                    None,
                )
                pressure = None if free is None else store.get_health(free.target_id)
                if previous_failure is not None:
                    eligible = gemini_paid_fallback_allowed(
                        previous_failure, source_target=previous_target
                    )
                else:
                    eligible = (
                        pressure is not None
                        and pressure.state is TargetHealthEligibility.COOLDOWN
                        and (
                            pressure.last_failure_kind
                            in {"quota_exhausted", "rate_limited"}
                            or _hands_free_unusable(target, pressure, now)
                        )
                    )
                if not eligible:
                    raise PaidBudgetDenied(
                        "Selected Paid target has no eligible Free pressure"
                    )
            lease = None
            health = store.get_health(target_id)
            if (
                target.provider_id == "gemini"
                and target.credential_ref == gemini_credential_ref("free")
                and health is not None
                and health.state is TargetHealthEligibility.COOLDOWN
            ):
                lease = store.claim_free_recovery(
                    target_id=target_id,
                    operation_id=request.routing_request_id,
                    now_epoch=now,
                    lease_seconds=60,
                )
                if lease is None:
                    previous_target = target
                    previous_failure = None
                    continue
            if before_dispatch is not None:
                try:
                    validation = before_dispatch()
                    if inspect.isawaitable(validation):
                        await validation
                except BaseException:
                    if lease is not None:
                        store.release_free_recovery(lease)
                    raise
            if lease is not None and not store.start_free_recovery(
                lease, now_epoch=float(self._clock())
            ):
                store.release_free_recovery(lease)
                raise PaidBudgetDenied(
                    "Free recovery ownership changed before dispatch"
                )
            attempt_id = f"{decision.decision_id}:{ordinal}"
            context = ScopedModelInvocationContext(
                request.scope_kind,
                request.scope_id,
                request.routing_request_id,
                decision.decision_id,
                attempt_id,
                attempt_id,
            )
            started = float(self._clock())
            result = None
            failure = None
            error = None
            health_action = None
            paid_fallback_eligible = False
            attempt = self.invoke_structured_with_telemetry(
                target=target,
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
                request_context=context,
                exposure=exposure,
                max_output_tokens=free_output_tokens,
            )
            bounded = (
                free_attempt_timeout_seconds is not None
                and request.scope_kind == "hands"
                and target.provider_id == "gemini"
                and target.credential_ref == gemini_credential_ref("free")
                and any(
                    registry.require(candidate_id).credential_ref
                    == "JARVIS_GEMINI_PAID_API_KEY"
                    for _, candidate_id in pending
                )
            )
            try:
                if bounded:
                    try:
                        result = await asyncio.wait_for(
                            attempt, timeout=float(free_attempt_timeout_seconds)
                        )
                    except TimeoutError:
                        raise FreeAttemptDeadlineExceeded(
                            float(free_attempt_timeout_seconds)
                        ) from None
                else:
                    result = await attempt
            except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 - normalize provider errors and preserve cancellation exposure
                error = exc
                failure = classify_provider_failure(exc, provider=target.provider_id)
                from jarvis.provider_resilience import (
                    provider_error_summary,
                    received_http_status,
                )

                if received_http_status(exc) is not None:
                    # Sanitized evidence of what the provider actually answered
                    # (status, provider status, redacted message; no content).
                    detail = provider_error_summary(exc)
                    detail["slot"] = (
                        "paid"
                        if target.credential_ref == "JARVIS_GEMINI_PAID_API_KEY"
                        else "free"
                    )
                    detail["scope"] = request.scope_kind
                    detail["schema"] = getattr(response_model, "__name__", "?")
                    LOGGER.info(
                        "Routed provider HTTP error | scope=%s | slot=%s | "
                        "status=%s | provider_status=%s | schema=%s | message=%s",
                        detail["scope"],
                        detail["slot"],
                        detail.get("http_status"),
                        detail.get("provider_status", "-"),
                        detail["schema"],
                        detail.get("message", "-"),
                        extra={"provider_error": detail},
                    )
                paid_fallback_eligible = gemini_paid_fallback_allowed(
                    failure, source_target=target
                ) and (
                    not gemini_one_shot_fallback(failure)
                    or any(
                        registry.require(candidate_id).credential_ref
                        == "JARVIS_GEMINI_PAID_API_KEY"
                        for _, candidate_id in pending
                    )
                )
                if paid_fallback_eligible:
                    # A Hands 503 or bounded free timeout admits one Paid attempt for
                    # this invocation only. It does not prove quota pressure or
                    # create persistent Paid routing.
                    if not gemini_one_shot_fallback(failure):
                        config = (
                            self.paid_budget.config
                            if self.paid_budget is not None
                            else GeminiFallbackConfig()
                        )
                        store.record_pressure(
                            target=target,
                            failure=failure,
                            config=config,
                            now_epoch=float(self._clock()),
                        )
                    elif (
                        request.scope_kind == "hands"
                        and target.credential_ref == gemini_credential_ref("free")
                        and failure.kind
                        is not ProviderFailureKind.RESPONSE_CONTRACT_INVALID
                    ):
                        # Hands only (role-scoped target id): feed the standard
                        # transient-failure health policy, which is bounded and
                        # self-recovering (degraded, then 30 s..300 s cooldown;
                        # the router restores it when the cooldown ends). Without
                        # this, every later request paid the same free failure
                        # before reaching paid. Live and other scopes untouched.
                        from jarvis.model_routing.store import RoutingStoreError

                        old = store.get_health(target_id)
                        mutation = apply_provider_failure(
                            old or TargetHealthRecord(target_id),
                            failure,
                            now_epoch=float(self._clock()),
                        )
                        try:
                            if old is None:
                                store.create_health(mutation.record)
                            else:
                                store.save_health(
                                    mutation.record, expected_version=old.version
                                )
                        except RoutingStoreError:
                            # A concurrent request updated health first; never
                            # let that mask the provider failure being handled.
                            LOGGER.info("Hands free health update lost a race")
                elif (
                    target.credential_ref == "JARVIS_GEMINI_PAID_API_KEY"
                    and failure.kind
                    in {
                        ProviderFailureKind.BALANCE_EXHAUSTED,
                        ProviderFailureKind.AUTHENTICATION_FAILED,
                    }
                ):
                    store.disable_paid_credential(
                        failure=failure, now_epoch=float(self._clock())
                    )
                elif (
                    request.scope_kind == "hands"
                    and failure.kind is ProviderFailureKind.RESPONSE_CONTRACT_INVALID
                ):
                    # One structurally invalid planning answer is about this
                    # request, not target health: no cooldown (a paid cooldown
                    # after one bad answer left Hands with no target at all -
                    # RoutingUnavailableError on the next request).
                    health_action = None
                elif isinstance(exc, Exception) and not isinstance(
                    exc, PaidBudgetDenied
                ):
                    old = store.get_health(target_id)
                    mutation = apply_provider_failure(
                        old or TargetHealthRecord(target_id),
                        failure,
                        now_epoch=float(self._clock()),
                    )
                    health_action = mutation.action
                    if old is None:
                        store.create_health(mutation.record)
                    else:
                        store.save_health(mutation.record, expected_version=old.version)
            ended = float(self._clock())
            attempts = store.list_scoped_attempts(decision.decision_id)
            failure_class = None if failure is None else failure.kind.value
            if (
                failure is not None
                and failure.status_code == 503
                and request.scope_kind == "hands"
                and gemini_paid_fallback_allowed(failure, source_target=target)
            ):
                # Admission needs exact HTTP evidence, not the broader 5xx class.
                failure_class = "service_unavailable_http_503"
            elif (
                failure is not None
                and request.scope_kind == "hands"
                and gemini_one_shot_fallback(failure)
                and gemini_paid_fallback_allowed(failure, source_target=target)
            ):
                failure_class = (
                    "hands_free_attempt_timeout"
                    if failure.kind is ProviderFailureKind.TIMEOUT
                    else f"hands_free_{failure.kind.value}"
                )
            store.record_scoped_attempt(
                ScopedRoutingAttempt(
                    scope_kind=request.scope_kind,
                    scope_id=request.scope_id,
                    attempt_id=attempt_id,
                    decision_id=decision.decision_id,
                    target_id=target_id,
                    attempt_ordinal=len(attempts) + 1,
                    started_at_epoch=started,
                    ended_at_epoch=ended,
                    kind=RoutingAttemptKind.PRIMARY
                    if visit == 1
                    else RoutingAttemptKind.FALLBACK,
                    latency_ms=0 if result is None else result.latency_ms,
                    failure_class=(
                        "paid_admission_denied"
                        if isinstance(error, PaidBudgetDenied)
                        else failure_class
                    ),
                    provider_id=target.provider_id,
                    model_id=target.model_id,
                    usage={} if result is None else result.usage,
                    usage_observed=False if result is None else result.usage_observed,
                    estimated_cost_usd=None
                    if result is None
                    else estimate_usage_cost_usd(
                        target, _paid_structured_usage(result)[0]
                    ),
                    response_contract_result=ResponseContractResult.VALID
                    if result is not None
                    else ResponseContractResult.UNKNOWN,
                    correlation_key=attempt_id,
                )
            )
            if result is not None:
                if lease is not None:
                    store.complete_free_recovery(lease, now_epoch=ended)
                elif (
                    request.scope_kind == "hands"
                    and target.credential_ref == gemini_credential_ref("free")
                ):
                    current = store.get_health(target_id)
                    if (
                        current is not None
                        and current.consecutive_failures
                        and current.state is TargetHealthEligibility.DEGRADED
                    ):
                        # A free success ends the transient streak (recoverable).
                        from jarvis.model_routing.store import RoutingStoreError

                        try:
                            store.save_health(
                                current.recovered(now_epoch=ended),
                                expected_version=current.version,
                            )
                        except RoutingStoreError:
                            LOGGER.info("Hands free health reset lost a race")
                store.finish_scoped_invocation(decision_id=decision.decision_id)
                return result
            if lease is not None:
                store.release_free_recovery(lease)
            if not isinstance(error, Exception):
                raise error
            if isinstance(error, PaidBudgetDenied):
                raise error
            if target.credential_ref == "JARVIS_GEMINI_PAID_API_KEY":
                raise RoutedInferenceFailure(failure) from None
            if (
                target.credential_ref == gemini_credential_ref("free")
                and health_action is HealthAction.RETRY_SAME_TARGET
                and not retry_used
            ):
                retry_used = True
                pending.insert(0, (visit, target_id))
                continue
            if not paid_fallback_eligible and not (
                target.provider_id == "chatgpt_plan"
                and isinstance(error, ChatGPTPlanError)
            ):
                raise RoutedInferenceFailure(failure) from None
            previous_failure, previous_target = failure, target
        raise PaidBudgetDenied("No eligible bounded inference target remains")

    async def _dispatch_structured(
        self,
        *,
        target: ModelTarget,
        system_prompt: str,
        input_payload: dict[str, Any],
        response_model: type[BaseModel],
        request_context: ModelInvocationContext | ScopedModelInvocationContext,
        max_output_tokens: int | None = None,
    ) -> StructuredOutputTelemetry:
        adapter = self._adapters.require(target.adapter_id)
        options = (
            {}
            if max_output_tokens is None
            else {"max_output_tokens": max_output_tokens}
        )
        telemetry = getattr(adapter, "invoke_structured_with_telemetry", None)
        if callable(telemetry):
            result = await telemetry(
                target=target,
                system_prompt=system_prompt,
                input_payload=input_payload,
                response_model=response_model,
                request_context=request_context,
                **options,
            )
            if not isinstance(result, StructuredOutputTelemetry):
                raise TypeError(
                    "model adapter telemetry method returned unexpected type"
                )
            return result

        started = time.perf_counter()
        parsed = await adapter.invoke_structured(
            target=target,
            system_prompt=system_prompt,
            input_payload=input_payload,
            response_model=response_model,
            request_context=request_context,
        )
        return StructuredOutputTelemetry(
            parsed=parsed,
            usage={},
            usage_observed=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )


def build_default_model_adapter_registry(
    *,
    ollama_residency_manager: LocalModelResidencyManager | None = None,
    chatgpt_plan_session_manager: ChatGPTPlanSessionManager | None = None,
) -> ModelAdapterRegistry:
    """Register approved provider families without activating unused runtimes."""

    adapters = [
        StructuredOutputModelAdapter(
            adapter_id="gemini",
            provider_id="gemini",
        ),
        StructuredOutputModelAdapter(
            adapter_id="openai",
            provider_id="openai",
        ),
        OllamaStructuredOutputAdapter(
            residency_manager=ollama_residency_manager,
        ),
    ]
    if chatgpt_plan_session_manager is not None:

        def _chatgpt_plan_client_factory(
            provider: str,
            model: str,
        ) -> StructuredOutputClient:
            if provider.strip().casefold() != "chatgpt_plan":
                raise ValueError("ChatGPT-plan adapter received a different provider")
            return build_chatgpt_plan_structured_output_client(
                model=model,
                session_manager=chatgpt_plan_session_manager,
                provider_retries=False,
            )

        adapters.append(
            StructuredOutputModelAdapter(
                adapter_id="chatgpt_plan",
                provider_id="chatgpt_plan",
                client_factory=_chatgpt_plan_client_factory,
            )
        )
    return ModelAdapterRegistry(tuple(adapters))


def _paid_structured_usage(
    result: StructuredOutputTelemetry,
) -> tuple[dict[str, int], bool]:
    """Price full generated tokens including thought; cache discounts are conservative."""
    usage = result.usage
    incoming, output, total = (
        usage.get(k) for k in ("input_tokens", "output_tokens", "total_tokens")
    )
    if (
        not result.usage_observed
        or incoming is None
        or output is None
        or usage.get("tool_use_tokens", 0) > 0
    ):
        return {}, False
    if total is not None and total >= incoming + output:
        generated = max(total - incoming, output + usage.get("reasoning_tokens", 0))
    elif "reasoning_tokens" in usage:
        generated = output + usage["reasoning_tokens"]
    else:
        return {}, False
    return {"input_tokens": incoming, "output_tokens": generated}, True
