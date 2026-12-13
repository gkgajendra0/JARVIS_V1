"""Gemini credential targets/configuration subordinate to ModelRouter policy."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from jarvis.ai_provider import gemini_credential_ref
from jarvis.machine_config import configured_text
from jarvis.model_routing.models import (
    BenchmarkStatus,
    CostProfile,
    ModelLocality,
    ModelTarget,
)

PAID_SCOPES = frozenset({"hands", "all"})


@dataclass(frozen=True, slots=True)
class GeminiFallbackConfig:
    enabled: bool = False
    budget_enforced: bool = True
    budget_id: str = "gemini-paid-fallback-v1"
    ceiling_inr_minor: int = 35000
    cooldown_seconds: int = 60
    max_cooldown_seconds: int = 900
    pricing_path: Path | None = None
    live_policy_mode: str = "strict"
    # Which consumers may use the paid credential. ``hands`` admits paid only for
    # Hands planning: enabling paid Hands never enables paid Gemini Live, memory,
    # learning or Work as a side effect. Owner configuration (``from_settings``,
    # JARVIS_GEMINI_PAID_FALLBACK_SCOPE) defaults to ``hands``; ``all`` restores the
    # previous whole-runtime behaviour and must be chosen explicitly there. The
    # dataclass default keeps the historical programmatic contract.
    paid_scope: str = "all"
    # Optional paid model for Hands planning (the free target keeps the configured
    # model); requires a reviewed price for exactly this model.
    paid_hands_model: str | None = None
    # Hands only, and only while a paid target is pending: bound the free attempt
    # so a stalled free call leaves time for one paid attempt inside the voice
    # planning deadline (8 s per call, 11 s for route+plan).
    free_attempt_timeout_seconds: float = 3.0
    # Optional local-calendar spending periods, on top of the lifetime ceiling.
    daily_cap_inr_minor: int | None = None
    monthly_cap_inr_minor: int | None = None

    def __post_init__(self) -> None:
        if self.live_policy_mode not in {"strict", "operational_v1"}:
            raise ValueError("Unsupported Gemini Paid Live policy")
        if self.paid_scope not in PAID_SCOPES:
            raise ValueError("Unsupported Gemini paid fallback scope")
        if self.paid_hands_model is not None and (
            not isinstance(self.paid_hands_model, str)
            or not self.paid_hands_model.strip()
            or any(c.isspace() for c in self.paid_hands_model)
        ):
            raise ValueError("Invalid Gemini paid Hands model")
        timeout = self.free_attempt_timeout_seconds
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int | float)
            or not 1.0 <= float(timeout) <= 6.0
        ):
            raise ValueError("Gemini free attempt timeout must be 1-6 seconds")
        for name in ("daily_cap_inr_minor", "monthly_cap_inr_minor"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"Gemini fallback {name} must be a positive integer")
        if type(self.budget_enforced) is not bool:
            raise TypeError("Gemini budget_enforced must be bool")
        if type(self.enabled) is not bool:
            raise TypeError("Gemini fallback enabled must be bool")
        if not isinstance(self.budget_id, str) or not self.budget_id.strip():
            raise ValueError("Gemini fallback budget_id required")
        for name in ("ceiling_inr_minor", "cooldown_seconds", "max_cooldown_seconds"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"Gemini fallback {name} must be a positive integer")
        if self.max_cooldown_seconds < self.cooldown_seconds:
            raise ValueError("Gemini fallback cooldown cap is below base")
        if self.pricing_path is not None and not isinstance(self.pricing_path, Path):
            raise TypeError("Gemini pricing_path must be a Path")

    @classmethod
    def from_settings(cls, settings: Mapping[str, str]) -> GeminiFallbackConfig:
        enabled = configured_text(
            "JARVIS_GEMINI_PAID_FALLBACK_ENABLED", settings, "false"
        )
        normalized = str(enabled).strip().casefold()
        if normalized not in {"true", "1", "yes", "on", "false", "0", "no", "off"}:
            raise ValueError("Unsupported JARVIS_GEMINI_PAID_FALLBACK_ENABLED")
        budget_text = (
            str(configured_text("JARVIS_GEMINI_PAID_BUDGET_ENABLED", settings, "true"))
            .strip()
            .casefold()
        )
        if budget_text not in {"true", "1", "yes", "on", "false", "0", "no", "off"}:
            raise ValueError("Unsupported JARVIS_GEMINI_PAID_BUDGET_ENABLED")
        values = {}
        for field_name, env_name, default in (
            ("ceiling_inr_minor", "JARVIS_GEMINI_PAID_CEILING_INR_MINOR", 35000),
            ("cooldown_seconds", "JARVIS_GEMINI_FREE_COOLDOWN_SECONDS", 60),
            ("max_cooldown_seconds", "JARVIS_GEMINI_FREE_MAX_COOLDOWN_SECONDS", 900),
        ):
            try:
                values[field_name] = int(
                    configured_text(env_name, settings, str(default))
                )
            except (TypeError, ValueError):
                raise ValueError(f"Unsupported {env_name}") from None
        for field_name, env_name in (
            ("daily_cap_inr_minor", "JARVIS_GEMINI_PAID_DAILY_CAP_INR_MINOR"),
            ("monthly_cap_inr_minor", "JARVIS_GEMINI_PAID_MONTHLY_CAP_INR_MINOR"),
        ):
            text = str(configured_text(env_name, settings, "") or "").strip()
            if text:
                try:
                    values[field_name] = int(text)
                except ValueError:
                    raise ValueError(f"Unsupported {env_name}") from None
        timeout_text = str(
            configured_text("JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS", settings, "")
            or ""
        ).strip()
        if timeout_text:
            try:
                values["free_attempt_timeout_seconds"] = float(timeout_text)
            except ValueError:
                raise ValueError(
                    "Unsupported JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS"
                ) from None
        paid_model = str(
            configured_text("JARVIS_GEMINI_PAID_HANDS_MODEL", settings, "") or ""
        ).strip()
        path = configured_text("JARVIS_GEMINI_PAID_PRICING_FILE", settings)
        return cls(
            paid_scope=str(
                configured_text("JARVIS_GEMINI_PAID_FALLBACK_SCOPE", settings, "hands")
            )
            .strip()
            .casefold(),
            paid_hands_model=paid_model or None,
            enabled=normalized in {"true", "1", "yes", "on"},
            budget_enforced=budget_text in {"true", "1", "yes", "on"},
            budget_id=configured_text(
                "JARVIS_GEMINI_PAID_BUDGET_ID", settings, "gemini-paid-fallback-v1"
            ),
            pricing_path=Path(path) if path else None,
            live_policy_mode=configured_text(
                "JARVIS_GEMINI_PAID_LIVE_POLICY", settings, "strict"
            ),
            **values,
        )


_ROLE_CAPABILITIES = {
    "work": ("engineering_reasoning", "structured_output"),
    "hands": ("hands_planning", "structured_output"),
    "memory.extraction": ("memory_extraction", "structured_output"),
    "memory.resolution": ("memory_resolution", "structured_output"),
    "memory.recall": ("memory_recall", "structured_output"),
    "voice.live": ("realtime_voice", "tool_calling"),
}


def build_gemini_role_targets(
    *,
    role: str,
    model: str,
    adapter_id: str,
    config: GeminiFallbackConfig,
    cost_profile: CostProfile | None = None,
) -> tuple[ModelTarget, ...]:
    if role not in _ROLE_CAPABILITIES:
        raise ValueError("Unsupported Gemini routing role")
    if not isinstance(config, GeminiFallbackConfig):
        raise TypeError("GeminiFallbackConfig required")
    live = role == "voice.live"
    slots = ("free",)
    if config.enabled and (config.paid_scope == "all" or role == "hands"):
        slots = ("free", "paid")

    def model_for(slot: str) -> str:
        # The paid target keeps the free target's id (the invoker pairs them by
        # slot) but may call a different, reviewed-price model.
        if slot == "paid" and role == "hands" and config.paid_hands_model:
            return config.paid_hands_model
        return model

    return tuple(
        ModelTarget(
            target_id=f"{role}.gemini.{slot}.{model}",
            adapter_id=adapter_id,
            provider_id="gemini",
            model_id=model_for(slot),
            locality=ModelLocality.CLOUD,
            capabilities=_ROLE_CAPABILITIES[role],
            roles=("efficient", "capable"),
            max_context_tokens=32000,
            supports_structured_output=not live,
            supports_tools=live,
            supports_streaming=live,
            latency_class="realtime" if live else "standard",
            benchmark_status=BenchmarkStatus.ACCEPTED,
            registry_version=2,
            credential_ref=gemini_credential_ref(slot),
            cost_profile=cost_profile if slot == "paid" else None,
        )
        for slot in slots
    )


def gemini_paid_fallback_allowed(failure, *, source_target: ModelTarget) -> bool:
    """Admit Free quota pressure; for Hands planning also one-shot non-quota
    failures of the free attempt (5xx, bounded timeout, lost connection,
    invalid structured response)."""
    from jarvis.provider_resilience import ProviderFailure, ProviderFailureKind

    return (
        isinstance(failure, ProviderFailure)
        and failure.provider == "gemini"
        and source_target.provider_id == "gemini"
        and source_target.credential_ref == gemini_credential_ref("free")
        and (
            (
                failure.status_code in {None, 429}
                and failure.kind
                in {
                    ProviderFailureKind.QUOTA_EXHAUSTED,
                    ProviderFailureKind.RATE_LIMITED,
                }
            )
            or (
                failure.status_code == 503
                and failure.kind is ProviderFailureKind.SERVICE_UNAVAILABLE
                and "hands_planning" in source_target.capabilities
            )
            or (
                # Hands only: the free attempt produced no usable answer for this
                # invocation - its bounded deadline expired (or 408/504), a 5xx,
                # a lost connection, or a structurally invalid response. One paid
                # attempt for that invocation; like a 503 this is not quota
                # pressure and never creates a persistent free cooldown (a free
                # non-quota cooldown would otherwise leave Hands with neither
                # target: paid requires evidence, free is excluded).
                "hands_planning" in source_target.capabilities
                and (
                    (
                        failure.kind is ProviderFailureKind.TIMEOUT
                        and failure.status_code in {None, 408, 504}
                    )
                    or (
                        failure.kind
                        in {
                            ProviderFailureKind.SERVICE_UNAVAILABLE,
                            ProviderFailureKind.PROVIDER_SERVER_ERROR,
                        }
                        and isinstance(failure.status_code, int)
                        and 500 <= failure.status_code <= 599
                    )
                    or (
                        failure.kind
                        in {
                            ProviderFailureKind.CONNECTION_LOST,
                            ProviderFailureKind.RESPONSE_CONTRACT_INVALID,
                        }
                    )
                )
            )
        )
    )


def gemini_one_shot_fallback(failure) -> bool:
    """Non-quota failures admit one paid attempt without recording free pressure."""
    from jarvis.provider_resilience import ProviderFailureKind

    return failure.kind in {
        ProviderFailureKind.SERVICE_UNAVAILABLE,
        ProviderFailureKind.TIMEOUT,
        ProviderFailureKind.PROVIDER_SERVER_ERROR,
        ProviderFailureKind.CONNECTION_LOST,
        ProviderFailureKind.RESPONSE_CONTRACT_INVALID,
    }
