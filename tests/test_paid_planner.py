"""Paid Hands planner qualification (2026-12-13): confirmed routing defects.

D1 free attempt deadline, D2 daily-quota hold, D3 per-credential cooldown,
D4 paid Hands model, D5 hands-only paid scope, D6 day/month spending caps.
Fictional keys and payloads only; no network.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace

import pytest
from tests.gemini_fallback.helpers import budget_fixture, exposure, scoped_request
from tests.gemini_fallback.test_invocation import Answer, environment

from jarvis.hands.provider_adapters import (
    RoutedStructuredOutputClient,
    build_structured_output_client,
    thinking_level_supported,
)
from jarvis.hands.provider_limits import planner_cooldown, reset_planner_cooldowns
from jarvis.model_routing.budget import PaidBudgetDenied, PaidBudgetGovernor
from jarvis.model_routing.gemini import (
    GeminiFallbackConfig,
    build_gemini_role_targets,
)
from jarvis.model_routing.registry import ModelTargetRegistry
from jarvis.model_routing.router import ModelRouter
from jarvis.provider_resilience import ProviderFailureKind, classify_provider_failure

PER_DAY_BODY = {
    "error": {
        "code": 429,
        "status": "RESOURCE_EXHAUSTED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [
                    {
                        "quotaMetric": "generativelanguage.googleapis.com/"
                        "generate_content_free_tier_requests",
                        "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                        "quotaValue": "20",
                    }
                ],
            }
        ],
    }
}
# Clock 100 s after the epoch is 31 Dec 1969 16:01 PST: next Pacific midnight.
PACIFIC_MIDNIGHT_AFTER_100 = 8 * 3600


class InteractionsStatusError(Exception):
    """Shape of google.genai Interactions APIStatusError: status_code + body."""

    def __init__(self, status: int, body: dict) -> None:
        super().__init__("RESOURCE_EXHAUSTED")
        self.status_code = status
        self.body = body


@pytest.fixture(autouse=True)
def _open_gates():
    reset_planner_cooldowns()
    yield
    reset_planner_cooldowns()


def hands_runtime(tmp_path, monkeypatch, scripts, **config):
    from jarvis.model_routing.runtime import build_routing_runtime

    env = environment(tmp_path, monkeypatch, scripts)
    path = tmp_path / "price.json"
    path.write_text(json.dumps(env[0].pricing.to_payload()), encoding="utf-8")
    runtime = build_routing_runtime(
        work_store=env[1].routing_store.work_store,
        provider="gemini",
        model="gemini-budget-test",
        config=GeminiFallbackConfig(enabled=True, pricing_path=path, **config),
        clock=lambda: 100,
    )
    client = RoutedStructuredOutputClient(
        routing_runtime=runtime, role="hands", model="gemini-budget-test"
    )
    return runtime, env, client


def parse(client, operation):
    return asyncio.run(
        client.parse(
            system_prompt="answer",
            input_payload={},
            response_model=Answer,
            scope_id="hands-paid-test",
            operation_id=operation,
        )
    )


def keys(env):
    return [key for key, _, _ in env[3]]


# D3 ---------------------------------------------------------------------------


def test_free_429_does_not_withhold_paid_attempt(tmp_path, monkeypatch):
    _, env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {"free-private-canary": [InteractionsStatusError(429, PER_DAY_BODY)]},
    )
    assert parse(client, "first").answer == "ok"
    assert keys(env) == ["free-private-canary", "paid-private-canary"]
    assert planner_cooldown("GOOGLE_API_KEY", "gemini-budget-test").remaining_s() > 0
    assert (
        planner_cooldown(
            "JARVIS_GEMINI_PAID_API_KEY", "gemini-budget-test"
        ).remaining_s()
        == 0
    )


def test_cooldown_gates_are_per_credential_and_model():
    free = planner_cooldown("GOOGLE_API_KEY", "gemini-a")
    assert planner_cooldown("GOOGLE_API_KEY", "gemini-a") is free
    assert planner_cooldown("GOOGLE_API_KEY", "gemini-b") is not free
    assert planner_cooldown("JARVIS_GEMINI_PAID_API_KEY", "gemini-a") is not free


# D2 ---------------------------------------------------------------------------


def test_interactions_daily_quota_body_is_classified_as_day():
    failure = classify_provider_failure(
        InteractionsStatusError(429, PER_DAY_BODY), provider="gemini"
    )
    assert failure.kind is ProviderFailureKind.QUOTA_EXHAUSTED
    assert failure.quota_period == "day"


def test_daily_quota_holds_free_until_pacific_midnight(tmp_path, monkeypatch):
    runtime, env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {"free-private-canary": [InteractionsStatusError(429, PER_DAY_BODY)]},
    )
    parse(client, "first")
    parse(client, "second")
    parse(client, "third")
    # The exhausted free key is called once; later requests go straight to paid.
    assert keys(env) == [
        "free-private-canary",
        "paid-private-canary",
        "paid-private-canary",
        "paid-private-canary",
    ]
    free = client.router.target_registry.all()[0]
    record = runtime.store.get_health(free.target_id)
    # Held at least until Pacific midnight (the planner gate's own wall-clock
    # reset estimate can only extend it).
    assert record.cooldown_until_epoch >= PACIFIC_MIDNIGHT_AFTER_100


def test_withheld_request_stays_typed_rate_limit_with_day_scope():
    from jarvis.hands.provider_limits import ProviderRateLimited

    failure = classify_provider_failure(
        ProviderRateLimited(12.0, sent=False, quota_scope="per_day"),
        provider="gemini",
    )
    assert failure.status_code == 429
    assert failure.quota_period == "day"
    assert failure.retry_after_seconds == 12.0


# D1 ---------------------------------------------------------------------------


def test_stalled_free_attempt_is_bounded_and_paid_answers(tmp_path, monkeypatch):
    stall = asyncio.Event()  # never set: the free call stalls
    runtime, env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {"free-private-canary": [stall]},
        free_attempt_timeout_seconds=1.0,
    )
    started = time.monotonic()
    assert parse(client, "first").answer == "ok"
    assert time.monotonic() - started < 3.0
    assert keys(env) == ["free-private-canary", "paid-private-canary"]
    free = client.router.target_registry.all()[0]
    # A timeout is not quota pressure: no persistent free cooldown.
    # One bounded free failure only marks free degraded (15 Dec): it is still
    # tried first next time; a second consecutive failure starts a cooldown.
    health = runtime.store.get_health(free.target_id)
    assert health.state.value == "degraded" and health.cooldown_until_epoch is None


def test_free_attempt_is_not_bounded_without_a_pending_paid_target(
    tmp_path, monkeypatch
):
    scripts: dict = {}
    env = environment(tmp_path, monkeypatch, scripts)
    invoker = env[0]
    free = env[1].target_registry.all()[0]
    only_free = ModelRouter(
        target_registry=ModelTargetRegistry(env[1].adapter_registry, (free,)),
        adapter_registry=env[1].adapter_registry,
        strategy_registry=env[1].strategy_registry,
        routing_store=env[1].routing_store,
        clock=lambda: 100,
    )

    async def invoke_once():
        slow = asyncio.Event()
        asyncio.get_running_loop().call_later(1.3, slow.set)
        scripts["free-private-canary"] = [slow]
        return await invoker.invoke_scoped_structured(
            router=only_free,
            request=scoped_request(scope_kind="hands", scope_id="h-1"),
            system_prompt="answer",
            input_payload={},
            response_model=Answer,
            exposure=replace(exposure(scope_id="h-1"), scope_kind="hands"),
            free_attempt_timeout_seconds=1.0,
        )

    result = asyncio.run(invoke_once())
    assert result.parsed.answer == "ok"


# D4 ---------------------------------------------------------------------------


def test_paid_hands_model_keeps_pairing_and_other_roles():
    config = GeminiFallbackConfig(
        enabled=True, paid_hands_model="gemini-3.1-flash-lite"
    )
    free, paid = build_gemini_role_targets(
        role="hands", model="gemini-3.5-flash", adapter_id="gemini", config=config
    )
    assert free.model_id == "gemini-3.5-flash"
    assert paid.model_id == "gemini-3.1-flash-lite"
    assert paid.target_id == free.target_id.replace(".gemini.free.", ".gemini.paid.")
    _, work_paid = build_gemini_role_targets(
        role="work", model="gemini-3.5-flash", adapter_id="gemini", config=config
    )
    assert work_paid.model_id == "gemini-3.5-flash"


def test_paid_thinking_is_separate_and_model_checked(monkeypatch):
    import google.genai

    class FakeClient:
        def __init__(self, **kwargs):
            async def create(**request):
                raise AssertionError("no network")

            self.aio = type(
                "Aio",
                (),
                {
                    "interactions": type(
                        "I",
                        (),
                        {
                            "create": staticmethod(create),
                            "sdk_configuration": type("C", (), {})(),
                        },
                    )()
                },
            )()

    monkeypatch.setattr(google.genai, "Client", FakeClient)
    monkeypatch.setenv("JARVIS_GEMINI_PAID_API_KEY", "paid-private-canary")
    monkeypatch.setenv("JARVIS_HANDS_ROUTE_THINKING_LEVEL", "minimal")
    monkeypatch.delenv("JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL", raising=False)
    client = build_structured_output_client(
        provider="gemini",
        model="gemini-3.8-flash",
        credential_ref="JARVIS_GEMINI_PAID_API_KEY",
        max_output_tokens=1024,
    )
    assert client.route_thinking_level is None  # free setting not inherited
    monkeypatch.setenv("JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL", "minimal")
    with pytest.raises(ValueError, match="not supported"):
        build_structured_output_client(
            provider="gemini",
            model="gemini-3.8-flash",
            credential_ref="JARVIS_GEMINI_PAID_API_KEY",
            max_output_tokens=1024,
        )
    assert thinking_level_supported("gemini-3.8-flash", "low")
    assert thinking_level_supported("gemini-3.1-flash-lite", "minimal")


# D5 ---------------------------------------------------------------------------


def _clear(monkeypatch):
    for name in (
        "JARVIS_GEMINI_PAID_FALLBACK_SCOPE",
        "JARVIS_GEMINI_PAID_HANDS_MODEL",
        "JARVIS_GEMINI_PAID_DAILY_CAP_INR_MINOR",
        "JARVIS_GEMINI_PAID_MONTHLY_CAP_INR_MINOR",
        "JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_owner_setting_defaults_to_hands_only_paid(monkeypatch):
    _clear(monkeypatch)
    config = GeminiFallbackConfig.from_settings(
        {"JARVIS_GEMINI_PAID_FALLBACK_ENABLED": "true"}
    )
    assert config.paid_scope == "hands"
    assert config.free_attempt_timeout_seconds == 3.0
    for role, count in (("hands", 2), ("work", 1), ("voice.live", 1)):
        targets = build_gemini_role_targets(
            role=role, model="gemini-3.5-flash", adapter_id="gemini", config=config
        )
        assert len(targets) == count, role
        assert targets[0].credential_ref == "GOOGLE_API_KEY"


def test_owner_settings_parse_scope_model_caps_and_deadline(monkeypatch):
    _clear(monkeypatch)
    config = GeminiFallbackConfig.from_settings(
        {
            "JARVIS_GEMINI_PAID_FALLBACK_ENABLED": "true",
            "JARVIS_GEMINI_PAID_FALLBACK_SCOPE": "all",
            "JARVIS_GEMINI_PAID_HANDS_MODEL": "gemini-3.1-flash-lite",
            "JARVIS_GEMINI_PAID_DAILY_CAP_INR_MINOR": "5000",
            "JARVIS_GEMINI_PAID_MONTHLY_CAP_INR_MINOR": "20000",
            "JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS": "2.5",
        }
    )
    assert config.paid_scope == "all"
    assert config.paid_hands_model == "gemini-3.1-flash-lite"
    assert (config.daily_cap_inr_minor, config.monthly_cap_inr_minor) == (5000, 20000)
    assert config.free_attempt_timeout_seconds == 2.5
    assert (
        len(
            build_gemini_role_targets(
                role="voice.live", model="m", adapter_id="gemini", config=config
            )
        )
        == 2
    )


@pytest.mark.parametrize(
    "settings",
    [
        {"JARVIS_GEMINI_PAID_FALLBACK_SCOPE": "everything"},
        {"JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS": "30"},
        {"JARVIS_GEMINI_PAID_DAILY_CAP_INR_MINOR": "0"},
        {"JARVIS_GEMINI_PAID_HANDS_MODEL": "two words"},
    ],
)
def test_invalid_paid_settings_fail_closed(monkeypatch, settings):
    _clear(monkeypatch)
    with pytest.raises(ValueError):
        GeminiFallbackConfig.from_settings(
            {"JARVIS_GEMINI_PAID_FALLBACK_ENABLED": "true", **settings}
        )


# D6 ---------------------------------------------------------------------------


def _capped(tmp_path, **caps):
    budget, store, target, pricing = budget_fixture(tmp_path / "caps.db")
    config = replace(budget.config, **caps)
    return PaidBudgetGovernor(store, config=config, clock=lambda: 100), target, pricing


def test_daily_cap_denies_once_outstanding_reservations_reach_it(tmp_path):
    governor, target, pricing = _capped(tmp_path, daily_cap_inr_minor=10000)
    governor.reserve(
        invocation_id="inv-1",
        target=target,
        exposure=exposure(2000, 2000),
        pricing=pricing,
    )
    with pytest.raises(PaidBudgetDenied, match="daily cap"):
        governor.reserve(
            invocation_id="inv-2",
            target=target,
            exposure=exposure(2000, 2000, scope_id="source-2"),
            pricing=pricing,
        )


def test_monthly_cap_is_enforced(tmp_path):
    governor, target, pricing = _capped(tmp_path, monthly_cap_inr_minor=7999)
    with pytest.raises(PaidBudgetDenied, match="monthly cap"):
        governor.reserve(
            invocation_id="inv-1",
            target=target,
            exposure=exposure(2000, 2000),
            pricing=pricing,
        )


def test_no_caps_keeps_lifetime_ceiling_only(tmp_path):
    governor, target, pricing = _capped(tmp_path)
    governor.reserve(
        invocation_id="inv-1",
        target=target,
        exposure=exposure(2000, 2000),
        pricing=pricing,
    )
    governor.reserve(
        invocation_id="inv-2",
        target=target,
        exposure=exposure(2000, 2000, scope_id="source-2"),
        pricing=pricing,
    )


def test_period_caps_never_use_a_naive_local_conversion():
    # Windows raises OSError for naive fromtimestamp(...).astimezone() near the
    # epoch (test clocks); that single fault failed 135 Windows CI tests.
    import inspect

    from jarvis.model_routing import budget

    source = inspect.getsource(budget._period_caps)
    assert "tz=UTC" in source
    assert budget._period_caps(type("C", (), {"daily_cap_inr_minor": 1})(), 100.0)
