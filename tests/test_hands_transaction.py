from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jarvis.capabilities.models import CapabilityResult, CapabilityStatus
from jarvis.hands.planner import HandsPlanningError, HandsRouteGroup
from jarvis.voice.hands_transaction import (
    HandsGoalSuperseded,
    LeaseAwareCapabilityRuntime,
    LeaseAwareHandsPlanner,
)


class RecordingPlanner:
    provider_name = "test"
    model_name = "test-model"

    def __init__(self, *, after_route=None) -> None:
        self.after_route = after_route
        self.candidate_history: list[tuple[str, ...]] = []

    async def route(self, *, goal, recent_user_turns, route_groups):
        del goal, recent_user_turns, route_groups
        if self.after_route is not None:
            self.after_route()
        return ("app_ui",)

    async def next_action(
        self,
        *,
        goal,
        recent_user_turns,
        candidate_operations,
        observations,
    ):
        del goal, recent_user_turns, observations
        self.candidate_history.append(
            tuple(item.operation for item in candidate_operations)
        )
        return SimpleNamespace(goal_complete=False)


class ResultRuntime:
    def __init__(self, result: CapabilityResult) -> None:
        self.result = result
        self.calls = 0

    def execute_operation(self, **kwargs):
        del kwargs
        self.calls += 1
        return self.result


def _route_groups() -> tuple[HandsRouteGroup, ...]:
    return (
        HandsRouteGroup(
            key="app_ui",
            description="Structured application UI",
            operations=(SimpleNamespace(operation="execute_windows_plan"),),
        ),
        HandsRouteGroup(
            key="visual_fallback",
            description="Visual desktop fallback",
            operations=(SimpleNamespace(operation="execute_visual_desktop_task"),),
        ),
    )


@pytest.mark.asyncio
async def test_hybrid_desktop_hides_visual_until_first_structured_observation() -> None:
    planner = RecordingPlanner()
    wrapped = LeaseAwareHandsPlanner(planner, lambda: True)
    groups = _route_groups()

    selected = await wrapped.route(
        goal="Play my Bhakti playlist in Apple Music",
        recent_user_turns=(),
        route_groups=groups,
    )
    assert selected == ("app_ui", "visual_fallback")

    candidates = tuple(item for group in groups for item in group.operations)
    await wrapped.next_action(
        goal="Play my Bhakti playlist in Apple Music",
        recent_user_turns=(),
        candidate_operations=candidates,
        observations=(),
    )
    assert planner.candidate_history[-1] == ("execute_windows_plan",)

    await wrapped.next_action(
        goal="Play my Bhakti playlist in Apple Music",
        recent_user_turns=(),
        candidate_operations=candidates,
        observations=(
            {
                "operation": "execute_windows_plan",
                "ok": True,
                "verified": False,
            },
        ),
    )
    assert planner.candidate_history[-1] == (
        "execute_windows_plan",
        "execute_visual_desktop_task",
    )


@pytest.mark.asyncio
async def test_planner_discards_route_if_new_user_turn_arrives_during_cloud_call() -> (
    None
):
    current = {"value": True}

    def supersede() -> None:
        current["value"] = False

    wrapped = LeaseAwareHandsPlanner(
        RecordingPlanner(after_route=supersede),
        lambda: current["value"],
    )

    with pytest.raises(HandsGoalSuperseded, match="accepting the Hands route"):
        await wrapped.route(
            goal="Open Calculator",
            recent_user_turns=(),
            route_groups=_route_groups(),
        )


def test_capability_runtime_never_starts_action_after_turn_is_superseded() -> None:
    result = CapabilityResult(
        status=CapabilityStatus.SUCCEEDED,
        capability_key="test:desktop",
        operation="execute_windows_plan",
        data={"verification_passed": True},
    )
    runtime = ResultRuntime(result)
    wrapped = LeaseAwareCapabilityRuntime(runtime, lambda: False)  # type: ignore[arg-type]

    with pytest.raises(HandsGoalSuperseded, match="starting a local Hands action"):
        wrapped.execute_operation(operation="execute_windows_plan")

    assert runtime.calls == 0


