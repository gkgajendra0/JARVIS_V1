"""Provider-independent conversation truth for JARVIS."""

from __future__ import annotations

import itertools
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum

LOGGER = logging.getLogger(__name__)


def _new_id() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ConversationRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"


class ConversationStatus(str, Enum):
    CREATED = "created"
    ACTIVE = "active"
    CLOSED = "closed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    role: ConversationRole
    text: str
    interrupted: bool = False
    turn_id: str = field(default_factory=_new_id)
    accepted_at: datetime = field(default_factory=_utc_now)
    external_item_id: str | None = None
    user_utterance_generation: int | None = None
    user_activity_epoch: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.role, ConversationRole):
            raise TypeError("role must be a ConversationRole")
        if not isinstance(self.text, str):
            raise TypeError("conversation text must be a string")
        text = self.text.strip()
        if not text:
            raise ValueError("conversation text must not be empty")
        if self.interrupted and self.role is not ConversationRole.ASSISTANT:
            raise ValueError("only assistant turns can be interrupted")
        if not isinstance(self.turn_id, str) or not self.turn_id.strip():
            raise ValueError("turn_id must not be empty")
        if not isinstance(self.accepted_at, datetime):
            raise TypeError("accepted_at must be a datetime")
        if self.accepted_at.tzinfo is None or self.accepted_at.utcoffset() is None:
            raise ValueError("accepted_at must be timezone-aware")
        external_item_id = self.external_item_id
        if external_item_id is not None:
            if not isinstance(external_item_id, str):
                raise TypeError("external_item_id must be a string when provided")
            external_item_id = external_item_id.strip()
            if not external_item_id:
                raise ValueError("external_item_id must not be empty when provided")
        generation = self.user_utterance_generation
        if generation is not None:
            if isinstance(generation, bool) or not isinstance(generation, int):
                raise TypeError("user_utterance_generation must be an integer")
            if generation <= 0:
                raise ValueError("user_utterance_generation must be positive")
            if self.role is not ConversationRole.USER:
                raise ValueError(
                    "user_utterance_generation is only valid for USER turns"
                )
        activity_epoch = self.user_activity_epoch
        if activity_epoch is not None:
            if isinstance(activity_epoch, bool) or not isinstance(activity_epoch, int):
                raise TypeError("user_activity_epoch must be an integer")
            if activity_epoch <= 0:
                raise ValueError("user_activity_epoch must be positive")
            if self.role is not ConversationRole.USER:
                raise ValueError("user_activity_epoch is only valid for USER turns")
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "turn_id", self.turn_id.strip())
        object.__setattr__(self, "accepted_at", self.accepted_at.astimezone(UTC))
        object.__setattr__(self, "external_item_id", external_item_id)


@dataclass(frozen=True, slots=True)
class ResponseRequest:
    """Request identity captured when a local response handle is created."""

    speech_id: str
    activity_epoch: int
    baseline_generation: int
    accepted_generation: int | None
    # The response whose tool results this provider continuation answers. A
    # continuation inherits that response's request, never the latest activity.
    parent_speech_id: str | None = None
    # Identity could not be established (unmapped tool chain, or a generation
    # that is indistinguishable from a reply to newer activity). Never current.
    ambiguous: bool = False


# Gemini exposes no identifier tying an automatic tool continuation, or the
# generation an explicit generate_reply receives, to its cause. Authority is
# therefore never inferred from continuation order, count or elapsed time: a
# generation may act only when every outstanding cause belongs to the current
# request. A cause whose request became stale cannot be retired by observation,
# so it marks the conversation contested until a provider-session boundary
# (transport replacement, standby, or a new wake's conversation).
MAX_OUTSTANDING_CAUSES = 32


@dataclass(slots=True)
class _OutstandingCause:
    """Something that may make the provider generate a response later."""

    origin: ResponseRequest | None
    kind: str  # "tool_results" | "explicit_reply"
    # Called when the origin becomes stale. Returns True only when the provider
    # is guaranteed never to generate for this cause (e.g. results not yet sent
    # and sendable SILENT).
    silence: Callable[[], bool] | None = None


