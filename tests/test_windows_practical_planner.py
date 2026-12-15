"""W6: coherent planner budget, failure classification and no silent SDK retries."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from jarvis.hands import planner as planner_module
from jarvis.hands.planner import (
    HandsPlanningError,
    HandsRouteGroup,
    classify_provider_failure,
    planning_failure_kind,
)
from jarvis.voice import hands_transaction
from jarvis.voice.hands_transaction import LeaseAwareHandsPlanner

GROUPS = (
    HandsRouteGroup(
        key="audio",
        description="Audio",
        operations=(SimpleNamespace(operation="mute_master_volume"),),
    ),
)


class StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class ScriptedPlanner:
    provider_name = "test"
    model_name = "test-model"

    def __init__(self, script) -> None:
        self.script = list(script)
        self.calls = 0

    async def route(self, **kwargs):
        self.calls += 1
        step = self.script.pop(0)
        if isinstance(step, (int, float)):
            await asyncio.sleep(step)
            return ("audio",)
        raise step

    async def next_action(self, **kwargs):  # pragma: no cover - not used
        raise AssertionError


async def _route(planner, **kwargs):
    wrapped = LeaseAwareHandsPlanner(planner, lambda: True, **kwargs)
    return await wrapped.route(goal="g", recent_user_turns=(), route_groups=GROUPS)


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (StatusError(503), "unavailable"),
        (StatusError(500), "unavailable"),
        # 12 Dec brief §10: HTTP 429 is its own class so the voice reply can report
        # the provider's wait honestly; it is still never reissued (below).
        (StatusError(429), "rate_limited"),
        (StatusError(400), "rejected"),
        (StatusError(504), "timeout"),
        (TimeoutError(), "timeout"),
        (ConnectionError(), "unavailable"),
        (ValueError("x"), "failed"),
    ],
)
def test_w6_provider_failures_are_classified_without_content(error, kind):
    assert classify_provider_failure(error) == kind


def test_w6_classification_follows_the_exception_chain():
    try:
        try:
            raise StatusError(503)
        except StatusError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert classify_provider_failure(outer) == "unavailable"


@pytest.mark.asyncio
async def test_w6_single_transient_503_is_reissued_once_within_deadline(monkeypatch):
    monkeypatch.setattr(hands_transaction, "_UNAVAILABLE_RETRY_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(
        hands_transaction, "_UNAVAILABLE_RETRY_MIN_REMAINING_SECONDS", 0.1
    )
    planner = ScriptedPlanner([StatusError(503), 0.0])
    assert await _route(planner, call_timeout_seconds=1.0) == ("audio",)
    assert planner.calls == 2


@pytest.mark.asyncio
async def test_w6_repeated_503_fails_as_unavailable_after_one_reissue(monkeypatch):
    monkeypatch.setattr(hands_transaction, "_UNAVAILABLE_RETRY_DELAY_SECONDS", 0.01)
    monkeypatch.setattr(
        hands_transaction, "_UNAVAILABLE_RETRY_MIN_REMAINING_SECONDS", 0.1
    )
    planner = ScriptedPlanner([StatusError(503), StatusError(503), 0.0])
    with pytest.raises(HandsPlanningError) as raised:
        await _route(planner, call_timeout_seconds=1.0)
    assert planning_failure_kind(raised.value) == "unavailable"
    assert planner.calls == 2  # never unlimited


@pytest.mark.asyncio
async def test_w6_503_is_not_reissued_when_too_little_deadline_remains():
    planner = ScriptedPlanner([StatusError(503), 0.0])
    with pytest.raises(HandsPlanningError) as raised:
        await _route(planner, call_timeout_seconds=1.0)  # < 3.9 s remaining
    assert planning_failure_kind(raised.value) == "unavailable"
    assert planner.calls == 1


@pytest.mark.asyncio
async def test_w6_rejected_requests_are_never_reissued(monkeypatch):
    monkeypatch.setattr(
        hands_transaction, "_UNAVAILABLE_RETRY_MIN_REMAINING_SECONDS", 0.0
    )
    planner = ScriptedPlanner([StatusError(429), 0.0])
    with pytest.raises(HandsPlanningError) as raised:
        await _route(planner, call_timeout_seconds=1.0)
    # 429 is classified "rate_limited" (12 Dec brief §10); the guarantee under
    # test - a refused request is never reissued - is unchanged.
    assert planning_failure_kind(raised.value) == "rate_limited"
    assert planner.calls == 1


@pytest.mark.asyncio
async def test_w6_deadline_expiry_is_classified_as_timeout():
    planner = ScriptedPlanner([5.0])
    with pytest.raises(HandsPlanningError) as raised:
        await _route(planner, call_timeout_seconds=0.2)
    assert planning_failure_kind(raised.value) == "timeout"


@pytest.mark.asyncio
async def test_w6_route_and_first_plan_share_one_budget():
    planner = ScriptedPlanner([0.25, 0.25])
    wrapped = LeaseAwareHandsPlanner(
        planner, lambda: True, call_timeout_seconds=0.3, first_action_seconds=0.4
    )
    await wrapped.route(goal="g", recent_user_turns=(), route_groups=GROUPS)

    async def slow_plan():
        await asyncio.sleep(0.25)
        return "decision"

    # Second call alone fits its 0.3 s per-call deadline but not the shared 0.4 s.
    with pytest.raises(HandsPlanningError) as raised:
        await wrapped._await_current(slow_plan, accepting="plan")
    assert planning_failure_kind(raised.value) == "timeout"

    # After the first action budget, later steps keep only the per-call deadline.
    assert await wrapped._await_current(slow_plan, accepting="plan") == "decision"


def test_w6_voice_runtime_disables_silent_sdk_retries(monkeypatch):
    captured = {}

    def fake_build(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(planner_module, "build_hands_planner", fake_build)
    from jarvis.capabilities.runtime import build_default_capability_runtime

    build_default_capability_runtime(ai_provider="gemini", hands_provider_retries=False)
    assert captured["provider_retries"] is False
    captured.clear()
    build_default_capability_runtime(ai_provider="gemini")
    assert "provider_retries" not in captured  # other callers keep SDK defaults

    from jarvis.voice import production_runtime

    source = inspect.getsource(production_runtime)
    assert "hands_provider_retries=False" in source


def test_w6_no_retry_client_has_no_sdk_retry_policy(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "offline-test-key")
    monkeypatch.setenv("GOOGLE_API_KEY", "offline-test-key")
    from jarvis.hands.provider_adapters import build_structured_output_client

    try:
        client = build_structured_output_client(
            provider="gemini", model="gemini-3.5-flash", provider_retries=False
        )
    except Exception as exc:  # noqa: BLE001 - credential store may be unavailable
        pytest.skip(f"Gemini credential resolution unavailable offline: {exc}")
    assert client._client.aio.interactions.sdk_configuration.retry_config is None