def test_successful_structured_read_becomes_verified_observation() -> None:
    result = CapabilityResult(
        status=CapabilityStatus.SUCCEEDED,
        capability_key="windows:desktop.control",
        operation="execute_windows_plan",
        data={
            "steps": [
                {
                    "action": "inspect",
                    "payload": {"tree": [{"name": "Library"}]},
                }
            ],
            "verification_passed": False,
        },
    )
    runtime = ResultRuntime(result)
    wrapped = LeaseAwareCapabilityRuntime(runtime, lambda: True)  # type: ignore[arg-type]

    observed = wrapped.execute_operation(operation="execute_windows_plan")

    assert observed.data["verification_passed"] is True
    assert observed.data["verification_basis"] == "successful_read_observation"


def test_unverified_structured_mutation_stays_unverified() -> None:
    result = CapabilityResult(
        status=CapabilityStatus.SUCCEEDED,
        capability_key="windows:desktop.control",
        operation="execute_windows_plan",
        data={
            "steps": [{"action": "click", "payload": {"exit_code": 0}}],
            "verification_passed": False,
        },
    )
    runtime = ResultRuntime(result)
    wrapped = LeaseAwareCapabilityRuntime(runtime, lambda: True)  # type: ignore[arg-type]

    observed = wrapped.execute_operation(operation="execute_windows_plan")

    assert observed.data["verification_passed"] is False
    assert "verification_basis" not in observed.data


@pytest.mark.asyncio
@pytest.mark.parametrize("supersede", [False, True])
async def test_slow_planner_is_cancelled_on_deadline_or_new_activity(
    supersede: bool,
) -> None:
    current = True
    cancelled = asyncio.Event()
    entered = asyncio.Event()

    class SlowPlanner(RecordingPlanner):
        async def route(self, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    wrapped = LeaseAwareHandsPlanner(
        SlowPlanner(), lambda: current, call_timeout_seconds=0.2
    )
    task = asyncio.create_task(
        wrapped.route(
            goal="Add a new tab", recent_user_turns=(), route_groups=_route_groups()
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1)
    if supersede:
        current = False
    error = HandsGoalSuperseded if supersede else HandsPlanningError
    with pytest.raises(error):
        await asyncio.wait_for(task, timeout=1)
    await asyncio.wait_for(cancelled.wait(), timeout=1)


@pytest.mark.asyncio
async def test_completed_plan_observed_after_deadline_is_rejected(monkeypatch) -> None:
    original_wait = asyncio.wait

    async def delayed_wait(*args, **kwargs):
        result = await original_wait(*args, **kwargs)
        await asyncio.sleep(0.03)
        return result

    monkeypatch.setattr(asyncio, "wait", delayed_wait)
    wrapped = LeaseAwareHandsPlanner(
        RecordingPlanner(), lambda: True, call_timeout_seconds=0.01
    )
    with pytest.raises(HandsPlanningError, match="timed out"):
        await wrapped.route(
            goal="Open an app", recent_user_turns=(), route_groups=_route_groups()
        )


@pytest.mark.asyncio
async def test_cancellation_resistant_planner_result_is_discarded():
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    class ResistantPlanner(RecordingPlanner):
        async def route(self, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                await release.wait()
                finished.set()
                return ("app_ui",)

    wrapped = LeaseAwareHandsPlanner(
        ResistantPlanner(), lambda: True, call_timeout_seconds=0.02
    )
    task = asyncio.create_task(
        wrapped.route(
            goal="Open app", recent_user_turns=(), route_groups=_route_groups()
        )
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    with pytest.raises(HandsPlanningError, match="timed out"):
        await asyncio.wait_for(task, timeout=1)
    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)


@pytest.mark.asyncio
async def test_atomic_worker_cancellation_waits_for_native_settlement():
    import threading

    from jarvis.voice.atomic_worker import run_atomic_worker

    entered = threading.Event()
    release = threading.Event()

    def worker():
        entered.set()
        if not release.wait(timeout=2):
            raise RuntimeError("worker not released")

    task = asyncio.create_task(run_atomic_worker(worker))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)
