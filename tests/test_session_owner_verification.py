"""JARVIS_OWNER_VERIFICATION=session: no Windows Hello in daily use.

Owner decision 22 Dec 2026. The unlocked Windows session is the consent for
the owner's own memory and everyday actions; consequential Hands steps still
take a spoken yes; development-only actions are never granted here.
"""

from __future__ import annotations

import os
import types
from pathlib import Path

import pytest

from jarvis.authority.proposal import ActionProposal
from jarvis.authority.spoken_confirmation import (
    CONFIRMATION_REQUIRED,
    SessionOwnerVerifier,
    owner_verification_mode,
)
from jarvis.authority.types import ActionAttributes, ActionOrigin
from jarvis.authority.verifier import StrongVerificationStatus


def _proposal(capability, attributes, target=None, session_id="s1"):
    return ActionProposal.create(
        session_id=session_id,
        capability=capability,
        operation="op",
        target=target or {"x": 1},
        parameters={},
        material_summary="test",
        attributes=attributes,
        origin=ActionOrigin.DIRECT_USER,
    )


@pytest.mark.parametrize(
    ("value", "mode"),
    [("", "hello"), ("spoken", "spoken"), ("SESSION", "session"), ("off", "hello")],
)
def test_mode_setting(monkeypatch, tmp_path, value, mode):
    monkeypatch.setenv("JARVIS_MACHINE_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.setenv("JARVIS_OWNER_VERIFICATION", value)
    assert owner_verification_mode() == mode


def test_machine_json_setting_is_accepted_and_wins(monkeypatch, tmp_path):
    from jarvis.machine_config import save_machine_settings

    path = tmp_path / "machine.json"
    save_machine_settings({"JARVIS_OWNER_VERIFICATION": "session"}, path)
    monkeypatch.setenv("JARVIS_MACHINE_CONFIG", str(path))
    monkeypatch.delenv("JARVIS_OWNER_VERIFICATION", raising=False)
    assert owner_verification_mode() == "session"
    monkeypatch.setenv("JARVIS_OWNER_VERIFICATION", "")
    assert owner_verification_mode() == "session"


@pytest.mark.parametrize(
    ("capability", "attributes"),
    [
        ("memory:personal_learning", ActionAttributes(private_read=True)),
        (
            "memory:personal_context",
            ActionAttributes(
                private_read=True, persistent_write=True, destructive=True
            ),
        ),
        ("memory:conversation_history", ActionAttributes(destructive=True)),
        ("windows:volume", ActionAttributes(reversible_local_change=True)),
    ],
)
def test_own_memory_and_everyday_actions_need_no_prompt(capability, attributes):
    proposal = _proposal(capability, attributes)
    result = SessionOwnerVerifier().verify(proposal=proposal, session_id="s1")
    assert result.status is StrongVerificationStatus.VERIFIED
    assert result.verification_id
    assert result.is_bound_to(proposal=proposal, session_id="s1")


@pytest.mark.parametrize(
    ("capability", "attributes", "target"),
    [
        (
            "desktop:interact",
            ActionAttributes(reversible_local_change=True),
            {"owner_confirmation": True},
        ),
        ("files:local_write", ActionAttributes(destructive=True), None),
    ],
)
def test_consequential_hands_steps_still_need_a_spoken_yes(
    capability, attributes, target
):
    proposal = _proposal(capability, attributes, target)
    result = SessionOwnerVerifier().verify(proposal=proposal, session_id="s1")
    assert result.status is StrongVerificationStatus.CANCELED
    assert result.reason_codes == (CONFIRMATION_REQUIRED,)


def test_development_only_and_mismatched_requests_are_refused():
    verifier = SessionOwnerVerifier()
    dev = _proposal(
        "memory:personal_learning", ActionAttributes(self_modification=True)
    )
    assert (
        verifier.verify(proposal=dev, session_id="s1").status
        is StrongVerificationStatus.FAILED
    )
    other = _proposal("memory:personal_learning", ActionAttributes(private_read=True))
    assert (
        verifier.verify(proposal=other, session_id="s2").status
        is StrongVerificationStatus.ERROR
    )


def test_real_broker_grants_memory_without_hello_and_stops_when_locked(
    monkeypatch, tmp_path
):
    opa = os.environ.get("JARVIS_TEST_OPA_BINARY") or "/home/claude/opa"
    if not Path(opa).is_file():
        pytest.skip("real OPA binary not available")
    from jarvis.authority import verifier as verifier_module
    from jarvis.authority.session import AuthoritySession
    from jarvis.capabilities import authority_bridge
    from jarvis.capabilities.execution import PreparedCapability
    from jarvis.capabilities.models import CapabilityRequest

    def no_hello(*_args, **_kwargs):
        raise AssertionError("Windows Hello must not be used in session mode")

    monkeypatch.setenv("JARVIS_OWNER_VERIFICATION", "session")
    monkeypatch.setenv("JARVIS_OPA_PATH", opa)
    monkeypatch.setenv("JARVIS_AUTHORITY_AUDIT_DB", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setattr(verifier_module.WindowsHelloVerifier, "verify", no_hello)

    def session(unlocked):
        return AuthoritySession(
            session_id="wts:1",
            windows_session_id=1,
            windows_user_sid_hash="owner",
            active_unlocked=unlocked,
            generation=0,
            created_at_monotonic=1.0,
        )

    holder = {"session": session(True)}
    broker = authority_bridge.CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(
            current_session=lambda: holder["session"], close=lambda: None
        )
    )
    try:
        attributes = ActionAttributes(private_read=True, persistent_write=True)
        prepared = PreparedCapability(
            request=CapabilityRequest(
                session_id="memory-1",
                capability_key="memory:personal_learning",
                operation="open_session",
                parameters={},
                origin=ActionOrigin.DIRECT_USER,
            ),
            target={"subject": "owner"},
            parameters={},
            material_summary="open memory session",
            attributes=attributes,
            execution_payload={},
        )
        authorized = broker.authorize_fresh_owner(prepared)
        broker.consume(authorized)
        holder["session"] = session(False)
        with pytest.raises(authority_bridge.CapabilityAuthorizationError):
            broker.authorize_fresh_owner(prepared)
    finally:
        broker.close()
