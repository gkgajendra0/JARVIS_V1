"""Isolated paid-Hands lab qualification (13 Dec 2026, second pass).

Lab gate, pooled routed clients, billed-but-invalid paid responses, deadline-
bounded timeout fallback, benchmark re-accounting and the scripted qualification
matcher. Fictional keys and payloads; no network.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from dataclasses import replace
from pathlib import Path

import pytest
from tests.gemini_fallback.test_invocation import Answer
from tests.test_paid_planner import hands_runtime, keys

from jarvis.hands.provider_limits import reset_planner_cooldowns
from jarvis.model_routing.gemini import GeminiFallbackConfig

TOOLS = Path(__file__).resolve().parents[1] / "tools" / "windows"
sys.path.insert(0, str(TOOLS))
import paid_hands_lab
import paid_hands_qualification as qual
import paid_planner_benchmark as paid
import planner_diagnostic as diag

REVIEWED = Path(__file__).resolve().parents[1] / (
    "config/gemini_paid_pricing/gemini-3.1-flash-lite.reviewed.json"
)
DEC_14 = 1797206400.0  # 2026-12-14T00:00Z


@pytest.fixture(autouse=True)
def _gates():
    reset_planner_cooldowns()
    yield
    reset_planner_cooldowns()


# ------------------------------------------------------------------ lab gate


def _lab_config(**changes):
    from jarvis.config import JarvisConfig

    return replace(JarvisConfig(), ai_provider="gemini", **changes)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jarvis.work.store.default_work_store_path",
        lambda: tmp_path / "work" / "work.sqlite3",
    )
    monkeypatch.setenv("JARVIS_GEMINI_PAID_API_KEY", "paid-private-canary")
    monkeypatch.delenv("JARVIS_HANDS_PLANNER_TRANSPORT", raising=False)
    return tmp_path


def test_lab_enables_hands_only_paid_with_caps_and_reviewed_price(lab, monkeypatch):
    environ = {"JARVIS_GEMINI_PAID_API_KEY": "paid-private-canary"}
    config, summary = paid_hands_lab.isolated_paid_hands_config(
        _lab_config(),
        lab_root=lab,
        commit="a" * 40,
        environ=environ,
        now=DEC_14,
    )
    fallback = config.gemini_fallback
    assert fallback.enabled and fallback.budget_enforced
    assert fallback.paid_scope == "hands"
    assert fallback.paid_hands_model == "gemini-3.1-flash-lite"
    assert fallback.budget_id == "lab-paid-hands-aaaaaaaaaaaa"
    assert (fallback.daily_cap_inr_minor, fallback.monthly_cap_inr_minor) == (
        5000,
        20000,
    )
    assert fallback.ceiling_inr_minor == 20000
    assert fallback.pricing_path == lab.resolve() / "paid-hands-pricing.json"
    assert environ["JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL"] == "minimal"
    assert environ["JARVIS_HANDS_PLANNER_TRANSPORT"] == "interactions"
    assert "free only" in summary["paid_scope"]
    assert "paid-private-canary" not in json.dumps(summary)
    # Live/memory/Work targets stay free-only under this configuration.
    from jarvis.model_routing.gemini import build_gemini_role_targets

    for role, count in (("hands", 2), ("voice.live", 1), ("work", 1)):
        assert (
            len(
                build_gemini_role_targets(
                    role=role, model="gemini-3.5-flash", adapter_id="g", config=fallback
                )
            )
            == count
        )


def test_lab_never_accepts_an_already_enabled_config(lab):
    config = _lab_config(gemini_fallback=GeminiFallbackConfig(enabled=True))
    with pytest.raises(paid_hands_lab.PaidLabRefused):
        paid_hands_lab.isolated_paid_hands_config(
            config, lab_root=lab, commit="a" * 40, now=DEC_14
        )


def test_lab_refuses_without_paid_key(lab):
    with pytest.raises(paid_hands_lab.PaidLabRefused, match="not set"):
        paid_hands_lab.isolated_paid_hands_config(
            _lab_config(), lab_root=lab, commit="a" * 40, environ={}, now=DEC_14
        )


def test_lab_refuses_store_outside_lab(lab, tmp_path_factory):
    other = tmp_path_factory.mktemp("elsewhere")
    with pytest.raises(paid_hands_lab.PaidLabRefused, match="isolated lab"):
        paid_hands_lab.isolated_paid_hands_config(
            _lab_config(),
            lab_root=other,
            commit="a" * 40,
            environ={"JARVIS_GEMINI_PAID_API_KEY": "x"},
            now=DEC_14,
        )


def test_lab_refuses_expired_pricing_and_unsupported_thinking(lab):
    env = {"JARVIS_GEMINI_PAID_API_KEY": "x"}
    with pytest.raises(paid_hands_lab.PaidLabRefused, match="unavailable or expired"):
        paid_hands_lab.isolated_paid_hands_config(
            _lab_config(), lab_root=lab, commit="a" * 40, environ=env, now=4.0e9
        )
    with pytest.raises(paid_hands_lab.PaidLabRefused, match="not supported"):
        paid_hands_lab.isolated_paid_hands_config(
            _lab_config(),
            lab_root=lab,
            commit="a" * 40,
            environ=env,
            model="gemini-3.8-flash",
            thinking="minimal",
            now=DEC_14,
        )


def test_production_lab_config_still_forces_paid_off():
    from jarvis.voice.project_voice_lab import voice_lab_config

    config = _lab_config(gemini_fallback=GeminiFallbackConfig(enabled=True))
    assert voice_lab_config(config, personal=False).gemini_fallback.enabled is False


def test_reviewed_pricing_file_quotes_a_hands_call_conservatively():
    from jarvis.model_routing.runtime import _reviewed_prices

    prices, error = _reviewed_prices(REVIEWED, DEC_14)
    assert error is None
    price = prices[("gemini-3.1-flash-lite", "structured")]
    # 12 kB input bound + 4,096 output tokens -> about Rs 1 reserved per call.
    minor = price.quote_usage(
        {"input_tokens": 12_000, "output_tokens": 4096}, now_epoch=DEC_14
    )
    assert 80 <= minor <= 120


# ----------------------------------------------------------- pooled routed path


def test_routed_hands_client_uses_pooled_connection_per_loop(tmp_path, monkeypatch):
    _runtime, env, client = hands_runtime(tmp_path, monkeypatch, {})
    client.pooled_connection = True
    from tests.test_paid_planner import parse

    parse(client, "first")
    builds = env[4]
    assert builds and all("httpx_async_client" in b["http_options"] for b in builds)
    # A new event loop gets its own pooled client (never shared across loops).
    parse(client, "second")
    assert len(env[4]) == 2


def test_routed_client_without_pooling_keeps_sdk_client(tmp_path, monkeypatch):
    _, env, client = hands_runtime(tmp_path, monkeypatch, {})
    from tests.test_paid_planner import parse

    parse(client, "first")
    assert all("httpx_async_client" not in b["http_options"] for b in env[4])


def test_warm_connection_warms_free_and_paid_without_model_calls(tmp_path, monkeypatch):
    _, env, client = hands_runtime(tmp_path, monkeypatch, {})
    client.pooled_connection = True
    warmed = []

    async def fake_warm(self, *, min_interval_seconds=30.0):
        warmed.append(self.model_name)
        return True

    monkeypatch.setattr(
        "jarvis.hands.provider_adapters.GeminiStructuredOutputClient.warm_connection",
        fake_warm,
    )
    assert asyncio.run(client.warm_connection()) is True
    assert len(warmed) == 2  # free and paid clients
    assert env[3] == []  # no model request


# -------------------------------------------------- billed-but-invalid responses


def _invalid(_request):
    return {
        "output_text": '{"wrong": true}',
        "usage": types.SimpleNamespace(
            total_input_tokens=1000,
            total_output_tokens=10,
            total_thought_tokens=40,
            total_tokens=1050,
            total_cached_tokens=0,
            total_tool_use_tokens=0,
        ),
    }


def test_invalid_paid_response_settles_its_real_usage(tmp_path, monkeypatch):
    from tests.test_paid_planner import PER_DAY_BODY, InteractionsStatusError, parse

    runtime, _env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [InteractionsStatusError(429, PER_DAY_BODY)],
            "paid-private-canary": [_invalid],
        },
    )
    with pytest.raises(Exception):  # noqa: B017 - routed failure surfaces
        parse(client, "first")
    status = runtime.paid_budget.status()
    # 1000 in + 50 generated at 200 USD/M (synthetic) x 100 INR -> Rs 21.
    assert status.spent_inr_minor == 2100
    assert status.blocked_reason is None
    assert status.unknown_reservations == 0


def test_paid_response_without_usage_stays_fully_reserved(tmp_path, monkeypatch):
    from tests.test_paid_planner import PER_DAY_BODY, InteractionsStatusError, parse

    runtime, _, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [InteractionsStatusError(429, PER_DAY_BODY)],
            "paid-private-canary": [{"output_text": "not json", "usage": None}],
        },
    )
    with pytest.raises(Exception):  # noqa: B017
        parse(client, "first")
    status = runtime.paid_budget.status()
    assert status.unknown_reservations == 1  # conservative: counted, reconciled later
    assert status.blocked_reason == "unknown_usage"


# ------------------------------------------------ deadline-aware timeout fallback


def _lease(call_s, first_s):
    from jarvis.voice.hands_transaction import LeaseAwareHandsPlanner

    return LeaseAwareHandsPlanner(
        types.SimpleNamespace(),
        lambda: True,
        call_timeout_seconds=call_s,
        first_action_seconds=first_s,
    )


def _call(client, operation):
    return lambda: client.parse(
        system_prompt="answer",
        input_payload={},
        response_model=Answer,
        scope_id="hands-deadline",
        operation_id=operation,
    )


def test_free_timeout_falls_back_within_call_and_first_action_deadlines(
    tmp_path, monkeypatch
):
    async def run():
        stall_a, stall_b = asyncio.Event(), asyncio.Event()
        env_scripts["free-private-canary"] = [stall_a, stall_b]
        lease = _lease(2.5, 4.0)
        started = time.monotonic()
        first = await lease._await_current(_call(client, "route"), accepting="route")
        second = await lease._await_current(_call(client, "plan"), accepting="plan")
        return first, second, time.monotonic() - started

    env_scripts: dict = {}
    _, env, client = hands_runtime(
        tmp_path, monkeypatch, env_scripts, free_attempt_timeout_seconds=1.0
    )
    first, second, elapsed = asyncio.run(run())
    assert first.answer == second.answer == "ok"
    assert elapsed < 4.0  # inside the first-action budget
    assert keys(env) == [
        "free-private-canary",
        "paid-private-canary",
        "free-private-canary",
        "paid-private-canary",
    ]


def test_free_and_paid_stall_stop_at_the_call_deadline_without_more_calls(
    tmp_path, monkeypatch
):
    from jarvis.hands.planner import HandsPlanningError

    async def run():
        env_scripts["free-private-canary"] = [asyncio.Event()]
        env_scripts["paid-private-canary"] = [asyncio.Event()]
        lease = _lease(2.0, 4.0)
        started = time.monotonic()
        with pytest.raises(HandsPlanningError) as caught:
            await lease._await_current(_call(client, "route"), accepting="route")
        await asyncio.sleep(0.2)
        return caught.value, time.monotonic() - started

    env_scripts: dict = {}
    _, env, client = hands_runtime(
        tmp_path, monkeypatch, env_scripts, free_attempt_timeout_seconds=1.0
    )
    error, elapsed = asyncio.run(run())
    assert error.failure_kind == "timeout"
    assert 1.9 <= elapsed < 3.0
    assert keys(env) == ["free-private-canary", "paid-private-canary"]


# ----------------------------------------------------- benchmark re-accounting


def test_http_200_without_usage_is_charged_the_full_bound():
    record = {"outcome": "PlannerResponseError", "status": 200}
    assert paid.request_cost_usd(record, "gemini-3.1-flash-lite", None, 0.01) == 0.01
    assert (
        paid.request_cost_usd(
            {"outcome": "APIError", "status": 429}, "gemini-3.1-flash-lite", None, 0.01
        )
        == 0.0
    )
    assert paid.request_cost_usd({"outcome": "x"}, "m", None, 0.01) == 0.0


def test_plan_call_records_usage_before_semantic_validation():
    from jarvis.hands.contracts import HandsPlannerEnvelope, PlannerResponseError

    model = HandsPlannerEnvelope
    # Served and billed, but contradictory: an action decision with no operation.
    parsed = model.model_validate(
        {
            "decision": "action",
            "operation": None,
            "parameters_json": None,
            "evidence": None,
            "clarification_question": None,
            "goal_requirements_json": None,
        }
    )

    class Adapter:
        plan_thinking_level = None

        async def parse_with_telemetry(self, **_):
            return types.SimpleNamespace(
                parsed=parsed, usage={"input_tokens": 900, "output_tokens": 5}
            )

    probe = diag.Probe(
        "plan", "plan", "gemini-3.1-flash-lite", "interactions", "minimal", "pooled"
    )
    request = {
        "system_prompt": "P",
        "input_payload": {"candidate_operations": [{"operation": "open_app"}]},
        "response_model": model,
    }
    asyncio.run(
        diag.run_probe(
            probe, diag.plan_call(Adapter(), request, "minimal"), deadline_s=5
        )
    )
    assert probe.record["outcome"] == PlannerResponseError.__name__
    assert probe.record["usage"]["input_tokens"] == 900


def test_reaccount_existing_benchmark_without_sending(tmp_path):
    data = {
        "environment": {"output cap per request": "2048 tokens"},
        "captured": {"route_input_bound_bytes": 10000, "plan_input_bound_bytes": 20000},
        "pairs": [
            {
                "run": 1,
                "config": "gemini-3.1-flash-lite / minimal / interactions",
                "route": {
                    "outcome": "ok",
                    "status": 200,
                    "cost_usd": 0.0004,
                    "usage": {"input_tokens": 1000, "output_tokens": 10},
                },
                "plan": {
                    "outcome": "PlannerResponseError",
                    "status": 200,
                    "cost_usd": 0.0,
                },
            }
        ],
    }
    path = tmp_path / "bench.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = paid.reaccount(path)
    bound = (20000 * 0.25 + 2048 * 1.50) / 1e6
    assert len(result["changed"]) == 2  # route repriced exactly, plan to bound
    assert result["conservative_usd"] == pytest.approx(
        (1000 * 0.25 + 10 * 1.50) / 1e6 + bound
    )


# ---------------------------------------------------- scripted qualification


def _turn(**values):
    from jarvis.hands.contracts import PlannedAction, PlannerTurn

    action = values.pop("action", None)
    return PlannerTurn(
        action=None if action is None else PlannedAction(action[0], action[1], "e"),
        **values,
    )


def test_matcher_covers_generic_categories():
    cases = {c["id"]: c for c in json.loads(qual.CASES_PATH.read_text("utf-8"))}
    assert qual.matches(
        cases["g04"], _turn(action=("set_master_volume", {"percent": 35}))
    )
    assert not qual.matches(
        cases["g04"], _turn(action=("set_master_volume", {"percent": 30}))
    )
    assert qual.matches(cases["g15"], _turn(clarification_question="Which app?"))
    assert qual.matches(cases["g12"], _turn(goal_complete=True))
    assert qual.matches(cases["g17"], _turn(goal_complete=True))
    assert not qual.matches(
        cases["g17"], _turn(action=("open_app", {"app": "Calculator"}))
    )
    assert not qual.matches(cases["g13"], _turn(action=("open_app", {"app": "Paint"})))
    assert qual.matches(cases["g13"], _turn(action=("mute_master_volume", {})))
    assert qual.matches(cases["g09"], _turn(action=("execute_windows_plan", {})))
    categories = {c["category"] for c in cases.values()}
    for needed in (
        "keyboard",
        "clarification",
        "cancellation",
        "partial_failure",
        "multi_step_continuation",
        "completion",
    ):
        assert needed in categories


def test_free_quota_hold_detects_repeated_free_calls():
    ok = [
        {
            "attempts": [
                {"slot": "free", "failure": "quota_exhausted", "started": 1},
                {"slot": "paid", "failure": None, "started": 2},
            ]
        },
        {"attempts": [{"slot": "paid", "failure": None, "started": 3}]},
    ]
    assert qual.free_quota_hold(ok) == {
        "daily_quota_observed": True,
        "free_calls_after_quota": 0,
        "bypassed": True,
    }
    bad = ok + [{"attempts": [{"slot": "free", "failure": None, "started": 4}]}]
    assert qual.free_quota_hold(bad)["bypassed"] is False


def test_ledger_summary_reports_routing_and_money(tmp_path, monkeypatch):
    from tests.test_paid_planner import PER_DAY_BODY, InteractionsStatusError, parse

    runtime, _env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {"free-private-canary": [InteractionsStatusError(429, PER_DAY_BODY)]},
    )
    parse(client, "first")
    parse(client, "second")
    config = types.SimpleNamespace(gemini_fallback=runtime.config)
    monkeypatch.setattr(
        "jarvis.model_routing.runtime.build_production_routing_runtime",
        lambda _config: runtime,
    )
    summary = paid_hands_lab.ledger_summary(config)
    assert summary["hands_attempts"] == {"free": 1, "paid": 2}
    assert summary["hands_failures"] == {"free:quota_exhausted": 1}
    assert summary["paid_estimated_usd_from_usage"] > 0
    assert any(r["state"] == "settled" for r in summary["reservations_by_state"])
    assert summary["paid_reservations_outside_hands"] == 0


# ------------------------------------------- no dead zone for Hands (both targets)


def test_free_invalid_response_admits_one_paid_attempt(tmp_path, monkeypatch):
    from tests.test_paid_planner import parse

    runtime, env, client = hands_runtime(
        tmp_path,
        monkeypatch,
        {"free-private-canary": [{"output_text": "not json", "usage": None}]},
    )
    assert parse(client, "first").answer == "ok"
    assert keys(env) == ["free-private-canary", "paid-private-canary"]
    free = client.router.target_registry.all()[0]
    assert runtime.store.get_health(free.target_id) is None


def test_free_in_non_quota_cooldown_does_not_leave_hands_without_a_target(
    tmp_path, monkeypatch
):
    from tests.test_paid_planner import parse

    from jarvis.model_routing.eligibility import TargetHealthEligibility
    from jarvis.model_routing.health import TargetHealthRecord

    runtime, env, client = hands_runtime(tmp_path, monkeypatch, {})
    free = client.router.target_registry.all()[0]
    runtime.store.create_health(
        TargetHealthRecord(
            free.target_id,
            state=TargetHealthEligibility.COOLDOWN,
            consecutive_failures=2,
            cooldown_until_epoch=160.0,
            last_failure_kind="connection_lost",
            updated_at_epoch=100.0,
            version=1,
        )
    )
    assert parse(client, "first").answer == "ok"
    assert keys(env) == ["paid-private-canary"]


# ---------------------------------------------- 15 Dec: early stop, targeting


def _routing(blocked_reason=None, credential_blocked=False):
    from types import SimpleNamespace as NS

    return NS(
        paid_budget=NS(status=lambda: NS(blocked_reason=blocked_reason)),
        store=NS(credential_blocked=lambda ref: credential_blocked),
    )


def test_qualification_stops_when_planning_is_globally_blocked():
    import paid_hands_qualification as q

    ok = {"attempts": [{"slot": "paid", "failure": None}]}
    denied = {
        "attempts": [
            {"slot": "free", "failure": "hands_free_service_unavailable"},
            {"slot": "paid", "failure": "paid_admission_denied"},
        ]
    }
    assert q.planning_block(_routing(), [ok, ok]) is None
    assert "unknown_usage" in q.planning_block(_routing("unknown_usage"), [ok])
    assert "credential" in q.planning_block(_routing(credential_blocked=True), [ok])
    # Exhausted caps etc.: three cases in a row with no answer and paid denied.
    assert q.planning_block(_routing(), [ok, denied, denied]) is None
    assert q.planning_block(_routing(), [denied, denied, denied]) is not None


def test_targeted_qualification_selects_only_the_named_cases():
    import json

    import paid_hands_qualification as q

    cases = json.loads(q.CASES_PATH.read_text(encoding="utf-8"))
    picked = q.select_cases(cases, "g07,g08,g09")
    assert [c["id"] for c in picked] == ["g07", "g08", "g09"]
    assert q.select_cases(cases, "") == cases
    with pytest.raises(SystemExit):
        q.select_cases(cases, "g07,nope")


def test_launcher_targeted_run_never_starts_voice_and_blocked_exit_stops():
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[1]
        / "tools"
        / "windows"
        / "Start-JarvisPracticalAcceptance.ps1"
    ).read_text(encoding="utf-8")
    assert (
        '"--paid-hands-cases", $PaidHandsCases); if (-not $ThenVoice) '
        "{ $SkipVoice = $true }" in text
    )
    assert "$LASTEXITCODE -eq 4" in text
