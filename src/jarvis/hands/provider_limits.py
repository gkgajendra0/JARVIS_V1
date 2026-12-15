"""Provider rate-limit evidence and a shared cooldown gate for the Hands planner.

Evidence from the 2026-12-12 acceptance run (candidate 74e8823c): seven HTTP 429
responses arrived 190-440 ms after the request (rejected, not slow), but the
response bodies were never logged, so the exact quota (per-minute, per-day,
tokens) could not be identified. This module extracts the documented Google RPC
error details - ``google.rpc.QuotaFailure`` (quota id/metric/value) and
``google.rpc.RetryInfo`` (``retryDelay``) - plus any ``Retry-After`` header, logs
them content-free, and closes a cooldown gate so no further request is sent while
the provider has said it will refuse. Nothing here retries; the voice request is
reported as rate-limited and the conversation continues.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

LOGGER = logging.getLogger(__name__)

_DEFAULT_COOLDOWN_S = 30.0
_MAX_COOLDOWN_S = 24 * 3600.0
_PACIFIC = "America/Los_Angeles"  # RPD quotas reset at midnight Pacific time


@dataclass(frozen=True, slots=True)
class RateLimitInfo:
    status_code: int | None = None
    quota_ids: tuple[str, ...] = ()
    quota_metrics: tuple[str, ...] = ()
    quota_values: tuple[str, ...] = ()
    retry_after_s: float | None = None
    scope: str = "unknown"  # per_minute | per_day | tokens | unknown
    details: dict = field(default_factory=dict)


def _duration_seconds(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*s?\s*", value)
        if match:
            return float(match.group(1))
    if isinstance(value, dict):  # protobuf JSON Duration {"seconds": .., "nanos": ..}
        seconds = value.get("seconds")
        if seconds is not None:
            return float(seconds) + float(value.get("nanos", 0)) / 1e9
    return None


def _scope(quota_ids: tuple[str, ...], quota_metrics: tuple[str, ...]) -> str:
    joined = " ".join(quota_ids + quota_metrics).lower()
    if "perday" in joined or "per_day" in joined or "daily" in joined:
        return "per_day"
    if "token" in joined:
        return "tokens"
    if "perminute" in joined or "per_minute" in joined:
        return "per_minute"
    return "unknown"


def parse_rate_limit(
    exc: BaseException, *, sdk_code: bool = False
) -> RateLimitInfo | None:
    """Extract 429 evidence from an SDK exception (walks the cause chain).

    ``sdk_code`` also reads google.genai ``APIError.code`` (GenerateContent
    transport). It is off by default so other callers (routed inference, paid
    fallback) keep receiving the raw SDK error they classify themselves.
    """

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if status is None and sdk_code:
            # google.genai.errors.APIError (models.generate_content) uses ``code``.
            status = getattr(current, "code", None)
        if status == 429:
            return _from_error(current)
        current = current.__cause__ or current.__context__
    return None


def _from_error(error: BaseException) -> RateLimitInfo:
    body = getattr(error, "body", None)
    if not isinstance(body, dict):
        body = getattr(error, "details", None)
    payload = body.get("error", body) if isinstance(body, dict) else {}
    quota_ids: list[str] = []
    metrics: list[str] = []
    values: list[str] = []
    retry_after: float | None = None
    for detail in payload.get("details", []) if isinstance(payload, dict) else []:
        if not isinstance(detail, dict):
            continue
        kind = str(detail.get("@type", ""))
        if kind.endswith("QuotaFailure"):
            for violation in detail.get("violations", []) or []:
                if isinstance(violation, dict):
                    quota_ids.append(str(violation.get("quotaId", "")))
                    metrics.append(str(violation.get("quotaMetric", "")))
                    values.append(str(violation.get("quotaValue", "")))
        elif kind.endswith("RetryInfo"):
            retry_after = _duration_seconds(detail.get("retryDelay"))
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    if retry_after is None and headers is not None:
        retry_after = _duration_seconds(headers.get("retry-after"))
    ids, mets = tuple(filter(None, quota_ids)), tuple(filter(None, metrics))
    return RateLimitInfo(
        status_code=429,
        quota_ids=ids,
        quota_metrics=mets,
        quota_values=tuple(filter(None, values)),
        retry_after_s=retry_after,
        scope=_scope(ids, mets),
    )


def _seconds_until_pacific_midnight(now: datetime | None = None) -> float:
    zone = ZoneInfo(_PACIFIC)
    current = (now or datetime.now(zone)).astimezone(zone)
    midnight = (current + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return (midnight - current).total_seconds()


class ProviderCooldown:
    """Process-wide gate: while closed, planner requests are not sent at all."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0
        self._last: RateLimitInfo | None = None
        # Incremented by every 429; a success only reopens the gate if no 429
        # arrived after that request was sent (late responses are concurrent).
        self._epoch = 0

    def remaining_s(self) -> float:
        with self._lock:
            return max(0.0, self._until - self._clock())

    @property
    def last(self) -> RateLimitInfo | None:
        return self._last

    def note_rate_limit(self, info: RateLimitInfo) -> float:
        if info.retry_after_s is not None:
            wait = info.retry_after_s
        elif info.scope == "per_day":
            wait = _seconds_until_pacific_midnight()
        else:
            wait = _DEFAULT_COOLDOWN_S
        wait = min(max(wait, 1.0), _MAX_COOLDOWN_S)
        with self._lock:
            self._until = max(self._until, self._clock() + wait)
            self._last = info
            self._epoch += 1
        LOGGER.warning(
            "Hands provider rate limited | scope=%s | quota_ids=%s | quota_values=%s | "
            "retry_after_s=%s | cooldown_s=%.1f",
            info.scope,
            ",".join(info.quota_ids) or "-",
            ",".join(info.quota_values) or "-",
            "-" if info.retry_after_s is None else f"{info.retry_after_s:.1f}",
            wait,
        )
        return wait

    def begin(self) -> int:
        """Token for a request about to be sent (see :meth:`note_success`)."""

        with self._lock:
            return self._epoch

    def note_success(self, started_epoch: int | None = None) -> None:
        """Reopen the gate after a success - unless a 429 was recorded after the
        successful request was sent. An older in-flight request that succeeds
        late proves nothing about the provider's current refusal."""

        with self._lock:
            if started_epoch is not None and started_epoch != self._epoch:
                return
            self._until = 0.0


