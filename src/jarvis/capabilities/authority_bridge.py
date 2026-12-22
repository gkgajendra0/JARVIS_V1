"""Canonical Step-3 authority binding for governed capability execution."""

from __future__ import annotations

import os
import pathlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from jarvis.authority.approval import ApprovalError, ApprovalService
from jarvis.authority.audit import AuditEvent, SqliteAuditEventStore
from jarvis.authority.local_opa import LocalOpaError, ManagedOpaServer
from jarvis.authority.permit import PermitRegistry
from jarvis.authority.policy import OpaPolicyEngine
from jarvis.authority.proposal import ActionProposal
from jarvis.authority.risk import RiskClassifier
from jarvis.authority.service import AuthorityError, AuthorityService
from jarvis.authority.session import (
    AuthoritySession,
    WindowsSessionProvider,
    WindowsWtsSessionProvider,
)
from jarvis.authority.spoken_confirmation import (
    SESSION_MODE,
    SessionOwnerVerifier,
    SpokenConfirmationVerifier,
    owner_verification_mode,
)
from jarvis.authority.strong_approval import StrongApprovalService
from jarvis.authority.types import (
    ActionOrigin,
    ApprovalMethod,
    ApprovalRequirement,
    AttentionState,
    AuthorityEffect,
    InteractionContext,
    RiskClass,
    TrustTier,
)
from jarvis.authority.verifier import WindowsHelloVerifier
from jarvis.authority.windows_session_events import WindowsSessionEventMonitor
from jarvis.capabilities.execution import PreparedCapability
from jarvis.capabilities.models import CapabilityResult
from jarvis.performance import stages as perf_timing

_TRUSTED_OWNER_TTL_SECONDS = 30.0 * 60.0
# Opt-in (default OFF, owner decision pending): reuse a Windows Hello verification
# across wake sessions for as long as the SAME unlocked Windows session lasts
# (lock/unlock, user switch, session generation change or expiry invalidate it).
# Only ever widens reuse for the same risk band the per-conversation trust
# already covers (above ROUTINE, below CRITICAL, direct-user origin, no
# fresh-strong requirement). See docs/GENERIC_HANDS_INTELLIGENCE_2026-12-12.md §11.
RUNTIME_OWNER_TRUST_ENV = "JARVIS_RUNTIME_OWNER_TRUST"


def runtime_owner_trust_enabled() -> bool:
    return os.environ.get(RUNTIME_OWNER_TRUST_ENV, "").strip() == "1"


_PROPOSAL_APPROVAL_TTL_SECONDS = 120.0


class CapabilityAuthorizationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AuthorizedCapability:
    proposal: ActionProposal
    context: InteractionContext
    permit_id: str
    windows_session: AuthoritySession
    security_epoch: int
    session_epoch: int = 0


def _default_audit_path() -> pathlib.Path:
    configured = os.getenv("JARVIS_AUTHORITY_AUDIT_DB")
    if configured:
        return pathlib.Path(configured).expanduser()
    return pathlib.Path.home() / ".jarvis" / "authority" / "step7_audit.sqlite3"


