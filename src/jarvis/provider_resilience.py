"""Deterministic cloud-provider failure classification and health state.

Step 5 deliberately keeps this policy JARVIS-owned. Provider/LiveKit exceptions are
untrusted mechanics; they may describe a failure, but they never decide runtime
authority or mutate canonical conversation/memory state.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any


class ProviderFailureKind(str, Enum):
    QUOTA_EXHAUSTED = "quota_exhausted"
    RATE_LIMITED = "rate_limited"
    BALANCE_EXHAUSTED = "balance_exhausted"
    AUTHENTICATION_FAILED = "authentication_failed"
    PERMISSION_DENIED = "permission_denied"
    MODEL_UNAVAILABLE = "model_unavailable"
    REQUEST_REJECTED = "request_rejected"
    PROVIDER_SERVER_ERROR = "provider_server_error"
    SERVICE_UNAVAILABLE = "service_unavailable"
    TIMEOUT = "timeout"
    CONNECTION_LOST = "connection_lost"
    RESPONSE_CONTRACT_INVALID = "response_contract_invalid"
    LOCAL_RESOURCE_PRESSURE = "local_resource_pressure"
    UNKNOWN = "unknown"


class ProviderHealth(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"


def _provider_display_name(provider: str) -> str:
    normalized = provider.strip().casefold()
    if normalized == "gemini":
        return "Gemini"
    if normalized == "openai":
        return "OpenAI"
    return provider.strip() or "the cloud provider"


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    provider: str
    kind: ProviderFailureKind
    status_code: int | None = None
    retryable: bool | None = None

    retry_after_seconds: float | None = None
    quota_period: str | None = None

    def __post_init__(self) -> None:
        if self.retry_after_seconds is not None:
            value = self.retry_after_seconds
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError("retry_after_seconds must be finite and non-negative")
        if self.quota_period not in {None, "day"}:
            raise ValueError("Unsupported quota period")

    @property
    def spoken_message(self) -> str:
        name = _provider_display_name(self.provider)
        messages = {
            ProviderFailureKind.QUOTA_EXHAUSTED: (
                f"Sir, {name}'s API quota is exhausted. Cloud conversation is "
                "temporarily unavailable. I am returning to wake mode."
            ),
            ProviderFailureKind.BALANCE_EXHAUSTED: (
                f"Sir, {name}'s configured paid balance is depleted. Paid fallback is unavailable."
            ),
            ProviderFailureKind.RATE_LIMITED: (
                f"Sir, {name} is rate-limiting requests at the moment. Please try "
                "again shortly. I am returning to wake mode."
            ),
            ProviderFailureKind.AUTHENTICATION_FAILED: (
                f"Sir, {name} is rejecting the configured credentials. Cloud "
                "conversation is unavailable until they are corrected."
            ),
            ProviderFailureKind.PERMISSION_DENIED: (
                f"Sir, the configured {name} credentials do not have permission for "
                "this request. I am returning to wake mode."
            ),
            ProviderFailureKind.MODEL_UNAVAILABLE: (
                f"Sir, the configured {name} realtime model is unavailable or could "
                "not be found. I am returning to wake mode."
            ),
            ProviderFailureKind.REQUEST_REJECTED: (
                f"Sir, {name} rejected the realtime request. I am returning to wake "
                "mode."
            ),
            ProviderFailureKind.PROVIDER_SERVER_ERROR: (
                f"Sir, {name} returned an internal server error. I am returning to "
                "wake mode."
            ),
            ProviderFailureKind.SERVICE_UNAVAILABLE: (
                f"Sir, {name}'s service is temporarily unavailable. I am returning "
                "to wake mode."
            ),
            ProviderFailureKind.TIMEOUT: (
                f"Sir, {name} did not respond within the expected time. I am "
                "returning to wake mode."
            ),
            ProviderFailureKind.CONNECTION_LOST: (
                f"Sir, I cannot currently reach {name}. The network or provider "
                "connection is unavailable. I am returning to wake mode."
            ),
            ProviderFailureKind.RESPONSE_CONTRACT_INVALID: (
                f"Sir, {name} returned a response that did not satisfy the required "
                "contract. I am using an approved fallback where available."
            ),
            ProviderFailureKind.LOCAL_RESOURCE_PRESSURE: (
                "Sir, local GPU resources are currently busy. I am using an approved "
                "fallback where available."
            ),
            ProviderFailureKind.UNKNOWN: (
                f"Sir, {name} became unavailable because of an unclassified provider "
                "error. I am returning to wake mode."
            ),
        }
        return messages[self.kind]


@dataclass(slots=True)
class ProviderResilienceState:
    health: ProviderHealth = ProviderHealth.HEALTHY
    last_failure: ProviderFailure | None = None

    def mark_failure(self, failure: ProviderFailure) -> None:
        self.health = ProviderHealth.DEGRADED
        self.last_failure = failure

    def mark_recovered(self) -> bool:
        if self.health is ProviderHealth.HEALTHY:
            return False
        self.health = ProviderHealth.HEALTHY
        self.last_failure = None
        return True


def _error_chain(error: object) -> tuple[object, ...]:
    chain: list[object] = []
    seen: set[int] = set()
    current: object | None = error
    while current is not None and id(current) not in seen and len(chain) < 8:
        seen.add(id(current))
        chain.append(current)
        nested = getattr(current, "error", None)
        if nested is not None and nested is not current:
            current = nested
            continue
        cause = getattr(current, "__cause__", None)
        if cause is not None and cause is not current:
            current = cause
            continue
        context = getattr(current, "__context__", None)
        if context is not None and context is not current:
            current = context
            continue
        break
    return tuple(chain)


def _status_from_object(value: object | None) -> int | None:
    if value is None:
        return None
    for attribute in ("status_code", "status", "code"):
        candidate = getattr(value, attribute, None)
        if (
            isinstance(candidate, int)
            and not isinstance(candidate, bool)
            and 100 <= candidate <= 599
        ):
            return candidate
    return None


def _status_code(chain: tuple[object, ...]) -> int | None:
    for item in chain:
        status = _status_from_object(item)
        if status is not None:
            return status
        status = _status_from_object(getattr(item, "response", None))
        if status is not None:
            return status
    return None


def _retryable(chain: tuple[object, ...]) -> bool | None:
    for item in chain:
        value = getattr(item, "retryable", None)
        if isinstance(value, bool):
            return value
    return None


def _classification_text(chain: tuple[object, ...]) -> str:
    parts: list[str] = []
    for item in chain:
        parts.append(type(item).__name__)
        try:
            message = str(item)
        except Exception:  # noqa: BLE001 - diagnostic evidence is best effort only
            message = ""
        if message:
            parts.append(message)
        body: Any = getattr(item, "body", None)
        if body is not None:
            try:
                parts.append(str(body))
            except Exception:  # noqa: BLE001 - diagnostic evidence is best effort only
                parts.append(type(body).__name__)
        response = getattr(item, "response", None)
        reason = getattr(response, "reason", None)
        if isinstance(reason, str) and reason:
            parts.append(reason)
    return " ".join(parts).casefold()


def classify_provider_failure(error: object, *, provider: str) -> ProviderFailure:
    """Classify provider failure without exposing raw provider payloads to users/logs."""

    chain = _error_chain(error)
    status = _status_code(chain)
    retryable = _retryable(chain)
    evidence = _classification_text(chain)
    quota_markers = (
        "quota_exceeded",
        "quota exceeded",
        "resource_exhausted",
        "resource exhausted",
        "insufficient_quota",
        "credit_balance_exhausted",
        "credit balance exhausted",
        "no credits remaining",
        "daily quota",
        "billing quota",
    )
    rate_markers = (
        "rate_limit_exceeded",
        "rate limit exceeded",
        "rate-limiting",
        "rate limiting",
        "too many requests",
        "tokens per minute",
        "requests per minute",
        "subscription_sharing_usage_limit_exceeded",
        "subscription_sharing_usage_unavailable",
        "subscription sharing usage limit",
    )

    # Realtime SDK errors do not always preserve an HTTP status. Provider error codes
    # and messages are therefore first-class diagnostic evidence, especially for token
    # rate limits such as ``response failed: [tokens] rate_limit_exceeded`` and billing
    # exhaustion codes such as ``credit_balance_exhausted``.
    response_contract_invalid = any(
        getattr(item, "response_contract_invalid", False) is True for item in chain
    )
    local_resource_pressure = any(
        getattr(item, "local_resource_pressure", False) is True for item in chain
    )

    if local_resource_pressure:
        kind = ProviderFailureKind.LOCAL_RESOURCE_PRESSURE
    elif response_contract_invalid:
        kind = ProviderFailureKind.RESPONSE_CONTRACT_INVALID
    elif status == 402:
        kind = ProviderFailureKind.BALANCE_EXHAUSTED
        retryable = False
    elif status == 401:
        kind = ProviderFailureKind.AUTHENTICATION_FAILED
    elif status == 403:
        kind = ProviderFailureKind.PERMISSION_DENIED
    elif status == 404:
        kind = (
            ProviderFailureKind.MODEL_UNAVAILABLE
            if "model" in evidence
            else ProviderFailureKind.REQUEST_REJECTED
        )
    elif status in {408, 504}:
        kind = ProviderFailureKind.TIMEOUT
    elif status == 500:
        kind = ProviderFailureKind.PROVIDER_SERVER_ERROR
    elif status in {502, 503}:
        kind = ProviderFailureKind.SERVICE_UNAVAILABLE
    elif "1011" in evidence and (
        "internal error" in evidence or "internal server error" in evidence
    ):
        # WebSocket close code 1011 is a server-side/internal-error signal, not
        # an HTTP status. Gemini Live surfaces it through google-genai/LiveKit
        # without a conventional 5xx status code.
        kind = ProviderFailureKind.PROVIDER_SERVER_ERROR
        if retryable is None:
            retryable = True
    elif status == 429:
        kind = (
            ProviderFailureKind.QUOTA_EXHAUSTED
            if any(marker in evidence for marker in quota_markers)
            else ProviderFailureKind.RATE_LIMITED
        )
    elif status is not None and 400 <= status < 500:
        kind = ProviderFailureKind.REQUEST_REJECTED
    elif status is not None and status >= 500:
        kind = ProviderFailureKind.PROVIDER_SERVER_ERROR
    elif any(marker in evidence for marker in quota_markers):
        kind = ProviderFailureKind.QUOTA_EXHAUSTED
    elif any(marker in evidence for marker in rate_markers):
        kind = ProviderFailureKind.RATE_LIMITED
    elif "timeout" in evidence or "timed out" in evidence or "deadline" in evidence:
        kind = ProviderFailureKind.TIMEOUT
    elif any(
        marker in evidence
        for marker in (
            "apiconnectionerror",
            "connectionerror",
            "connection error",
            "connection closed",
            "closed unexpectedly",
            "connection refused",
            "connection reset",
            "network is unreachable",
            "name resolution",
            "dns",
        )
    ):
        kind = ProviderFailureKind.CONNECTION_LOST
    elif status is not None and status >= 500:
        kind = ProviderFailureKind.PROVIDER_SERVER_ERROR
    else:
        kind = ProviderFailureKind.UNKNOWN

    retry_after, quota_period = (None, None)
    if provider == "gemini" and kind in {
        ProviderFailureKind.RATE_LIMITED,
        ProviderFailureKind.QUOTA_EXHAUSTED,
    }:
        retry_after, quota_period = _gemini_pressure_metadata(chain)
    return ProviderFailure(
        provider=provider,
        kind=kind,
        status_code=status,
        retryable=retryable,
        retry_after_seconds=retry_after,
        quota_period=quota_period,
    )


def _gemini_pressure_metadata(
    chain: tuple[object, ...],
) -> tuple[float | None, str | None]:
    """Keep only documented structured quota/retry facts; never retain raw errors."""
    retry_after = None
    period = None
    for error in chain:
        response = getattr(error, "response", None)
        headers = getattr(response, "headers", {})
        if hasattr(headers, "get"):
            retry_after = (
                _retry_seconds(headers.get("Retry-After", headers.get("retry-after")))
                or retry_after
            )
        # Typed planner evidence (jarvis.hands.provider_limits.ProviderRateLimited)
        # already parsed from the same documented RPC details.
        scope = getattr(error, "quota_scope", None)
        if isinstance(scope, str):
            if scope == "per_day":
                period = "day"
            retry_after = _retry_seconds(getattr(error, "retry_after_s", None)) or (
                retry_after
            )
        payload = getattr(error, "details", None)
        if not isinstance(payload, dict):
            # Interactions-API errors (google.genai._gaos APIStatusError) carry the
            # same google.rpc error JSON as ``body``, not ``details``. Without this
            # a daily free-tier 429 on the default transport was treated as an
            # unknown-period limit and re-probed every 1-15 minutes.
            payload = getattr(error, "body", None)
        if not isinstance(payload, dict):
            continue
        payload = payload.get("error", payload)
        if not isinstance(payload, dict) or not isinstance(
            payload.get("details"), list
        ):
            continue
        for detail in payload["details"][:32]:
            if not isinstance(detail, dict):
                continue
            if detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo":
                value = detail.get("retryDelay")
                if isinstance(value, str) and value.endswith("s"):
                    retry_after = _retry_seconds(value[:-1]) or retry_after
            if detail.get("@type") == "type.googleapis.com/google.rpc.QuotaFailure":
                violations = detail.get("violations", [])
                if not isinstance(violations, list):
                    continue
                for violation in violations[:32]:
                    if not isinstance(violation, dict):
                        continue
                    quota_id = violation.get("quotaId")
                    metric = violation.get("quotaMetric")
                    if (
                        isinstance(quota_id, str)
                        and isinstance(metric, str)
                        and metric.startswith("generativelanguage.googleapis.com/")
                        and "PerDay" in quota_id
                    ):
                        period = "day"
    return retry_after, period


def _retry_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


# --- Received provider HTTP errors (evidence, billing) ------------------------

# "If your request fails with a 400 or 500 error, you won't be charged for the
# tokens used." (ai.google.dev/gemini-api/docs/billing, FAQ "Am I charged for
# failed requests?", checked 2026-12-15). Nothing else is assumed unbilled.
GEMINI_UNBILLED_HTTP_STATUSES = frozenset({400, 500})


def _sdk_http_error_classes() -> tuple[type, ...]:
    import importlib

    classes: list[type] = []
    for module, name in (
        ("google.genai.errors", "APIError"),
        ("google.genai._gaos.lib.compat_errors", "APIStatusError"),
    ):
        try:
            classes.append(getattr(importlib.import_module(module), name))
        except (ImportError, AttributeError):  # SDK absent in some environments
            continue
    return tuple(classes)


def received_http_status(error: object) -> int | None:
    """Status of an HTTP response the provider SDK actually RECEIVED, else None.

    Only an SDK HTTP error class that carries the response object counts: a
    timeout, a dropped connection, a local exception or a mere status-like
    attribute never does.
    """

    classes = _sdk_http_error_classes()
    if not classes:
        return None
    for item in _error_chain(error):
        if not isinstance(item, classes):
            continue
        response = getattr(item, "response", None)
        if response is None:
            continue
        for attribute in ("status_code", "status"):
            status = getattr(response, attribute, None)
            if isinstance(status, int) and not isinstance(status, bool):
                return status if 100 <= status <= 599 else None
    return None


def gemini_confirmed_unbilled_rejection(error: object) -> bool:
    """The provider answered with a documented unbilled status (400 or 500)."""

    return received_http_status(error) in GEMINI_UNBILLED_HTTP_STATUSES


def provider_error_summary(error: object) -> dict[str, Any]:
    """Sanitized, content-light provider error details for logs and reports.

    Keeps the received HTTP status, the provider's status enum (e.g.
    ``INVALID_ARGUMENT``) and a short message with quoted text and key-like
    tokens redacted. Never includes request content or credentials.
    """

    import re

    chain = _error_chain(error)
    summary: dict[str, Any] = {
        "error_type": type(error).__name__,
        "http_status": received_http_status(error),
    }
    provider_status = None
    message = None
    for item in chain:
        body = getattr(item, "body", None)
        details = getattr(item, "details", None)
        for candidate in (body, details):
            if isinstance(candidate, dict):
                inner = candidate.get("error", candidate)
                if isinstance(inner, dict):
                    provider_status = provider_status or inner.get("status")
                    message = message or inner.get("message")
        provider_status = provider_status or getattr(item, "status", None)
        message = message or getattr(item, "message", None)
    if isinstance(provider_status, str):
        summary["provider_status"] = provider_status[:64]
    if isinstance(message, str) and message:
        text = re.sub(r"AIza[0-9A-Za-z_\-]{10,}", "<key>", message)
        text = re.sub(r"\"[^\"]{0,400}\"|'[^']{0,400}'", "<quoted>", text)
        summary["message"] = " ".join(text.split())[:300]
    return summary
