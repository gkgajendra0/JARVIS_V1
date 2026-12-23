"""External-supervisor crash correlation and bounded restart planning."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

from jarvis.incidents import (
    EvidenceReference,
    IncidentRecord,
    IncidentService,
    IncidentSeverity,
    IncidentStatus,
)
from jarvis.self_model import HealthState
from jarvis.self_repair.domain import (
    RepairAction,
    RepairActionKind,
    RepairAttempt,
    RepairExecutionContext,
    RepairPolicy,
    RepairRiskClass,
    RepairTrigger,
    RepairVerificationResult,
    RepairVerificationStatus,
)
from jarvis.self_repair.registry import RepairRegistry


class SupervisorFailurePhase(str, Enum):
    STARTUP = "startup"
    RUNTIME = "runtime"


@dataclass(frozen=True, slots=True)
class CrashFingerprint:
    """Bounded deterministic crash identity safe for incident correlation."""

    fingerprint_id: str
    exit_code: int | None
    phase: SupervisorFailurePhase
    reason_code: str
    component_ids: tuple[str, ...]
    commit_sha: str

    @classmethod
    def create(
        cls,
        *,
        exit_code: int | None,
        phase: SupervisorFailurePhase,
        reason_code: str,
        component_ids: Iterable[str],
        commit_sha: str,
    ) -> CrashFingerprint:
        if not isinstance(phase, SupervisorFailurePhase):
            raise TypeError("crash phase must be a SupervisorFailurePhase")
        normalized_reason = str(reason_code).strip().lower()
        normalized_components = tuple(
            sorted(
                {
                    str(component_id).strip().lower()
                    for component_id in component_ids
                    if str(component_id).strip()
                }
            )
        )
        normalized_sha = str(commit_sha).strip().lower()
        if not normalized_reason:
            raise ValueError("crash reason_code must not be empty")
        if not normalized_components:
            raise ValueError("crash fingerprint requires at least one component")
        if not normalized_sha:
            raise ValueError("crash fingerprint commit_sha must not be empty")
        if exit_code is not None and (
            isinstance(exit_code, bool) or not isinstance(exit_code, int)
        ):
            raise TypeError("crash exit_code must be an integer or None")

        payload = {
            "commit_sha": normalized_sha,
            "component_ids": normalized_components,
            "exit_code": exit_code,
            "phase": phase.value,
            "reason_code": normalized_reason,
        }
        digest = hashlib.sha256(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return cls(
            fingerprint_id=digest,
            exit_code=exit_code,
            phase=phase,
            reason_code=normalized_reason,
            component_ids=normalized_components,
            commit_sha=normalized_sha,
        )

    @property
    def evidence_reference(self) -> str:
        return f"crash_fingerprint:{self.fingerprint_id}"


@dataclass(frozen=True, slots=True)
class RestartBudgetDecision:
    allowed: bool
    exhausted: bool
    attempt_number: int | None
    budget_index: int | None
    wait_seconds: float
    recent_attempts: int


@dataclass(frozen=True, slots=True)
class SupervisorRepairPlan:
    fingerprint: CrashFingerprint
    incident: IncidentRecord
    trigger: RepairTrigger
    policy: RepairPolicy
    action: RepairAction | None
    budget: RestartBudgetDecision

    @property
    def exhausted(self) -> bool:
        return self.budget.exhausted


def build_runtime_child_exit_policy(
    *,
    max_attempts: int = 3,
    rolling_window_seconds: float = 300.0,
    cooldown_seconds: float = 2.0,
    backoff_multiplier: float = 2.0,
) -> RepairPolicy:
    return RepairPolicy(
        policy_id="supervisor-runtime-child-exit-v1",
        version=1,
        trigger_source="dev_supervisor",
        component_id="voice_runtime",
        reason_code="unexpected_child_exit",
        action_kind=RepairActionKind.RESTART_RUNTIME_CHILD,
        risk_class=RepairRiskClass.R2_RESTART,
        preconditions=("same_local_revision", "restart_budget_available"),
        max_attempts=max_attempts,
        rolling_window_seconds=rolling_window_seconds,
        cooldown_seconds=cooldown_seconds,
        backoff_multiplier=backoff_multiplier,
        verification_contract="startup_readiness_and_liveness_stabilization",
        health_states=(HealthState.FAILED,),
        idempotent=False,
        reversible=True,
        automatic=True,
    )


def build_runtime_liveness_policy(
    *,
    max_attempts: int = 3,
    rolling_window_seconds: float = 300.0,
    cooldown_seconds: float = 2.0,
    backoff_multiplier: float = 2.0,
) -> RepairPolicy:
    return RepairPolicy(
        policy_id="supervisor-runtime-unresponsive-v1",
        version=1,
        trigger_source="dev_supervisor",
        component_id="voice_runtime",
        reason_code="runtime_unresponsive",
        action_kind=RepairActionKind.RESTART_RUNTIME_CHILD,
        risk_class=RepairRiskClass.R2_RESTART,
        preconditions=("same_local_revision", "restart_budget_available"),
        max_attempts=max_attempts,
        rolling_window_seconds=rolling_window_seconds,
        cooldown_seconds=cooldown_seconds,
        backoff_multiplier=backoff_multiplier,
        verification_contract="startup_readiness_and_liveness_stabilization",
        health_states=(HealthState.FAILED,),
        idempotent=False,
        reversible=True,
        automatic=True,
    )


def _delay_for_budget_index(policy: RepairPolicy, budget_index: int) -> float:
    if budget_index <= 0:
        raise ValueError("budget_index must be positive")
    return policy.cooldown_seconds * (policy.backoff_multiplier ** (budget_index - 1))


def evaluate_restart_budget(
    policy: RepairPolicy,
    attempts: Iterable[RepairAttempt],
    *,
    now_epoch: float,
) -> RestartBudgetDecision:
    all_attempts = tuple(
        sorted(
            (
                attempt
                for attempt in attempts
                if attempt.policy_id == policy.policy_id
                and attempt.policy_version == policy.version
            ),
            key=lambda attempt: (
                attempt.started_at_epoch,
                attempt.attempt_number,
                attempt.attempt_id,
            ),
        )
    )
    # A short successful stabilization proves one repair attempt recovered the
    # runtime. It does not forgive crash-loop history. Attempts age out only after
    # the configured rolling window has passed.
    cutoff = now_epoch - policy.rolling_window_seconds
    recent = tuple(
        attempt for attempt in all_attempts if attempt.started_at_epoch >= cutoff
    )
    if len(recent) >= policy.max_attempts:
        return RestartBudgetDecision(
            allowed=False,
            exhausted=True,
            attempt_number=None,
            budget_index=None,
            wait_seconds=0.0,
            recent_attempts=len(recent),
        )

    next_attempt_number = (
        max((attempt.attempt_number for attempt in all_attempts), default=0) + 1
    )
    budget_index = len(recent) + 1
    if recent:
        latest = recent[-1]
        if latest.next_retry_eligible_epoch is not None:
            wait_seconds = max(
                0.0,
                latest.next_retry_eligible_epoch - now_epoch,
            )
        else:
            base_epoch = (
                latest.finished_at_epoch
                if latest.finished_at_epoch is not None
                else latest.started_at_epoch
            )
            wait_seconds = max(
                0.0,
                base_epoch + _delay_for_budget_index(policy, budget_index) - now_epoch,
            )
    else:
        wait_seconds = _delay_for_budget_index(policy, budget_index)

    return RestartBudgetDecision(
        allowed=True,
        exhausted=False,
        attempt_number=next_attempt_number,
        budget_index=budget_index,
        wait_seconds=wait_seconds,
        recent_attempts=len(recent),
    )


class SupervisorRepairController:
    """Build and persist bounded supervisor repair attempts."""

    def __init__(
        self,
        incidents: IncidentService,
        *,
        policy: RepairPolicy | None = None,
        additional_policies: Iterable[RepairPolicy] = (),
    ) -> None:
        self._incidents = incidents
        self.policy = policy or build_runtime_child_exit_policy()
        policies = (self.policy, *tuple(additional_policies))
        self.registry = RepairRegistry(policies)

        restart_policies = tuple(
            candidate
            for candidate in policies
            if candidate.component_id == "voice_runtime"
            and candidate.action_kind is RepairActionKind.RESTART_RUNTIME_CHILD
        )
        if not restart_policies:
            raise ValueError("supervisor requires at least one runtime restart policy")
        self._restart_circuit_breaker_max_attempts = min(
            candidate.max_attempts for candidate in restart_policies
        )
        self._restart_circuit_breaker_window_seconds = max(
            candidate.rolling_window_seconds for candidate in restart_policies
        )

    def close_interrupted_attempts(
        self, *, now_epoch: float
    ) -> tuple[RepairAttempt, ...]:
        """Attempts left without an outcome because the supervisor itself
        stopped mid-repair (owner PC, 22 Dec 2026: two restarts with no
        result) are closed as inconclusive, never as recovered."""

        closed = []
        for attempt in self._incidents.list_unfinished_repair_attempts():
            snapshot = attempt.policy_snapshot
            if snapshot is None:
                continue
            verification = RepairVerificationResult.create(
                verifier_id="external_runtime_supervisor",
                verifier_version=1,
                contract_id=snapshot.verification_contract,
                status=RepairVerificationStatus.INCONCLUSIVE,
                summary="supervisor_stopped_before_verification",
                evidence_references=(),
                observed_at_epoch=now_epoch,
            )
            completed = attempt.complete(
                execution_result="supervisor stopped during repair",
                verification=verification,
                now_epoch=now_epoch,
            )
            closed.append(self._incidents.record_repair_attempt(completed))
        return tuple(closed)

    def plan_unexpected_exit(
        self,
        *,
        exit_code: int | None,
        commit_sha: str,
        now_epoch: float,
    ) -> SupervisorRepairPlan:
        return self._plan_runtime_failure(
            reason_code="unexpected_child_exit",
            exit_code=exit_code,
            commit_sha=commit_sha,
            now_epoch=now_epoch,
            title="JARVIS runtime child exited unexpectedly",
            symptom=f"voice runtime child exited unexpectedly (exit_code={exit_code})",
        )

    def plan_liveness_failure(
        self,
        *,
        commit_sha: str,
        now_epoch: float,
    ) -> SupervisorRepairPlan:
        return self._plan_runtime_failure(
            reason_code="runtime_unresponsive",
            exit_code=None,
            commit_sha=commit_sha,
            now_epoch=now_epoch,
            title="JARVIS runtime became unresponsive",
            symptom="authenticated runtime liveness probes repeatedly failed",
        )

    def _plan_runtime_failure(
        self,
        *,
        reason_code: str,
        exit_code: int | None,
        commit_sha: str,
        now_epoch: float,
        title: str,
        symptom: str,
    ) -> SupervisorRepairPlan:
        fingerprint = CrashFingerprint.create(
            exit_code=exit_code,
            phase=SupervisorFailurePhase.RUNTIME,
            reason_code=reason_code,
            component_ids=("voice_runtime",),
            commit_sha=commit_sha,
        )
        incident = self._find_or_create_incident(
            fingerprint,
            title=title,
            symptom=symptom,
            now_epoch=now_epoch,
        )
        trigger = RepairTrigger.create(
            component_id="voice_runtime",
            reason_code=reason_code,
            source="dev_supervisor",
            health_state=HealthState.FAILED,
            process_exit_code=exit_code,
            evidence_references=(fingerprint.evidence_reference,),
            correlation_id=fingerprint.fingerprint_id,
            observed_at_epoch=now_epoch,
        )
        matched = self.registry.match(trigger)
        if matched is None:
            raise RuntimeError(
                f"runtime repair policy is not registered: {reason_code}"
            )

        target_budget = self._target_restart_circuit_breaker(now_epoch=now_epoch)
        if target_budget is not None:
            self._record_budget_exhaustion(
                incident,
                fingerprint,
                now_epoch=now_epoch,
            )
            return SupervisorRepairPlan(
                fingerprint=fingerprint,
                incident=incident,
                trigger=trigger,
                policy=matched,
                action=None,
                budget=target_budget,
            )

        attempts = self._incidents.list_repair_attempts(
            incident.incident_id,
            limit=max(matched.max_attempts * 10, 100),
        )
        budget = evaluate_restart_budget(
            matched,
            attempts,
            now_epoch=now_epoch,
        )
        if budget.exhausted:
            self._record_budget_exhaustion(
                incident,
                fingerprint,
                now_epoch=now_epoch,
            )
            return SupervisorRepairPlan(
                fingerprint=fingerprint,
                incident=incident,
                trigger=trigger,
                policy=matched,
                action=None,
                budget=budget,
            )

        action = self.registry.action_for(trigger, now_epoch=now_epoch)
        if action is None:
            raise RuntimeError("registered runtime repair produced no action")
        return SupervisorRepairPlan(
            fingerprint=fingerprint,
            incident=incident,
            trigger=trigger,
            policy=matched,
            action=action,
            budget=budget,
        )

    def _target_restart_circuit_breaker(
        self,
        *,
        now_epoch: float,
    ) -> RestartBudgetDecision | None:
        """Stop restart storms across policies, incidents and crash fingerprints."""

        attempts = self._incidents.list_component_repair_attempts(
            "voice_runtime",
            action_kind=RepairActionKind.RESTART_RUNTIME_CHILD,
            limit=max(self._restart_circuit_breaker_max_attempts * 50, 500),
        )
        cutoff = now_epoch - self._restart_circuit_breaker_window_seconds
        recent = tuple(
            attempt for attempt in attempts if attempt.started_at_epoch >= cutoff
        )
        if len(recent) < self._restart_circuit_breaker_max_attempts:
            return None
        return RestartBudgetDecision(
            allowed=False,
            exhausted=True,
            attempt_number=None,
            budget_index=None,
            wait_seconds=0.0,
            recent_attempts=len(recent),
        )

    def start_attempt(
        self,
        plan: SupervisorRepairPlan,
        *,
        current_revision: str,
        now_epoch: float,
    ) -> RepairAttempt:
        if plan.action is None:
            raise RuntimeError("cannot start an exhausted repair plan")
        if plan.budget.attempt_number is None:
            raise RuntimeError("repair plan has no attempt number")

        self.registry.assert_executable(
            plan.trigger,
            plan.action,
            execution_context=RepairExecutionContext(
                expected_revision=plan.fingerprint.commit_sha,
                current_revision=current_revision,
                restart_budget_available=(
                    plan.budget.allowed and not plan.budget.exhausted
                ),
            ),
        )

        attempt = RepairAttempt.start(
            incident_id=plan.incident.incident_id,
            trigger=plan.trigger,
            policy=plan.policy,
            action=plan.action,
            attempt_number=plan.budget.attempt_number,
            now_epoch=now_epoch,
        )
        return self._incidents.record_repair_attempt(attempt)

    def complete_attempt(
        self,
        plan: SupervisorRepairPlan,
        attempt: RepairAttempt,
        *,
        execution_result: str,
        verification_status: RepairVerificationStatus,
        verification_summary: str,
        post_repair_evidence: Iterable[str] = (),
        now_epoch: float,
    ) -> RepairAttempt:
        budget_index = plan.budget.budget_index
        if budget_index is None:
            raise RuntimeError("repair plan has no budget index")
        next_retry_eligible_epoch = now_epoch + _delay_for_budget_index(
            plan.policy,
            budget_index + 1,
        )
        evidence = tuple(post_repair_evidence)
        verification = RepairVerificationResult.create(
            verifier_id="external_runtime_supervisor",
            verifier_version=1,
            contract_id=plan.policy.verification_contract,
            status=verification_status,
            summary=verification_summary,
            evidence_references=evidence,
            observed_at_epoch=now_epoch,
        )
        completed = attempt.complete(
            execution_result=execution_result,
            verification=verification,
            post_repair_evidence=evidence,
            next_retry_eligible_epoch=next_retry_eligible_epoch,
            now_epoch=now_epoch,
        )
        return self._incidents.record_repair_attempt(completed)

    def _find_or_create_incident(
        self,
        fingerprint: CrashFingerprint,
        *,
        title: str,
        symptom: str,
        now_epoch: float,
    ) -> IncidentRecord:
        for incident in self._incidents.list_recent(limit=100):
            if incident.status not in {
                IncidentStatus.OPEN,
                IncidentStatus.INVESTIGATING,
                IncidentStatus.MITIGATED,
            }:
                continue
            if "voice_runtime" not in incident.affected_components:
                continue
            if any(
                evidence.reference == fingerprint.evidence_reference
                for evidence in incident.evidence
            ):
                return incident

        incident = self._incidents.create_manual(
            title=title,
            symptom=symptom,
            affected_components=("voice_runtime",),
            severity=IncidentSeverity.ERROR,
            now_epoch=now_epoch,
        )
        evidence = EvidenceReference.create(
            kind="crash_fingerprint",
            reference=fingerprint.evidence_reference,
            summary=(
                f"reason={fingerprint.reason_code}; "
                f"exit_code={fingerprint.exit_code}; "
                f"commit={fingerprint.commit_sha[:12]}"
            ),
            component_id="voice_runtime",
            occurred_at_epoch=now_epoch,
        )
        return self._incidents.add_evidence(
            incident.incident_id,
            evidence,
            now_epoch=now_epoch,
        )

    def _record_budget_exhaustion(
        self,
        incident: IncidentRecord,
        fingerprint: CrashFingerprint,
        *,
        now_epoch: float,
    ) -> None:
        reference = f"repair_budget_exhausted:{fingerprint.fingerprint_id}"
        if any(item.reference == reference for item in incident.evidence):
            return
        evidence = EvidenceReference.create(
            kind="repair_budget_exhausted",
            reference=reference,
            summary=(
                "runtime restart budget exhausted; automatic restart stopped "
                "and owner escalation is required"
            ),
            component_id="voice_runtime",
            occurred_at_epoch=now_epoch,
        )
        self._incidents.add_evidence(
            incident.incident_id,
            evidence,
            now_epoch=now_epoch,
        )
