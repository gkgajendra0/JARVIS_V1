"""Deterministic incident grouping and engineering-memory lifecycle."""

from __future__ import annotations

import time
from dataclasses import replace

from jarvis.incidents.models import (
    EvidenceReference,
    IncidentRecord,
    IncidentSeverity,
    IncidentStatus,
)
from jarvis.incidents.store import SqliteIncidentStore
from jarvis.self_model.health import HealthSnapshot, HealthState
from jarvis.self_repair.domain import RepairActionKind, RepairAttempt

# A recurring problem keeps one incident; keep its first and newest evidence.
_MAX_EVIDENCE_KEPT = 200


def _bounded(incident: IncidentRecord) -> IncidentRecord:
    if len(incident.evidence) <= _MAX_EVIDENCE_KEPT:
        return incident
    kept = (incident.evidence[0], *incident.evidence[-(_MAX_EVIDENCE_KEPT - 1) :])
    return replace(incident, evidence=kept)


class IncidentService:
    def __init__(
        self,
        store: SqliteIncidentStore,
        *,
        grouping_window_seconds: float = 15 * 60,
    ) -> None:
        if grouping_window_seconds <= 0:
            raise ValueError("grouping_window_seconds must be positive")
        self._store = store
        self._grouping_window_seconds = grouping_window_seconds

    def create_manual(
        self,
        *,
        symptom: str,
        affected_components: tuple[str, ...] | list[str] = (),
        title: str = "Owner-reported JARVIS issue",
        severity: IncidentSeverity = IncidentSeverity.WARNING,
        now_epoch: float | None = None,
    ) -> IncidentRecord:
        incident = IncidentRecord.create(
            title=title,
            symptom=symptom,
            affected_components=affected_components,
            severity=severity,
            now_epoch=now_epoch,
        )
        self._store.upsert(incident)
        return incident

    def record_health_transition(
        self,
        previous: HealthSnapshot,
        current: HealthSnapshot,
    ) -> IncidentRecord | None:
        if previous.state == current.state:
            return None
        if current.state not in {HealthState.DEGRADED, HealthState.FAILED}:
            return None
        now = current.evaluated_at_epoch
        title = f"{current.component_id} became {current.state.value}"
        existing = self._recent_open_for_component(
            current.component_id,
            now_epoch=now,
        ) or self._same_problem(current.component_id, title)
        if existing is not None and existing.status is IncidentStatus.MITIGATED:
            # The same problem is back: one incident that counts its returns.
            existing = replace(existing, status=IncidentStatus.OPEN)
        incident = existing or IncidentRecord.create(
            title=title,
            symptom="; ".join(current.summaries) or ", ".join(current.reason_codes),
            affected_components=(current.component_id,),
            severity=(
                IncidentSeverity.ERROR
                if current.state is HealthState.FAILED
                else IncidentSeverity.WARNING
            ),
            now_epoch=now,
        )
        evidence = EvidenceReference.create(
            kind="health_transition",
            reference=f"health:{current.component_id}:{int(now)}",
            summary=(
                f"{previous.state.value} -> {current.state.value}; "
                f"reasons={','.join(current.reason_codes)}"
            ),
            component_id=current.component_id,
            occurred_at_epoch=now,
        )
        incident = _bounded(incident.add_evidence(evidence, now_epoch=now))
        self._store.upsert(incident)
        return incident

    def record_signal(
        self,
        *,
        title: str,
        symptom: str,
        component_id: str,
        evidence_kind: str,
        evidence_summary: str,
        severity: IncidentSeverity = IncidentSeverity.WARNING,
        now_epoch: float | None = None,
    ) -> IncidentRecord:
        """One observed failure of a kind: the active incident with this title
        gains evidence (and reopens if it was mitigated), else a new one starts.
        Repeats of the same problem therefore count up on one incident."""

        now = time.time() if now_epoch is None else float(now_epoch)
        existing = self._same_problem(component_id, title)
        if existing is not None and existing.status is IncidentStatus.MITIGATED:
            existing = replace(existing, status=IncidentStatus.OPEN)
        incident = existing or IncidentRecord.create(
            title=title,
            symptom=symptom,
            affected_components=(component_id,),
            severity=severity,
            now_epoch=now,
        )
        evidence = EvidenceReference.create(
            kind=evidence_kind,
            reference=f"signal:{evidence_kind}:{component_id}:{now:.3f}",
            summary=evidence_summary,
            component_id=component_id,
            occurred_at_epoch=now,
        )
        incident = _bounded(incident.add_evidence(evidence, now_epoch=now))
        self._store.upsert(incident)
        return incident

    def record_recovery(
        self,
        previous: HealthSnapshot,
        current: HealthSnapshot,
    ) -> tuple[IncidentRecord, ...]:
        """A component back to healthy: its open incidents become mitigated.

        Mitigated, not resolved: the symptom is gone but no root cause or fix
        is known. Incidents under investigation are left to their investigator.
        Owner PC, 23 Dec 2026: 14 incidents since 25 Oct were all still "open".
        """

        if previous.state not in {HealthState.DEGRADED, HealthState.FAILED}:
            return ()
        if current.state is not HealthState.HEALTHY:
            return ()
        now = current.evaluated_at_epoch
        mitigated = []
        for incident in self._store.list_recent(limit=100, status=IncidentStatus.OPEN):
            if current.component_id not in incident.affected_components:
                continue
            evidence = EvidenceReference.create(
                kind="health_transition",
                reference=f"health:{current.component_id}:{int(now)}:recovered",
                summary=f"{previous.state.value} -> healthy",
                component_id=current.component_id,
                occurred_at_epoch=now,
            )
            updated = replace(
                _bounded(incident.add_evidence(evidence, now_epoch=now)),
                status=IncidentStatus.MITIGATED,
            )
            self._store.upsert(updated)
            mitigated.append(updated)
        return tuple(mitigated)

    def add_evidence(
        self,
        incident_id: str,
        evidence: EvidenceReference,
        *,
        now_epoch: float | None = None,
    ) -> IncidentRecord:
        incident = self._require(incident_id)
        updated = incident.add_evidence(evidence, now_epoch=now_epoch)
        self._store.upsert(updated)
        return updated

    def resolve(
        self,
        incident_id: str,
        *,
        root_cause: str,
        accepted_fix: str,
        regression_tests: tuple[str, ...] | list[str] = (),
        commit_sha: str | None = None,
        pr_number: int | None = None,
        deployment_result: str | None = None,
        rollback_status: str | None = None,
        lessons: tuple[str, ...] | list[str] = (),
        now_epoch: float | None = None,
    ) -> IncidentRecord:
        incident = self._require(incident_id)
        resolved = incident.resolve(
            root_cause=root_cause,
            accepted_fix=accepted_fix,
            regression_tests=regression_tests,
            commit_sha=commit_sha,
            pr_number=pr_number,
            deployment_result=deployment_result,
            rollback_status=rollback_status,
            lessons=lessons,
            now_epoch=now_epoch,
        )
        self._store.upsert(resolved)
        return resolved

    def record_repair_attempt(self, attempt: RepairAttempt) -> RepairAttempt:
        """Persist a repair attempt under its canonical incident."""

        self._require(attempt.incident_id)
        self._store.upsert_repair_attempt(attempt)
        return attempt

    def list_unfinished_repair_attempts(self) -> tuple[RepairAttempt, ...]:
        return self._store.list_unfinished_repair_attempts()

    def get_repair_attempt(self, attempt_id: str) -> RepairAttempt | None:
        return self._store.get_repair_attempt(attempt_id)

    def list_repair_attempts(
        self,
        incident_id: str,
        *,
        limit: int = 100,
    ) -> tuple[RepairAttempt, ...]:
        self._require(incident_id)
        return self._store.list_repair_attempts(incident_id, limit=limit)

    def list_component_repair_attempts(
        self,
        component_id: str,
        *,
        action_kind: RepairActionKind | None = None,
        limit: int = 500,
    ) -> tuple[RepairAttempt, ...]:
        """Return bounded repair attempts across incidents for one component."""

        return self._store.list_repair_attempts_for_component(
            component_id,
            action_kind=action_kind,
            limit=limit,
        )

    def similar_resolved(
        self,
        component_id: str,
        *,
        limit: int = 10,
    ) -> tuple[IncidentRecord, ...]:
        normalized = str(component_id).strip().lower()
        return tuple(
            incident
            for incident in self._store.list_recent(
                limit=max(limit * 5, limit),
                status=IncidentStatus.RESOLVED,
            )
            if normalized in incident.affected_components
        )[:limit]

    def list_recent(
        self,
        *,
        limit: int = 50,
        status: IncidentStatus | None = None,
    ) -> tuple[IncidentRecord, ...]:
        """Return bounded recent engineering incidents through the service API."""

        return self._store.list_recent(limit=limit, status=status)

    def get(self, incident_id: str) -> IncidentRecord | None:
        """Return one canonical incident without exposing the underlying store."""

        return self._store.get(str(incident_id).strip())

    def mark_investigating(
        self,
        incident_id: str,
        *,
        now_epoch: float | None = None,
    ) -> IncidentRecord:
        """Move one active incident into investigation without reopening terminal truth."""

        incident = self._require(incident_id)
        if incident.status in {IncidentStatus.RESOLVED, IncidentStatus.CLOSED}:
            raise ValueError("resolved or closed incident cannot enter investigation")
        if incident.status is IncidentStatus.INVESTIGATING:
            return incident
        timestamp = time.time() if now_epoch is None else float(now_epoch)
        if timestamp <= 0:
            raise ValueError("now_epoch must be positive")
        updated = replace(
            incident,
            status=IncidentStatus.INVESTIGATING,
            updated_at_epoch=timestamp,
        )
        self._store.upsert(updated)
        return updated

    def _recent_open_for_component(
        self,
        component_id: str,
        *,
        now_epoch: float,
    ) -> IncidentRecord | None:
        for incident in self._store.list_recent(limit=50):
            if incident.status not in {
                IncidentStatus.OPEN,
                IncidentStatus.INVESTIGATING,
                IncidentStatus.MITIGATED,
            }:
                continue
            if component_id not in incident.affected_components:
                continue
            if now_epoch - incident.updated_at_epoch <= self._grouping_window_seconds:
                return incident
        return None

    def _same_problem(self, component_id: str, title: str) -> IncidentRecord | None:
        """The newest active incident of this component with the same title."""

        for incident in self._store.list_recent(limit=100):
            if incident.status not in {IncidentStatus.OPEN, IncidentStatus.MITIGATED}:
                continue
            if component_id in incident.affected_components and incident.title == title:
                return incident
        return None

    def _require(self, incident_id: str) -> IncidentRecord:
        incident = self._store.get(incident_id)
        if incident is None:
            raise KeyError(f"unknown incident: {incident_id}")
        return incident
