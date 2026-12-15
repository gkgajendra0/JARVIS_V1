"""Turn-safe transactional wrappers for voice-driven JARVIS Hands.

Realtime voice providers may call tools before their final transcript is available and
may overlap tool calls across adjacent user turns. This module binds Hands planning and
execution to one canonical voice-generation lease without interrupting an atomic local
mutation that has already begun.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from jarvis.capabilities.models import (
    CapabilityOutcomeUnknown,
    CapabilityResult,
    CapabilityStatus,
)
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.hands.orchestrator import HandsOrchestrationError
from jarvis.hands.planner import (
    HandsPlanningError,
    HandsRouteGroup,
    classify_provider_failure,
)

LOGGER = logging.getLogger(__name__)

_UIA_OBSERVATION_ACTIONS = frozenset(
    {"inspect", "search", "get_value", "verify_value", "wait_for"}
)
_UIA_MUTATION_ACTIONS = frozenset(
    {"launch", "focus", "click", "invoke", "send_text", "press_keys", "set_value"}
)
_VISUAL_OPERATION = "execute_visual_desktop_task"
_STRUCTURED_UI_OPERATION = "execute_windows_plan"
_PLANNER_CALL_SECONDS = 8.0
_PLANNER_LEASE_POLL_SECONDS = 0.05
# Route + first next_action share one budget, so a slow route cannot consume a second
# full per-call deadline before the user hears anything (observed: 4.7 s route then
# an 8 s planning deadline = 12.7 s). Later steps of a multi-step goal keep the
# per-call deadline only.
_FIRST_ACTION_PLANNING_SECONDS = 11.0
_FIRST_ACTION_PLANNER_CALLS = 2
# One bounded re-issue of a side-effect-free planner request after a transient
# provider unavailability (HTTP 5xx / connection failure), only if enough of the
# deadline remains for a realistic answer. Provider SDK retries are disabled for the
# voice planner so this is the only retry, and it is visible in the logs.
_UNAVAILABLE_RETRY_DELAY_SECONDS = 0.4
_UNAVAILABLE_RETRY_MIN_REMAINING_SECONDS = 3.5


class HandsGoalSuperseded(HandsOrchestrationError):
    """Raised when newer user speech invalidates an in-flight Hands goal."""


def _require_current(is_current: Callable[[], bool], *, stage: str) -> None:
    if not is_current():
        raise HandsGoalSuperseded(
            f"Hands goal was superseded by a newer USER utterance before {stage}"
        )


def _step_succeeded(step: dict[str, Any]) -> bool:
    payload = step.get("payload")
    if not isinstance(payload, dict):
        return True
    exit_code = payload.get("exit_code")
    return not isinstance(exit_code, int) or exit_code == 0


def _with_verification(
    result: CapabilityResult,
    *,
    basis: str,
) -> CapabilityResult:
    data = dict(result.data)
    data["verification_passed"] = True
    data["verification_basis"] = basis
    return CapabilityResult(
        status=result.status,
        capability_key=result.capability_key,
        operation=result.operation,
        data=data,
        reason=result.reason,
        elapsed_ms=result.elapsed_ms,
        truncated=result.truncated,
        provenance=result.provenance,
    )


def _normalize_read_observation(result: CapabilityResult) -> CapabilityResult:
    """Promote successful UIA observation into bounded verification evidence.

    A purely observational plan is verified by the observation itself. A mutating UIA
    micro-plan is only promoted when at least one successful observation follows its
    final mutation in the same local plan. The semantic planner still decides whether
    that evidence proves the USER goal; this merely avoids another redundant UIA round
    trip solely to establish that post-action state was actually observed.
    """

    if result.operation != _STRUCTURED_UI_OPERATION or not result.ok:
        return result
    if bool(result.data.get("verification_passed")):
        return result
    steps = result.data.get("steps")
    if not isinstance(steps, list) or not steps:
        return result
    typed_steps = [step for step in steps if isinstance(step, dict)]
    if len(typed_steps) != len(steps) or not all(
        _step_succeeded(step) for step in typed_steps
    ):
        return result

    actions = [str(step.get("action", "")).casefold() for step in typed_steps]
    if actions and all(action in _UIA_OBSERVATION_ACTIONS for action in actions):
        return _with_verification(result, basis="successful_read_observation")

    mutation_indexes = [
        index for index, action in enumerate(actions) if action in _UIA_MUTATION_ACTIONS
    ]
    if not mutation_indexes:
        return result
    trailing_actions = actions[mutation_indexes[-1] + 1 :]
    if trailing_actions and all(
        action in _UIA_OBSERVATION_ACTIONS for action in trailing_actions
    ):
        return _with_verification(result, basis="post_mutation_observation")
    return result


class LeaseAwareHandsPlanner:
    """Check a voice-turn lease and enforce structured-first desktop recovery."""

    def __init__(
        self,
        planner: Any,
        is_current: Callable[[], bool],
        *,
        call_timeout_seconds: float = _PLANNER_CALL_SECONDS,
        first_action_seconds: float = _FIRST_ACTION_PLANNING_SECONDS,
    ) -> None:
        if not 0 < call_timeout_seconds <= _PLANNER_CALL_SECONDS:
            raise ValueError("Hands planning deadline must be positive and bounded")
        if not 0 < first_action_seconds <= 2 * _PLANNER_CALL_SECONDS:
            raise ValueError(
                "first-action planning budget must be positive and bounded"
            )
        self._planner = planner
        self._is_current = is_current
        self._call_timeout_seconds = call_timeout_seconds
        self._hybrid_app_ui = False
        self._selected_operation_names: frozenset[str] | None = None
        self._first_action_seconds = min(
            float(first_action_seconds), 2 * self._call_timeout_seconds
        )
        self._first_action_deadline: float | None = None
        self._first_action_calls_remaining = _FIRST_ACTION_PLANNER_CALLS

    @staticmethod
    def _observe_discarded_task(task: asyncio.Task) -> None:
        # Late inference results cannot reach execution. Observe exceptions.
        if not task.cancelled():
            task.exception()

    async def _await_current(
        self,
        call: Callable[[], Coroutine[Any, Any, Any]] | Coroutine[Any, Any, Any],
        *,
        accepting: str,
    ) -> Any:
        """Bound planning waits without cancelling an atomic local action.

        ``call`` is preferably a zero-argument factory so one transient provider
        unavailability may be re-issued within the same deadline. Planner requests
        are side-effect free; no local action is ever retried here.
        """
        factory = call if callable(call) else None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._call_timeout_seconds
        if self._first_action_calls_remaining > 0:
            if self._first_action_deadline is None:
                self._first_action_deadline = loop.time() + self._first_action_seconds
            deadline = min(deadline, self._first_action_deadline)
            self._first_action_calls_remaining -= 1
        started = loop.time()
        attempts = 0
        task = asyncio.create_task(factory() if factory is not None else call)
        try:
            while True:
                _require_current(self._is_current, stage=accepting)
                remaining = deadline - loop.time()
                if remaining <= 0:
                    LOGGER.warning(
                        "Hands planner call deadline expired | stage=%s | "
                        "waited_ms=%.1f | attempts=%s",
                        accepting,
                        (loop.time() - started) * 1000,
                        attempts + 1,
                    )
                    raise HandsPlanningError(
                        "Hands planning timed out; no further action was started",
                        failure_kind="timeout",
                    )
                done, _ = await asyncio.wait(
                    {task}, timeout=min(remaining, _PLANNER_LEASE_POLL_SECONDS)
                )
                if task not in done:
                    continue
                _require_current(self._is_current, stage=accepting)
                if loop.time() >= deadline:
                    raise HandsPlanningError(
                        "Hands planning timed out; no further action was started",
                        failure_kind="timeout",
                    )
                try:
                    return task.result()
                except HandsGoalSuperseded:
                    raise
                except HandsPlanningError as exc:
                    if getattr(exc, "failure_kind", "failed") == "failed":
                        exc.failure_kind = classify_provider_failure(exc)
                    raise
                except Exception as exc:
                    kind = classify_provider_failure(exc)
                    remaining = deadline - loop.time()
                    LOGGER.warning(
                        "Hands inference failed | error_type=%s | failure_kind=%s | "
                        "contract_code=%s | attempt=%s | remaining_ms=%.1f",
                        type(exc).__name__,
                        kind,
                        getattr(exc, "code", "-"),
                        attempts + 1,
                        remaining * 1000,
                    )
                    if (
                        kind == "unavailable"
                        and factory is not None
                        and attempts == 0
                        and remaining
                        >= _UNAVAILABLE_RETRY_MIN_REMAINING_SECONDS
                        + _UNAVAILABLE_RETRY_DELAY_SECONDS
                    ):
                        attempts += 1
                        await asyncio.sleep(_UNAVAILABLE_RETRY_DELAY_SECONDS)
                        _require_current(self._is_current, stage=accepting)
                        LOGGER.info(
                            "Hands planner request re-issued once after transient "
                            "unavailability | stage=%s",
                            accepting,
                        )
                        task = asyncio.create_task(factory())
                        continue
                    raise HandsPlanningError(
                        "Hands inference unavailable", failure_kind=kind
                    ) from exc
        finally:
            if not task.done():
                task.cancel()
            task.add_done_callback(self._observe_discarded_task)

    @property
    def provider_name(self) -> str:
        return self._planner.provider_name

    @property
    def model_name(self) -> str:
        return self._planner.model_name

    async def route(
        self,
        *,
        goal: str,
        recent_user_turns: tuple[str, ...],
        route_groups: tuple[HandsRouteGroup, ...],
    ) -> tuple[str, ...]:
        _require_current(self._is_current, stage="Hands routing")
        selected = await self._await_current(
            lambda: self._planner.route(
                goal=goal,
                recent_user_turns=recent_user_turns,
                route_groups=route_groups,
            ),
            accepting="accepting the Hands route",
        )
        _require_current(self._is_current, stage="accepting the Hands route")

        by_key = {group.key: group for group in route_groups}
        available_keys = set(by_key)
        self._hybrid_app_ui = (
            "app_ui" in selected and "visual_fallback" in available_keys
        )

        selected_for_operations = list(selected)
        if self._hybrid_app_ui and "visual_fallback" not in selected_for_operations:
            selected_for_operations.append("visual_fallback")
        selected_operation_names: set[str] = set()
        for key in selected_for_operations:
            group = by_key.get(key)
            if group is None:
                continue
            selected_operation_names.update(
                operation.operation for operation in group.operations
            )
        self._selected_operation_names = frozenset(selected_operation_names)

        if not self._hybrid_app_ui or "visual_fallback" in selected:
            return selected

        # Make the generic visual substrate reachable for this goal, but next_action
        # withholds it until JARVIS has obtained at least one live UIA observation.
        return (*selected, "visual_fallback")

    async def next_action(
        self,
        *,
        goal: str,
        recent_user_turns: tuple[str, ...],
        candidate_operations,
        observations: tuple[dict[str, Any], ...],
    ):
        _require_current(self._is_current, stage="Hands planning")

        visible_candidates = candidate_operations
        if self._selected_operation_names is not None:
            visible_candidates = tuple(
                item
                for item in visible_candidates
                if item.operation in self._selected_operation_names
            )
        if self._hybrid_app_ui:
            has_structured_observation = any(
                str(item.get("operation", "")) == _STRUCTURED_UI_OPERATION
                for item in observations
            )
            if not has_structured_observation:
                visible_candidates = tuple(
                    item
                    for item in visible_candidates
                    if item.operation != _VISUAL_OPERATION
                )

        if not visible_candidates:
            raise HandsOrchestrationError(
                "Hands routing produced no explicitly selected executable operations"
            )

        decision = await self._await_current(
            lambda: self._planner.next_action(
                goal=goal,
                recent_user_turns=recent_user_turns,
                candidate_operations=visible_candidates,
                observations=observations,
            ),
            accepting="accepting the Hands plan",
        )
        _require_current(self._is_current, stage="accepting the Hands plan")
        return decision


# Results whose executor actually ran (or may have): anything else was refused
# before invocation and changed nothing.
_EXECUTED_STATUSES = frozenset(
    {
        CapabilityStatus.SUCCEEDED,
        CapabilityStatus.PARTIAL,
        CapabilityStatus.FAILED,
        CapabilityStatus.OUTCOME_UNKNOWN,
    }
)


class LeaseAwareCapabilityRuntime(CapabilityRuntime):
    """Delegate to the canonical runtime with a last-moment turn lease check.

    Atomic execution is intentionally not cancelled once it has started. A new user
    utterance prevents the next action from starting; this avoids half-completed local
    mutations while still stopping stale multi-step goals promptly. An action that
    already ran keeps its real result even if newer activity arrived meanwhile: its
    execution history is never rewritten as "superseded". ``ledger`` (optional)
    collects every result whose executor ran, including unknown outcomes.
    """

    def __init__(
        self,
        runtime: CapabilityRuntime,
        is_current: Callable[[], bool],
        *,
        ledger: list[CapabilityResult] | None = None,
        action_log: list | None = None,
    ) -> None:
        # Do not call CapabilityRuntime.__init__: this object is a narrow delegating
        # transaction view over the already-configured canonical runtime.
        self._runtime = runtime
        self._is_current = is_current
        self.executed: list[CapabilityResult] = [] if ledger is None else ledger
        # (operation, parameters, result) for every executed action, so verified
        # follow-up context records what actually ran, with its real parameters.
        self.action_log: list = [] if action_log is None else action_log

    @property
    def catalog(self):
        return self._runtime.catalog

    @property
    def hands_registry(self):
        return self._runtime.hands_registry

    @property
    def hands_planner(self):
        return self._runtime.hands_planner

    def refresh_catalog(self):
        return self._runtime.refresh_catalog()

    def capability_for_operation(self, operation: str) -> str | None:
        return self._runtime.capability_for_operation(operation)

    def side_effect_profile(self, **kwargs):
        return self._runtime.side_effect_profile(**kwargs)

    def execute_operation(self, **kwargs):
        _require_current(self._is_current, stage="starting a local Hands action")
        try:
            result = self._runtime.execute_operation(
                **kwargs, execution_current=self._is_current
            )
        except CapabilityOutcomeUnknown as exc:
            self.executed.append(exc.result)
            self.action_log.append(
                (
                    kwargs.get("operation"),
                    dict(kwargs.get("parameters") or {}),
                    exc.result,
                )
            )
            raise
        if result.status in _EXECUTED_STATUSES:
            self.executed.append(result)
            self.action_log.append(
                (kwargs.get("operation"), dict(kwargs.get("parameters") or {}), result)
            )
        # Supersession after this point stops the next action (planner and
        # start checks), never the truth of this one.
        return _normalize_read_observation(result)
