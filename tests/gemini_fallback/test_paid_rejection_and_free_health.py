"""15 Dec 2026 Windows failure: paid HTTP 400 deadlock and repeated free penalty.

Reproduces the sequence  paid success -> paid HTTP 400 -> next paid request,
with REAL google-genai error objects (received ``httpx.Response``), and checks:

* a provider-received 400/500 (documented unbilled) settles at zero with
  evidence and does not block later paid requests;
* every genuinely ambiguous outcome (timeout, 429, an error without a received
  response) still settles conservatively and blocks for reconciliation;
* Hands free transient failures are bounded and self-recovering, so they stop
  taxing every request, without touching other scopes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json

import httpx
import pytest
from google.genai._gaos.lib.compat_errors import APIError as InteractionsAPIError
from google.genai.errors import APIError as GenAIError
from tests.gemini_fallback.test_invocation import Answer, environment

from jarvis.hands.provider_adapters import RoutedStructuredOutputClient
from jarvis.model_routing.budget import PaidBudgetDenied
from jarvis.model_routing.gemini import GeminiFallbackConfig
from jarvis.model_routing.invoker import RoutedInferenceFailure

REQUEST = httpx.Request(
    "POST", "https://generativelanguage.googleapis.com/v1beta/interactions"
)
SCHEMA_400 = {
    "error": {
        "code": 400,
        "message": "The specified schema produces a constraint that has too many "
        "states for serving.",
        "status": "INVALID_ARGUMENT",
    }
}


def received(status: int, body: dict | None = None) -> Exception:
    """The exact exception the SDK raises when the provider answered ``status``."""

    body = body or {"error": {"code": status, "status": "X", "message": "m"}}
    return InteractionsAPIError.generate(
        status, body, None, httpx.Response(status, json=body, request=REQUEST)
    )


@pytest.fixture(autouse=True)
def _open_rate_limit_gates():
    # The per-credential 429 gate is process-wide; a paid 429 case must not
    # withhold the next test's paid requests.
    from jarvis.hands.provider_limits import reset_planner_cooldowns

    reset_planner_cooldowns()
    yield
    reset_planner_cooldowns()


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def build(tmp_path, monkeypatch, scripts, clock=None):
    from jarvis.model_routing.runtime import build_routing_runtime

    clock = clock or Clock()
    env = environment(tmp_path, monkeypatch, scripts, clock=clock)
    path = tmp_path / "price.json"
    path.write_text(json.dumps(env[0].pricing.to_payload()), encoding="utf-8")
    runtime = build_routing_runtime(
        work_store=env[1].routing_store.work_store,
        provider="gemini",
        model="gemini-budget-test",
        config=GeminiFallbackConfig(enabled=True, pricing_path=path),
        clock=clock,
    )
    client = RoutedStructuredOutputClient(
        routing_runtime=runtime, role="hands", model="gemini-budget-test"
    )
    return runtime, env, client, clock


def ask(client, operation):
    return asyncio.run(
        client.parse(
            system_prompt="answer",
            input_payload={},
            response_model=Answer,
            scope_id="hands-test",
            operation_id=operation,
        )
    )


def keys(env):
    return ["free" if key.startswith("free") else "paid" for key, _, _ in env[3]]


def reservations(runtime):
    with runtime.store.work_store.extension_transaction() as connection:
        rows = connection.execute(
            "SELECT state, reserved_minor, accounted_minor FROM paid_fallback_reservations "
            "ORDER BY reserved_at, rowid"
        ).fetchall()
        events = connection.execute(
            "SELECT event_id, event_json FROM paid_fallback_usage_events"
        ).fetchall()
    return [tuple(r) for r in rows], {
        r[0]: runtime.store.work_store.decode_extension_json(r[1]) for r in events
    }


def blocked(runtime):
    with runtime.store.work_store.extension_transaction() as connection:
        return connection.execute(
            "SELECT blocked_reason FROM paid_fallback_budgets"
        ).fetchone()[0]


# ------------------------------------------------ B/E: the reproduced sequence


def test_paid_success_then_provider_400_then_paid_keeps_working(tmp_path, monkeypatch):
    runtime, env, client, _ = build(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [GenAIError(503, {})] * 3,
            "paid-private-canary": ["ok", received(400, SCHEMA_400), "ok"],
        },
    )
    assert ask(client, "g07").answer == "ok"  # free 503 -> paid success
    with pytest.raises(RoutedInferenceFailure):
        ask(client, "g08")  # free 503 -> paid HTTP 400 (schema rejected)
    # Before the fix: blocked_reason=unknown_usage and every later paid admission
    # was denied locally ("requires reconciliation").
    assert blocked(runtime) is None
    assert ask(client, "g09").answer == "ok"
    states, events = reservations(runtime)
    assert [s for s, _, _ in states] == ["settled", "settled", "settled"]
    assert states[1][2] == 0  # the rejected request is accounted at zero
    rejected = next(v for k, v in events.items() if k.endswith(":provider_rejected"))
    assert rejected["usage"] == {"input_tokens": 0, "output_tokens": 0}
    assert rejected["evidence"]["http_status"] == 400
    assert rejected["evidence"]["provider_status"] == "INVALID_ARGUMENT"
    # Two consecutive free failures put free in a bounded cooldown, so g09 went
    # straight to paid instead of paying the free failure a third time.
    assert keys(env) == ["free", "paid", "free", "paid", "paid"]


def test_provider_500_is_also_documented_unbilled(tmp_path, monkeypatch):
    runtime, _, client, _ = build(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [GenAIError(503, {})] * 2,
            "paid-private-canary": [received(500), "ok"],
        },
    )
    with pytest.raises(RoutedInferenceFailure):
        ask(client, "first")
    assert blocked(runtime) is None
    assert ask(client, "second").answer == "ok"


@pytest.mark.parametrize(
    "ambiguous",
    [
        pytest.param(lambda: received(429), id="http-429-not-documented-free"),
        pytest.param(lambda: received(503), id="http-503-not-documented-free"),
        pytest.param(lambda: httpx.ReadTimeout("t", request=REQUEST), id="timeout"),
        pytest.param(lambda: httpx.ConnectError("x", request=REQUEST), id="connection"),
        pytest.param(lambda: GenAIError(400, {}), id="400-without-received-response"),
    ],
)
def test_ambiguous_paid_outcomes_stay_conservative(tmp_path, monkeypatch, ambiguous):
    runtime, env, client, _ = build(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [GenAIError(503, {})] * 3,
            "paid-private-canary": [ambiguous(), "ok"],
        },
    )
    with pytest.raises(RoutedInferenceFailure):
        ask(client, "first")
    states, _ = reservations(runtime)
    assert states[0][0] == "uncertain"
    assert blocked(runtime) == "unknown_usage"
    # Spending control intact: no paid request is sent until reconciliation.
    with pytest.raises((PaidBudgetDenied, RoutedInferenceFailure)):
        ask(client, "second")
    assert keys(env).count("paid") == 1


# ------------------------------------------------------- C: free health


def test_hands_free_failures_are_bounded_and_recover(tmp_path, monkeypatch):
    runtime, env, client, clock = build(
        tmp_path,
        monkeypatch,
        {"free-private-canary": [GenAIError(503, {}), GenAIError(503, {})]},
    )
    assert ask(client, "a").answer == "ok"  # free fails (degraded) -> paid
    assert ask(client, "b").answer == "ok"  # free fails again -> cooldown -> paid
    assert ask(client, "c").answer == "ok"  # free skipped: straight to paid
    assert keys(env) == ["free", "paid", "free", "paid", "paid"]
    free = client.router.target_registry.all()[0]
    health = runtime.store.get_health(free.target_id)
    assert health.state.value == "cooldown"
    assert health.cooldown_until_epoch - clock.now == pytest.approx(30.0)
    clock.now += 31  # bounded: the cooldown ends on its own
    assert ask(client, "d").answer == "ok"
    assert keys(env)[-1] == "free"  # free is tried again first, and answers
    health = runtime.store.get_health(free.target_id)
    assert health.state.value == "healthy" and health.consecutive_failures == 0


def test_one_invalid_free_answer_still_never_cools_free_down(tmp_path, monkeypatch):
    runtime, _env, client, _ = build(
        tmp_path,
        monkeypatch,
        {"free-private-canary": ['{"bad": 1}', '{"bad": 1}']},
    )
    for operation in ("a", "b"):
        with contextlib.suppress(Exception):
            ask(client, operation)
    free = client.router.target_registry.all()[0]
    health = runtime.store.get_health(free.target_id)
    assert health is None or health.state.value != "cooldown"


# ------------------------------------------- explicit owner reconciliation


def test_owner_reconciles_one_uncertain_reservation_with_evidence(
    tmp_path, monkeypatch
):
    runtime, _env, client, _ = build(
        tmp_path,
        monkeypatch,
        {
            "free-private-canary": [GenAIError(503, {})] * 3,
            "paid-private-canary": [httpx.ReadTimeout("t", request=REQUEST), "ok"],
        },
    )
    with pytest.raises(RoutedInferenceFailure):
        ask(client, "first")
    governor = runtime.paid_budget
    (pending,) = governor.uncertain_reservations()
    rid = pending["reservation_id"]
    for bad in (
        {"basis": "guess", "note": "x"},
        {"basis": "provider_usage_record", "note": " "},
        {},
    ):
        with pytest.raises(PaidBudgetDenied):
            governor.reconcile_uncertain(
                reservation_id=rid,
                usage={"input_tokens": 0, "output_tokens": 0},
                evidence=bad,
            )
    assert blocked(runtime) == "unknown_usage"  # unchanged by refused attempts
    governor.reconcile_uncertain(
        reservation_id=rid,
        usage={"input_tokens": 120, "output_tokens": 40},
        evidence={"basis": "provider_usage_record", "note": "AI Studio usage row"},
    )
    assert blocked(runtime) is None
    states, events = reservations(runtime)
    assert states[0][0] == "settled" and states[0][2] > 0
    audit = events[rid + ":owner_reconciliation"]
    assert audit["evidence"]["basis"] == "provider_usage_record"
    # Once settled it cannot be reconciled again (no rewriting history).
    with pytest.raises(PaidBudgetDenied):
        governor.reconcile_uncertain(
            reservation_id=rid,
            usage={"input_tokens": 0, "output_tokens": 0},
            evidence={"basis": "provider_usage_record", "note": "again"},
        )
    assert ask(client, "second").answer == "ok"
