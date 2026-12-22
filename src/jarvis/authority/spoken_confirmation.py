"""Hands-free owner verification: the unlocked Windows session plus a spoken yes.

The owner chose (19 Dec 2026) to run JARVIS without Windows Hello so that
nothing requires walking to the PC. With ``JARVIS_OWNER_VERIFICATION=spoken``:

* everyday direct-USER actions (reads, reversible local changes, and the risk
  band Hello used to unlock once per session) are trusted while the owner's
  Windows session is active and unlocked, which the Authority bridge checks on
  every action;
* an action that needs fresh owner consent (consequential steps such as save,
  send, delete, Enter, and anything CRITICAL) is refused once with
  ``spoken_confirmation_required``. JARVIS asks the owner aloud; a later USER
  utterance that is a plain yes approves exactly that pending request (same
  session, capability, operation, target and parameters) for one use within
  ``CONFIRM_WINDOW_SECONDS``. A changed request, a no, silence or a timeout
  approves nothing.

Windows Hello remains the default (``JARVIS_OWNER_VERIFICATION`` unset), and
for setup flows that construct their own verifier (enrollment, promotion).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass

from .proposal import ActionProposal
from .verifier import StrongVerificationResult, StrongVerificationStatus

OWNER_VERIFICATION_ENV = "JARVIS_OWNER_VERIFICATION"
CONFIRMATION_REQUIRED = "spoken_confirmation_required"
CONFIRM_WINDOW_SECONDS = 60.0


# "session": no Windows Hello at all in daily use (owner decision 22 Dec 2026).
# Spoken-mode trust plus: fresh owner consent is the active, unlocked Windows
# session itself (SessionOwnerVerifier), except consequential Hands steps,
# which still take a spoken yes.
SESSION_MODE = "session"


def owner_verification_mode() -> str:
    """The persisted machine setting (machine.json) first, then the
    environment, like every other JARVIS setting; anything else is Hello."""
    from jarvis.machine_config import configured_text, load_machine_settings

    try:
        machine = load_machine_settings()
    except (OSError, RuntimeError, TypeError, ValueError):
        machine = {}
    mode = (configured_text(OWNER_VERIFICATION_ENV, machine, "") or "").strip().lower()
    return mode if mode in {"spoken", SESSION_MODE} else "hello"


def spoken_owner_verification() -> bool:
    """True in both Hello-free modes: the unlocked session stands in for Hello's
    once-per-session trust."""
    return owner_verification_mode() in {"spoken", SESSION_MODE}


def request_key(proposal: ActionProposal) -> str:
    material = json.dumps(
        [
            proposal.session_id,
            proposal.capability,
            proposal.operation,
            proposal.target_json,
            proposal.parameters_json,
        ],
        ensure_ascii=False,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class _Pending:
    key: str
    summary: str
    at: float
    approved: bool = False
    verification_id: str = ""


class SpokenConfirmationBroker:
    """One pending consequential request per session, approved by voice."""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}

    def _fresh(self, session_id: str) -> _Pending | None:
        item = self._pending.get(session_id)
        if item is None:
            return None
        if self._clock() - item.at > CONFIRM_WINDOW_SECONDS:
            self._pending.pop(session_id, None)
            return None
        return item

    def note_required(self, session_id: str, key: str, summary: str) -> None:
        with self._lock:
            self._pending[session_id] = _Pending(key, summary[:300], self._clock())

    def pending_summary(self, session_id: str) -> str | None:
        with self._lock:
            item = self._fresh(session_id)
            return None if item is None or item.approved else item.summary

    def approve_pending(self, session_id: str) -> bool:
        """The owner said yes: approve the request they were asked about."""

        with self._lock:
            item = self._fresh(session_id)
            if item is None or item.approved:
                return False
            item.approved = True
            item.verification_id = str(uuid.uuid4())
            item.at = self._clock()
            return True

    def consume(self, session_id: str, key: str) -> str | None:
        with self._lock:
            item = self._fresh(session_id)
            if item is None or not item.approved or item.key != key:
                return None
            self._pending.pop(session_id, None)
            return item.verification_id

    def clear(self, session_id: str) -> None:
        with self._lock:
            self._pending.pop(session_id, None)


BROKER = SpokenConfirmationBroker()


class SpokenConfirmationVerifier:
    """StrongVerifier backed by the owner's spoken yes for the exact request."""

    verifier_id = "spoken-owner-confirmation-v1"

    def __init__(self, broker: SpokenConfirmationBroker | None = None) -> None:
        self._broker = broker or BROKER

    def verify(
        self, *, proposal: ActionProposal, session_id: str
    ) -> StrongVerificationResult:
        def result(status, reason="", verification_id=None):
            return StrongVerificationResult(
                status=status,
                verifier_id=self.verifier_id,
                verification_id=verification_id,
                proposal_fingerprint=proposal.fingerprint,
                session_id=session_id,
                reason_codes=(reason,) if reason else (),
            )

        if proposal.session_id != session_id:
            return result(StrongVerificationStatus.ERROR, "session_mismatch")
        if not proposal.has_valid_fingerprint():
            return result(StrongVerificationStatus.ERROR, "proposal_integrity_invalid")
        key = request_key(proposal)
        verification_id = self._broker.consume(session_id, key)
        if verification_id:
            return result(
                StrongVerificationStatus.VERIFIED, verification_id=verification_id
            )
        self._broker.note_required(session_id, key, proposal.material_summary)
        return result(StrongVerificationStatus.CANCELED, CONFIRMATION_REQUIRED)