class CapabilityAuthorityBroker:
    """Lazy canonical authority bridge with bounded owner-session trust.

    A successful direct-user strong verification establishes an in-memory T2 owner
    trust window for the same JARVIS session. Non-critical direct-user actions may
    reuse that trust while retaining fresh proposal-bound approval, permit, policy,
    and audit checks. Critical and restricted actions always require exact-action T3
    strong verification.
    """

    def __init__(
        self,
        *,
        trusted_session_ttl_seconds: float = _TRUSTED_OWNER_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        session_provider: WindowsSessionProvider | None = None,
        runtime_owner_trust: bool | None = None,
    ) -> None:
        if trusted_session_ttl_seconds <= 0:
            raise ValueError("trusted session ttl must be positive")
        self._lock = threading.RLock()
        self._closed = False
        self._opa: ManagedOpaServer | None = None
        self._authority: AuthorityService | None = None
        self._approvals: ApprovalService | None = None
        self._strong: StrongApprovalService | None = None
        self._audit: SqliteAuditEventStore | None = None
        self._risk_classifier = RiskClassifier()
        self._trusted_session_ttl_seconds = float(trusted_session_ttl_seconds)
        self._clock = clock
        self._trusted_sessions: dict[str, float] = {}
        self._runtime_owner_trust = (
            runtime_owner_trust_enabled()
            if runtime_owner_trust is None
            else runtime_owner_trust
        )
        # Owner decision 19 Dec 2026: hands-free mode replaces Windows Hello
        # with the unlocked Windows session plus a spoken yes for consequential
        # requests (jarvis.authority.spoken_confirmation).
        # Owner decision 22 Dec 2026: JARVIS_OWNER_VERIFICATION=session also
        # replaces Hello's fresh-consent prompts (SessionOwnerVerifier).
        self._owner_mode = owner_verification_mode()
        self._spoken_owner = self._owner_mode in {"spoken", SESSION_MODE}
        # (windows_session_id, user_sid_hash, generation) -> expiry
        self._runtime_trust: tuple[tuple[object, ...], float] | None = None
        self._owns_session_provider = session_provider is None
        self._session_provider = session_provider or WindowsWtsSessionProvider(
            event_monitor=WindowsSessionEventMonitor()
        )
        self._windows_session: AuthoritySession | None = None
        self._security_epoch = 0
        self._bound_session_ids: set[str] = set()
        self._session_epochs: dict[str, int] = {}

    @staticmethod
    def _same_windows_session(left: AuthoritySession, right: AuthoritySession) -> bool:
        return (
            left.session_id == right.session_id
            and left.windows_session_id == right.windows_session_id
            and left.windows_user_sid_hash == right.windows_user_sid_hash
            and left.generation == right.generation
        )

    def _invalidate_windows_authority(self) -> None:
        self._security_epoch += 1
        self._trusted_sessions.clear()
        self._runtime_trust = None
        if self._authority is not None:
            for session_id in self._bound_session_ids:
                self._authority.invalidate_session(session_id)
        self._bound_session_ids.clear()

    def _current_windows_session(self) -> AuthoritySession:
        try:
            current = self._session_provider.current_session()
        except Exception as exc:
            self._invalidate_windows_authority()
            self._windows_session = None
            raise CapabilityAuthorizationError(
                "Windows session evidence is unavailable"
            ) from exc
        if not isinstance(current, AuthoritySession) or not current.active_unlocked:
            self._invalidate_windows_authority()
            self._windows_session = None
            raise CapabilityAuthorizationError(
                "Windows session is not active and unlocked"
            )
        previous = self._windows_session
        self._windows_session = current
        if previous is not None and not self._same_windows_session(previous, current):
            self._invalidate_windows_authority()
            raise CapabilityAuthorizationError(
                "Windows session changed; fresh authorization is required"
            )
        return current

    def _ensure_started(self) -> None:
        with self._lock:
            if self._authority is not None:
                return
            audit_path = _default_audit_path()
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            audit = SqliteAuditEventStore(audit_path)
            opa = ManagedOpaServer()
            try:
                opa.start()
            except Exception:
                audit.close()
                raise
            approvals = ApprovalService()
            self._opa = opa
            self._audit = audit
            self._approvals = approvals
            self._strong = StrongApprovalService(
                approvals=approvals,
                verifier=(
                    SessionOwnerVerifier()
                    if self._owner_mode == SESSION_MODE
                    else SpokenConfirmationVerifier()
                    if self._spoken_owner
                    else WindowsHelloVerifier()
                ),
            )
            self._authority = AuthorityService(
                risk_classifier=self._risk_classifier,
                policy_engine=OpaPolicyEngine(
                    endpoint=opa.endpoint, liveness=opa.is_running
                ),
                approvals=approvals,
                audit_store=audit,
                permits=PermitRegistry(),
            )

    def prewarm(self) -> None:
        """Start OPA and open the audit store only: no session trust, approval,
        permit or decision. A no-op once the broker has been closed, so a late
        prewarm can never recreate infrastructure after shutdown."""

        with self._lock:
            if self._closed or self._authority is not None:
                return
            with perf_timing.stage("authority_cold_start"):
                self._ensure_started()

    def _trusted_session_available(self, session_id: str) -> bool:
        with self._lock:
            expires_at = self._trusted_sessions.get(session_id)
            if expires_at is None:
                return False
            if self._clock() >= expires_at:
                self._trusted_sessions.pop(session_id, None)
                return False
            return True

    def _remember_trusted_session(self, session_id: str) -> None:
        with self._lock:
            self._trusted_sessions[session_id] = (
                self._clock() + self._trusted_session_ttl_seconds
            )

    @staticmethod
    def _windows_trust_key(windows: AuthoritySession) -> tuple[object, ...]:
        return (
            windows.windows_session_id,
            windows.windows_user_sid_hash,
            windows.generation,
        )

    def _runtime_trust_available(self, windows: AuthoritySession) -> bool:
        if not self._runtime_owner_trust:
            return False
        with self._lock:
            trust = self._runtime_trust
            if trust is None:
                return False
            key, expires_at = trust
            if key != self._windows_trust_key(windows) or self._clock() >= expires_at:
                self._runtime_trust = None
                return False
            return True

    def _remember_runtime_trust(self, windows: AuthoritySession) -> None:
        if not self._runtime_owner_trust:
            return
        with self._lock:
            self._runtime_trust = (
                self._windows_trust_key(windows),
                self._clock() + self._trusted_session_ttl_seconds,
            )

    def _grant_trusted_session_approval(
        self,
        *,
        proposal: ActionProposal,
        risk_class: RiskClass,
    ) -> str:
        approvals = self._approvals
        if approvals is None:
            raise CapabilityAuthorizationError("approval runtime is unavailable")

        if risk_class is RiskClass.PERSISTENT_OR_EXTERNAL:
            requirement = ApprovalRequirement.EXPLICIT
            # A direct-user command is the exact explicit instruction. SPOKEN is the
            # existing EXPLICIT-level method for direct voice/text owner commands.
            method = ApprovalMethod.SPOKEN
        else:
            requirement = ApprovalRequirement.DIRECT_INTENT
            method = ApprovalMethod.DIRECT_INTENT

        try:
            pending = approvals.request(
                proposal,
                session_id=proposal.session_id,
                requirement=requirement,
                ttl_seconds=_PROPOSAL_APPROVAL_TTL_SECONDS,
            )
            granted = approvals.grant(
                pending.approval_id,
                proposal=proposal,
                session_id=proposal.session_id,
                method=method,
            )
        except ApprovalError as exc:
            raise CapabilityAuthorizationError(str(exc)) from exc
        return granted.approval_id

    def authorize(self, prepared: PreparedCapability) -> AuthorizedCapability:
        waited = time.perf_counter()
        with self._lock:
            perf_timing.record("authority_lock_wait", perf_timing.elapsed_ms(waited))
            return self._authorize(prepared)

    def authorize_fresh_owner(
        self, prepared: PreparedCapability
    ) -> AuthorizedCapability:
        """Exact-request consent, with no cached T2 or new cross-purpose T2 grant."""
        waited = time.perf_counter()
        with self._lock:
            perf_timing.record("authority_lock_wait", perf_timing.elapsed_ms(waited))
            return self._authorize(prepared, require_fresh_strong=True)

    def _authorize(
        self, prepared: PreparedCapability, *, require_fresh_strong: bool = False
    ) -> AuthorizedCapability:
        with perf_timing.stage("windows_session_check"):
            windows_session = self._current_windows_session()
        try:
            if self._authority is None:
                with perf_timing.stage("authority_cold_start"):
                    self._ensure_started()
            else:
                self._ensure_started()
        except LocalOpaError as exc:
            raise CapabilityAuthorizationError(str(exc)) from exc
        except OSError as exc:
            raise CapabilityAuthorizationError(
                "authority audit store is unavailable"
            ) from exc
        authority = self._authority
        strong = self._strong
        if authority is None or strong is None:
            raise CapabilityAuthorizationError("authority runtime did not initialize")

        proposal = ActionProposal.create(
            session_id=prepared.request.session_id,
            capability=prepared.request.capability_key,
            operation=prepared.request.operation,
            target=prepared.target,
            parameters=prepared.parameters,
            material_summary=prepared.material_summary,
            attributes=prepared.attributes,
            origin=prepared.request.origin,
            ttl_seconds=_PROPOSAL_APPROVAL_TTL_SECONDS,
        )
        assessment = self._risk_classifier.classify(prepared.attributes)
        session_id = prepared.request.session_id
        self._bound_session_ids.add(session_id)
        direct_user = prepared.request.origin is ActionOrigin.DIRECT_USER
        # A consequential step (save, send, delete, Enter, ...) always needs the
        # owner's consent to this exact request: Windows Hello, or a spoken yes.
        if isinstance(prepared.target, dict) and prepared.target.get(
            "owner_confirmation"
        ):
            require_fresh_strong = True
        can_reuse_owner_trust = (
            not require_fresh_strong
            and direct_user
            and RiskClass.ROUTINE < assessment.risk_class < RiskClass.CRITICAL
            and (
                # Spoken mode: the active, unlocked Windows session (checked
                # below on every action) stands in for the Hello prompt.
                self._spoken_owner
                or self._trusted_session_available(session_id)
                or self._runtime_trust_available(windows_session)
            )
        )

        approval_id: str | None = None
        used_strong_verification = False
        if assessment.risk_class is RiskClass.ROUTINE and not require_fresh_strong:
            context = InteractionContext(
                session_id=session_id,
                trust_tier=TrustTier.UNVERIFIED,
                windows_session_valid=True,
            )
        elif can_reuse_owner_trust:
            approval_id = self._grant_trusted_session_approval(
                proposal=proposal,
                risk_class=assessment.risk_class,
            )
            context = InteractionContext(
                session_id=session_id,
                trust_tier=TrustTier.CORROBORATED_OWNER,
                attention_state=AttentionState.ATTENTIVE,
                actor_unambiguous=True,
                windows_session_valid=True,
            )
        else:
            # Human time (Windows Hello) is measured apart from machine time.
            with perf_timing.stage("human_strong_verification"):
                outcome = strong.verify_and_resolve(
                    proposal=proposal,
                    session_id=session_id,
                )
            if not outcome.granted:
                reasons = ",".join(outcome.verification.reason_codes) or "not_verified"
                raise CapabilityAuthorizationError(
                    f"strong owner verification was not granted: {reasons}"
                )
            approval_id = outcome.approval.approval_id
            used_strong_verification = True
            context = InteractionContext(
                session_id=session_id,
                trust_tier=TrustTier.VERIFIED_OWNER,
                attention_state=AttentionState.ATTENTIVE,
                actor_unambiguous=True,
                windows_session_valid=True,
            )

        # Hello can be open long enough for a Windows security transition.
        with perf_timing.stage("windows_session_check"):
            self._current_windows_session()
        with perf_timing.stage("authority_decision"):
            decision = authority.evaluate(
                proposal=proposal,
                context=context,
                approval_id=approval_id,
            )
        if (
            decision.effect is not AuthorityEffect.ALLOW
            or decision.execution_permit is None
        ):
            reasons = ",".join(decision.reason_codes) or "authority_denied"
            raise CapabilityAuthorizationError(
                f"authority denied capability: {reasons}"
            )

        if used_strong_verification and direct_user and not require_fresh_strong:
            self._remember_trusted_session(session_id)
            self._remember_runtime_trust(windows_session)

        return AuthorizedCapability(
            proposal=proposal,
            context=context,
            permit_id=decision.execution_permit.permit_id,
            windows_session=windows_session,
            security_epoch=self._security_epoch,
            session_epoch=self._session_epochs.get(session_id, 0),
        )

    def validate_binding(self, authorized: AuthorizedCapability) -> None:
        """Recheck an already-consumed read's turn lease without minting a permit."""
        with self._lock:
            current = self._current_windows_session()
            if (
                authorized.security_epoch != self._security_epoch
                or authorized.session_epoch
                != self._session_epochs.get(authorized.context.session_id, 0)
                or not self._same_windows_session(authorized.windows_session, current)
                or self._clock() >= authorized.proposal.expires_at_monotonic
                or not authorized.proposal.has_valid_fingerprint()
            ):
                raise CapabilityAuthorizationError(
                    "personal context authorization expired or invalidated"
                )

    def invalidate_session(self, session_id: str) -> None:
        with self._lock:
            self._session_epochs[session_id] = (
                self._session_epochs.get(session_id, 0) + 1
            )
            self._trusted_sessions.pop(session_id, None)
            self._bound_session_ids.discard(session_id)
            if self._authority is not None:
                self._authority.invalidate_session(session_id)

    def consume(self, authorized: AuthorizedCapability) -> None:
        with self._lock:
            self._consume(authorized)

    def _consume(self, authorized: AuthorizedCapability) -> None:
        current = self._current_windows_session()
        if (
            authorized.security_epoch != self._security_epoch
            or authorized.session_epoch
            != self._session_epochs.get(authorized.context.session_id, 0)
            or not self._same_windows_session(authorized.windows_session, current)
        ):
            raise CapabilityAuthorizationError(
                "Windows session authorization was invalidated"
            )
        if (
            authorized.context.trust_tier is TrustTier.CORROBORATED_OWNER
            # Spoken mode: the trust is the same active, unlocked Windows
            # session, re-checked just above; there is no Hello grant to expire.
            and not self._spoken_owner
            and not self._trusted_session_available(authorized.context.session_id)
        ):
            self._invalidate_windows_authority()
            raise CapabilityAuthorizationError("Windows session owner trust expired")
        authority = self._authority
        if authority is None:
            raise CapabilityAuthorizationError("authority runtime is unavailable")
        try:
            authority.revalidate_and_consume(
                permit_id=authorized.permit_id,
                proposal=authorized.proposal,
                context=authorized.context,
            )
        except AuthorityError as exc:
            raise CapabilityAuthorizationError(str(exc)) from exc

    def audit_result(
        self,
        *,
        session_id: str,
        authorized: AuthorizedCapability,
        result: CapabilityResult,
    ) -> None:
        audit = self._audit
        if audit is None:
            return
        audit.append(
            AuditEvent.create(
                event_type="capability_execution_result",
                component="capability_runtime",
                session_id=session_id,
                proposal_id=authorized.proposal.proposal_id,
                proposal_fingerprint=authorized.proposal.fingerprint,
                reason_codes=((result.reason,) if result.reason else ()),
                metadata={
                    "capability": result.capability_key,
                    "operation": result.operation,
                    "status": result.status.value,
                    "elapsed_ms": round(result.elapsed_ms, 1),
                    "truncated": result.truncated,
                },
            )
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._invalidate_windows_authority()
            self._windows_session = None
            self._session_epochs.clear()
            if self._opa is not None:
                self._opa.close()
            if self._audit is not None:
                self._audit.close()
            self._opa = None
            self._audit = None
            self._authority = None
            self._approvals = None
            self._strong = None
            if self._owns_session_provider:
                self._session_provider.close()