class ConversationSession:
    """Own accepted turns and the product-level conversation lifecycle."""

    def __init__(self, *, session_id: str | None = None) -> None:
        if session_id is not None and not isinstance(session_id, str):
            raise TypeError("session_id must be a string when provided")
        resolved_session_id = _new_id() if session_id is None else session_id.strip()
        if not resolved_session_id:
            raise ValueError("session_id must not be empty")
        self._session_id = resolved_session_id
        self._status = ConversationStatus.CREATED
        self._turns: list[ConversationTurn] = []
        self._user_activity_epoch = 0
        # Local VAD: whether the owner is speaking now, and when speech last ended
        # (monotonic). Diagnostic admission state only; never conversation truth.
        self._user_speaking = False
        self._user_activity_ended_at: float | None = None
        self._user_utterance_generation = 0
        self._response_requests: dict[str, ResponseRequest] = {}
        self._response_requests_enabled = True
        self._causes: dict[int, _OutstandingCause] = {}
        self._cause_ids = itertools.count(1)
        self._contested_reason: str | None = None

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def status(self) -> ConversationStatus:
        return self._status

    @property
    def turns(self) -> tuple[ConversationTurn, ...]:
        return tuple(self._turns)

    @property
    def user_activity_epoch(self) -> int:
        """Newest local speech-activity epoch, whether real speech or false VAD."""

        return self._user_activity_epoch

    @property
    def user_speaking(self) -> bool:
        """Local VAD reports the owner speaking right now."""

        return self._user_speaking

    @property
    def user_activity_ended_at(self) -> float | None:
        """Monotonic time local VAD last reported the end of owner speech."""

        return self._user_activity_ended_at

    @property
    def user_utterance_generation(self) -> int:
        """Newest canonical accepted USER-turn generation."""

        return self._user_utterance_generation

    @property
    def contested(self) -> bool:
        """True when a pending provider response may belong to a stale request.

        While contested, no response handle acquires tool authority; the state
        ends only at a provider-session boundary. It never ends by time.
        """
        return self._contested_reason is not None

    @property
    def contested_reason(self) -> str | None:
        return self._contested_reason

    def _contest(self, reason: str) -> None:
        if self._contested_reason is None:
            self._contested_reason = reason
            LOGGER.warning(
                "Response ownership contested; governed tool authority paused "
                "until a provider-session boundary | reason=%s",
                reason,
            )

    def _cause_current(self, cause: _OutstandingCause) -> bool:
        origin = cause.origin
        return (
            origin is not None
            and not origin.ambiguous
            and origin.activity_epoch == self._user_activity_epoch
        )

    def _add_cause(self, cause: _OutstandingCause) -> int:
        cause_id = next(self._cause_ids)
        self._causes[cause_id] = cause
        if len(self._causes) > MAX_OUTSTANDING_CAUSES:
            # Eviction must never make a pending response look unowned.
            self._causes.pop(next(iter(self._causes)))
            self._contest("outstanding_cause_registry_overflow")
        return cause_id

    def retire_cause(self, cause_id: int) -> None:
        """An explicit reply received its generation (bookkeeping only).

        If a provider-initiated response already retired that cause in its
        place, retire another instead: while uncontested every cause belongs
        to the current request, so only the count matters.
        """
        if self._causes.pop(cause_id, None) is None and self._causes:
            self._causes.pop(next(iter(self._causes)))

    def bind_response_request(
        self,
        speech_id: str,
        *,
        provider_initiated: bool = False,
        explicit_reply: bool = False,
    ) -> int | None:
        """Bind once, before dispatch; never infer identity in a tool handler.

        Every outstanding cause (tool results awaiting a provider continuation,
        explicit replies awaiting their generation) belongs to some request.
        A new response handle may be produced by any of them, or by the
        latest user activity, so it receives authority only when all of them
        belong to the current request; otherwise it is bound without authority.

        ``explicit_reply`` marks a Jarvis-requested ``generate_reply``: the
        provider may give it any pending generation and send its own later, so
        when it receives authority it is registered as an outstanding cause and
        its id returned; the caller retires it once the reply has demonstrably
        received its generation. Plain bindings register nothing.
        """
        if (
            self._status is not ConversationStatus.ACTIVE
            or not self._response_requests_enabled
            or not speech_id
            or speech_id in self._response_requests
        ):
            return None
        if self.contested:
            self._store_response_request(self._ambiguous_request(speech_id))
            return None
        request = self._latest_request(speech_id)
        if request is None:
            return None
        if provider_initiated and self._causes:
            # Every outstanding cause is the current request's (otherwise the
            # conversation would be contested), so whichever one this is, it
            # acts for the current request. Retire one: counting can only err
            # within the same request, never across requests.
            cause_id = next(iter(self._causes))
            cause = self._causes.pop(cause_id)
            if not self._causes and cause.origin is not None:
                request = replace(request, parent_speech_id=cause.origin.speech_id)
        self._store_response_request(request)
        if not explicit_reply:
            return None
        return self._add_cause(_OutstandingCause(origin=request, kind="explicit_reply"))

    def bind_system_reply(self, speech_id: str) -> None:
        """A Jarvis-initiated system utterance (wake acknowledgement, proactive
        prompt): never tool authority and never an outstanding cause.

        It carries no USER request, so there is no stale intent it could act
        on; recording it as an explicit reply made owner speech arriving before
        its audio contest the whole conversation (15 Dec physical run: the
        owner's command was then silently discarded). Its own handle is bound
        without authority. If the provider later delivers that generation as a
        provider-initiated response, it is bound like any other response: to
        the current request only (fail-closed rules unchanged).
        """
        if (
            self._status is not ConversationStatus.ACTIVE
            or not self._response_requests_enabled
            or not speech_id
            or speech_id in self._response_requests
        ):
            return
        self._store_response_request(self._ambiguous_request(speech_id))

    def _latest_request(self, speech_id: str) -> ResponseRequest | None:
        latest = next(
            (
                turn
                for turn in reversed(self._turns)
                if turn.role is ConversationRole.USER
            ),
            None,
        )
        accepted = (
            latest.user_utterance_generation
            if latest is not None
            and (latest.user_activity_epoch or 0) == self._user_activity_epoch
            else None
        )
        if accepted is None and self._user_activity_epoch == 0:
            return None
        return ResponseRequest(
            speech_id,
            self._user_activity_epoch,
            self._user_utterance_generation,
            accepted,
        )

    def _ambiguous_request(self, speech_id: str) -> ResponseRequest:
        return ResponseRequest(
            speech_id,
            self._user_activity_epoch,
            self._user_utterance_generation,
            None,
            ambiguous=True,
        )

    def _store_response_request(self, request: ResponseRequest) -> None:
        self._response_requests[request.speech_id] = request
        if len(self._response_requests) > 256:
            self._response_requests.pop(next(iter(self._response_requests)))

    def note_tool_results(
        self,
        origin_speech_ids: tuple[str | None, ...],
        *,
        silence: Callable[[], bool] | None = None,
    ) -> int | None:
        """Register tool results whose provider continuation may follow.

        ``origin_speech_ids`` names the response that issued each call (None
        when unmapped). Results of a stale, unknown or mixed origin are
        silenced at once when ``silence`` guarantees the provider will not
        respond; otherwise they keep the conversation contested. Results of the
        current request stay outstanding; if the user speaks before they are
        sent, ``silence`` is tried again then.
        """
        if (
            self._status is not ConversationStatus.ACTIVE
            or not self._response_requests_enabled
            or not origin_speech_ids
        ):
            return None
        origins = {
            self._response_requests.get(speech_id) if speech_id else None
            for speech_id in origin_speech_ids
        }
        cause = _OutstandingCause(
            origin=next(iter(origins)) if len(origins) == 1 else None,
            kind="tool_results",
            silence=silence,
        )
        if not self._cause_current(cause):
            if self._try_silence(cause):
                return None
            self._contest("stale_tool_results_will_be_answered")
            return None
        return self._add_cause(cause)

    @staticmethod
    def _try_silence(cause: _OutstandingCause) -> bool:
        if cause.silence is None:
            return False
        try:
            return cause.silence() is True
        except Exception:
            LOGGER.exception("Could not silence stale tool results")
            return False

    def _outdate_causes(self) -> None:
        for cause_id, cause in tuple(self._causes.items()):
            if self._cause_current(cause):
                continue
            if self._try_silence(cause):
                self._causes.pop(cause_id, None)
                continue
            self._contest(f"stale_{cause.kind}_outstanding")

    def response_request(self, speech_id: str) -> ResponseRequest | None:
        return self._response_requests.get(speech_id)

    def response_request_current(self, request: ResponseRequest) -> bool:
        if (
            request.ambiguous
            or self._status is not ConversationStatus.ACTIVE
            or not self._response_requests_enabled
            or self._response_requests.get(request.speech_id) is not request
            or self._user_activity_epoch != request.activity_epoch
        ):
            return False
        if request.accepted_generation is not None:
            return self._user_utterance_generation == request.accepted_generation
        # A response that precedes transcription may admit only the first
        # canonical utterance of that exact activity, never a second transcript.
        return self._user_utterance_generation in {
            request.baseline_generation,
            request.baseline_generation + 1,
        }

    def invalidate_response_requests(self, *, suspend: bool = False) -> None:
        """Provider-session boundary: nothing the old session owed can arrive."""
        self._response_requests.clear()
        self._causes.clear()
        self._contested_reason = None
        if suspend:
            self._response_requests_enabled = False

    def begin_user_activity(self) -> int:
        """Advance local user activity without creating canonical conversation truth."""

        if self._status is not ConversationStatus.ACTIVE:
            raise RuntimeError(
                f"cannot begin user activity in a {self._status.value} conversation"
            )
        self._user_activity_epoch += 1
        self._user_speaking = True
        self._outdate_causes()
        return self._user_activity_epoch

    def end_user_activity(self) -> None:
        """Local VAD reported the end of the current owner speech."""

        if self._user_speaking:
            self._user_speaking = False
            self._user_activity_ended_at = time.monotonic()

    def begin_user_utterance(self) -> int:
        """Compatibility alias for activity-only speech start tracking."""

        return self.begin_user_activity()

    def discard_untranscribed_user_utterance(self) -> int | None:
        """Compatibility no-op: raw activity never creates canonical generations."""

        if self._status is not ConversationStatus.ACTIVE:
            raise RuntimeError(
                "cannot discard a user utterance in a "
                f"{self._status.value} conversation"
            )
        return None

    def start(self) -> None:
        if self._status is not ConversationStatus.CREATED:
            raise RuntimeError(f"cannot start a {self._status.value} conversation")
        self._status = ConversationStatus.ACTIVE

    def accept_turn(
        self,
        role: ConversationRole,
        text: str,
        *,
        interrupted: bool = False,
        external_item_id: str | None = None,
    ) -> ConversationTurn:
        if self._status is not ConversationStatus.ACTIVE:
            raise RuntimeError(
                f"cannot add a turn to a {self._status.value} conversation"
            )
        generation: int | None = None
        activity_epoch: int | None = None
        if role is ConversationRole.USER:
            self._user_utterance_generation += 1
            generation = self._user_utterance_generation
            activity_epoch = self._user_activity_epoch or None
        turn = ConversationTurn(
            role=role,
            text=text,
            interrupted=interrupted,
            external_item_id=external_item_id,
            user_utterance_generation=generation,
            user_activity_epoch=activity_epoch,
        )
        self._turns.append(turn)
        return turn

    def close(self) -> None:
        if self._status is ConversationStatus.ACTIVE:
            self._status = ConversationStatus.CLOSED
        elif self._status not in {ConversationStatus.CLOSED, ConversationStatus.FAILED}:
            raise RuntimeError(f"cannot close a {self._status.value} conversation")

    def fail(self) -> None:
        if self._status in {ConversationStatus.CREATED, ConversationStatus.ACTIVE}:
            self._status = ConversationStatus.FAILED