# A spoken yes must be a short, unambiguous assent. Anything longer, negated or
# mixed is not consent; the owner is simply asked again. Hindi words may arrive
# romanised or in Devanagari, depending on the transcript.
_AFFIRM_CORE = {
    "yes",
    "yeah",
    "yep",
    "yup",
    "sure",
    "ok",
    "okay",
    "confirm",
    "confirmed",
    "proceed",
    "haan",
    "han",
    "ha",
    "haa",
    "haanji",
    "ji",
    "bilkul",
    "absolutely",
    "go",
    "do",
    "kar",
    "karo",
    "kardo",
    "send",
    "save",
    "delete",
    "bhej",
    "bhejo",
    "bhejdo",
    "हाँ",
    "हां",
    "हा",
    "जी",
    "बिल्कुल",
    "ओके",
    "यस",
    "करो",
    "कर",
    "भेज",
    "भेजो",
    "भेजदो",
    "भेजिए",
    "सेंड",
    "सेव",
    "डिलीट",
}
_YES = _AFFIRM_CORE | {
    "it",
    "ahead",
    "please",
    "de",
    "jarvis",
    "sir",
    "theek",
    "thik",
    "hai",
    "dijiye",
    "kijiye",
    "इसे",
    "इट",
    "दो",
    "दे",
    "दीजिए",
    "कीजिए",
    "ठीक",
    "है",
    "सर",
    "जार्विस",
    "प्लीज़",
    "प्लीज",
}
_NEGATION = re.compile(
    r"\b(no|nah|nope|not|don'?t|do not|cancel|stop|wait|nahi|nahin|mat|ruko|ruk)\b"
)
_NEGATION_WORDS = {"नहीं", "नही", "मत", "ना", "रुको", "रुक", "कैंसल", "नो"}
_PUNCT = ".,!?;:\"'()[]।॥…-"


def _spoken_words(text: str) -> list[str]:
    words = (t.strip(_PUNCT) for t in str(text or "").casefold().split())
    return [w for w in words if w]


def mentions_negation(text: str) -> bool:
    """Any no / don't / wait / ruko / नहीं, at any length."""

    words = _spoken_words(text)
    return bool(_NEGATION.search(" ".join(words))) or any(
        w in _NEGATION_WORDS for w in words
    )


def is_spoken_no(text: str) -> bool:
    """A short refusal ("no", "mat bhejo", "नहीं")."""

    words = _spoken_words(text)
    if not words or len(words) > 6:
        return False
    return bool(_NEGATION.search(" ".join(words))) or any(
        w in _NEGATION_WORDS for w in words
    )


def is_spoken_yes(text: str) -> bool:
    words = _spoken_words(text)
    if not words or len(words) > 6 or is_spoken_no(text):
        return False
    return all(word in _YES for word in words) and any(
        word in _AFFIRM_CORE for word in words
    )


class SessionOwnerVerifier:
    """StrongVerifier for ``JARVIS_OWNER_VERIFICATION=session``: no prompt.

    The Authority bridge checks that the owner's Windows session is active and
    unlocked before and after every action; that session is the consent. OPA
    policy, permits, audit and the session checks are unchanged. Still not
    granted here:

    * consequential Hands steps (``owner_confirmation`` targets: save, send,
      delete, Enter) and any other CRITICAL action outside the owner's own
      memory: a spoken yes, exactly as in spoken mode;
    * development-only actions (self-modification, policy or audit changes).
    """

    verifier_id = "unlocked-windows-session-v1"

    def __init__(self, spoken: SpokenConfirmationVerifier | None = None) -> None:
        self._spoken = spoken or SpokenConfirmationVerifier()

    def verify(
        self, *, proposal: ActionProposal, session_id: str
    ) -> StrongVerificationResult:
        from .risk import RiskClassifier
        from .types import RiskClass

        def result(status, reason=""):
            return StrongVerificationResult(
                status=status,
                verifier_id=self.verifier_id,
                verification_id=(
                    str(uuid.uuid4())
                    if status is StrongVerificationStatus.VERIFIED
                    else None
                ),
                proposal_fingerprint=proposal.fingerprint,
                session_id=session_id,
                reason_codes=(reason,) if reason else (),
            )

        if proposal.session_id != session_id:
            return result(StrongVerificationStatus.ERROR, "session_mismatch")
        if not proposal.has_valid_fingerprint():
            return result(StrongVerificationStatus.ERROR, "proposal_integrity_invalid")
        risk = RiskClassifier().classify(proposal.attributes).risk_class
        if risk >= RiskClass.RESTRICTED_DEV_ONLY:
            return result(StrongVerificationStatus.FAILED, "development_only")
        try:
            target = json.loads(proposal.target_json)
        except ValueError:
            target = None
        consequential = isinstance(target, dict) and bool(
            target.get("owner_confirmation")
        )
        own_memory = proposal.capability.startswith("memory:")
        if consequential or (risk >= RiskClass.CRITICAL and not own_memory):
            return self._spoken.verify(proposal=proposal, session_id=session_id)
        return result(StrongVerificationStatus.VERIFIED)
