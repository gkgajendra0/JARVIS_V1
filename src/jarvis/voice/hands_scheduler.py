"""Dependency- and resource-aware execution of several admitted Hands actions.

Concurrency is decided deterministically from the governed executor's own
side-effect profile (``CapabilityRuntime.side_effect_profile`` -> ``prepare``),
never from a model's statement that steps are independent:

* A step is READ-ONLY only if its prepared ``ActionAttributes`` carry no
  side-effect flag (reversible change, persistent write, external effect,
  destructive, system change, visual control, ...). Unknown -> treated as mutating.
* Consecutive read-only steps of DIFFERENT Hands domains (resources) form one
  batch and run concurrently (bounded); everything else is a serial barrier in
  the user's order. The foreground desktop, keyboard/mouse, audio endpoint,
  clipboard, files and windows are therefore never driven concurrently.
* The first step that fails, is denied, or has an unknown outcome stops the plan:
  later steps are reported ``not_started`` (partial-completion truth). Nothing is
  retried. A newer user utterance stops the next step from starting (lease).
* All steps are grounded and normalised BEFORE the first executes, so a later
  step's grounding failure cannot leave the request half-done.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from jarvis.authority.types import ActionAttributes, ActionOrigin
from jarvis.capabilities.models import CapabilityOutcomeUnknown, CapabilityResult
from jarvis.performance import stages as perf_timing
from jarvis.voice.atomic_worker import run_atomic_worker

LOGGER = logging.getLogger(__name__)

MAX_PARALLEL_READS = 3
_SIDE_EFFECT_FLAGS = (
    "reversible_local_change",
    "persistent_write",
    "external_side_effect",
    "destructive",
    "irreversible",
    "financial_or_legal",
    "secret_or_credential_access",
    "security_or_permission_change",
    "executable_or_system_change",
    "identity_profile_change",
    "generic_visual_control",
    "authority_policy_change",
    "audit_control_change",
    "self_modification",
    "background_or_proactive",
)


def is_read_only(attributes: ActionAttributes | None) -> bool:
    if attributes is None:
        return False
    return not any(getattr(attributes, flag, False) for flag in _SIDE_EFFECT_FLAGS)


@dataclass(slots=True)
class PlanStep:
    index: int
    operation: str
    parameters: dict[str, Any]
    domain: str
    read_only: bool
    depends_on: tuple[int, ...] = ()
    status: str = "not_started"
    result: CapabilityResult | None = None
    reason: str = ""


@dataclass(slots=True)
class PlanOutcome:
    steps: list[PlanStep] = field(default_factory=list)
    batches: list[list[int]] = field(default_factory=list)

    superseded: bool = False

    @property
    def ok(self) -> bool:
        return not self.superseded and all(
            step.status == "succeeded" for step in self.steps
        )


def schedule(steps: list[PlanStep]) -> list[list[int]]:
    """Batches in user order: concurrent read-only groups, serial barriers."""

    batches: list[list[int]] = []
    current: list[int] = []  # only ever read-only steps of distinct domains
    domains: set[str] = set()
    for step in steps:
        if (
            step.read_only
            and step.domain not in domains
            and len(current) < MAX_PARALLEL_READS
            and not any(dep in current for dep in step.depends_on)
        ):
            current.append(step.index)
            domains.add(step.domain)
            continue
        if current:
            batches.append(current)
            current, domains = [], set()
        if step.read_only:
            current, domains = [step.index], {step.domain}
        else:
            batches.append([step.index])
    if current:
        batches.append(current)
    return batches


async def run_plan(
    steps: list[PlanStep],
    *,
    execute: Callable[..., Any],
    session_id: str,
    is_current: Callable[[], bool],
    verified: Callable[[CapabilityResult], bool],
) -> PlanOutcome:
    from jarvis.voice.hands_transaction import HandsGoalSuperseded

    outcome = PlanOutcome(steps=steps, batches=schedule(steps))
    for batch in outcome.batches:
        if not is_current():
            outcome.superseded = True
            for index in batch:
                steps[index].reason = "a newer request replaced this one"
            break

        async def run_one(index: int) -> None:
            step = steps[index]
            with perf_timing.stage(f"plan_step_{index}"):
                try:
                    result = await run_atomic_worker(
                        execute,
                        session_id=session_id,
                        operation=step.operation,
                        parameters=step.parameters,
                        origin=ActionOrigin.DIRECT_USER,
                    )
                except CapabilityOutcomeUnknown as exc:
                    step.status, step.result = "outcome_unknown", exc.result
                    step.reason = "the action may or may not have happened"
                    return
                except HandsGoalSuperseded:
                    # The lease refused to START this step: nothing happened.
                    outcome.superseded = True
                    step.reason = "a newer request replaced this one"
                    return
                except Exception as exc:  # noqa: BLE001 - contain, never retry
                    # An executor/runtime fault after dispatch: the effect is not
                    # known, so it is reported as unknown and never retried.
                    LOGGER.warning(
                        "Hands plan step raised | operation=%s | error_type=%s",
                        step.operation,
                        type(exc).__name__,
                    )
                    step.status = "outcome_unknown"
                    step.reason = (
                        "the action failed unexpectedly; its effect is unknown"
                    )
                    return
            step.result = result
            step.status = "succeeded" if result.ok and verified(result) else "failed"
            step.reason = "" if step.status == "succeeded" else str(result.reason or "")

        if len(batch) > 1:
            LOGGER.info(
                "Hands plan concurrent read batch | steps=%s",
                ",".join(steps[i].operation for i in batch),
            )
        awaitables: list[Awaitable[None]] = [run_one(index) for index in batch]
        await asyncio.gather(*awaitables)
        if outcome.superseded or any(steps[i].status != "succeeded" for i in batch):
            break
    if not is_current():
        # Results that completed after a newer request arrived are reported as
        # superseded, never announced as the current request's completion.
        outcome.superseded = True
    return outcome