# Default gate: the primary (unrouted) Gemini Hands credential. Google applies
# limits per project *and model*, and a separate paid project/key has its own
# quota, so routed clients use :func:`planner_cooldown` keyed by credential and
# model - a free-tier 429 must never withhold the paid attempt (2026-12-13 audit).
GEMINI_PLANNER_COOLDOWN = ProviderCooldown()

_COOLDOWNS: dict[tuple[str, str], ProviderCooldown] = {}
_COOLDOWNS_LOCK = threading.Lock()


def planner_cooldown(credential_ref: str | None, model: str) -> ProviderCooldown:
    """Cooldown gate for one credential/model pair (the default gate for None)."""

    if credential_ref is None:
        return GEMINI_PLANNER_COOLDOWN
    key = (str(credential_ref), str(model))
    with _COOLDOWNS_LOCK:
        gate = _COOLDOWNS.get(key)
        if gate is None:
            gate = _COOLDOWNS[key] = ProviderCooldown()
        return gate


def reset_planner_cooldowns() -> None:
    """Reopen every gate (diagnostics and tests only)."""

    GEMINI_PLANNER_COOLDOWN.note_success()
    with _COOLDOWNS_LOCK:
        gates = tuple(_COOLDOWNS.values())
    for gate in gates:
        gate.note_success()


class ProviderRateLimited(RuntimeError):
    """The provider refused (429) or is still in its announced cooldown."""

    failure_kind = "rate_limited"
    # Typed evidence for routed classification (provider_resilience): a local
    # withhold is still the provider's announced 429, so a routed free target
    # under cooldown stays paid-eligible instead of becoming an unknown failure.
    status_code = 429

    def __init__(
        self, retry_after_s: float, *, sent: bool, quota_scope: str = "unknown"
    ) -> None:
        super().__init__(
            "Hands planning provider is rate limited"
            + ("" if sent else " (request not sent during cooldown)")
        )
        self.retry_after_s = retry_after_s
        self.sent = sent
        self.quota_scope = quota_scope
