"""Provider-independent conversation truth for JARVIS."""

from __future__ import annotations

import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum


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


# A provider continuation normally follows its dispatched tool results within
# seconds. An outstanding continuation, or an unresolved ambiguity, expires this
# long after dispatch so one the provider never sends cannot deny authority
# indefinitely. Results wait to be dispatched while other speech plays out; that
# wait is bounded separately.
RESPONSE_CONTINUATION_TTL_SECONDS = 15.0
RESPONSE_CONTINUATION_DISPATCH_LIMIT_SECONDS = 120.0


@dataclass(slots=True)
class _PendingContinuation:
    origin: ResponseRequest | None
    registered_at: float
    expires_at: float | None = None

    def expired(self, now: float) -> bool:
        if self.expires_at is None:
            return (
                now >= self.registered_at + RESPONSE_CONTINUATION_DISPATCH_LIMIT_SECONDS
            )
        return now >= self.expires_at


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
        self._user_utterance_generation = 0
        self._response_requests: dict[str, ResponseRequest] = {}
        self._response_requests_enabled = True
        self._continuations: deque[_PendingContinuation] = deque()
        self._ambiguous_generations = 0
        self._ambiguous_until = 0.0
        self._replied_epoch = 0
        self._clock: Callable[[], float] = time.monotonic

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
    def user_utterance_generation(self) -> int:
        """Newest canonical accepted USER-turn generation."""

        return self._user_utterance_generation

    def bind_response_request(
        self, speech_id: str, *, provider_initiated: bool = False
    ) -> None:
        """Bind once, before dispatch; never infer identity in a tool handler.

        A provider-initiated generation that follows dispatched tool results is
        that response chain's continuation: it inherits the originating request
        (stale if newer activity exists), never the latest activity. When the
        continuation cannot be told apart from a reply to newer, still
        unanswered activity, both candidates are bound without authority.
        """
        if (
            self._status is not ConversationStatus.ACTIVE
            or not self._response_requests_enabled
            or not speech_id
            or speech_id in self._response_requests
        ):
            return
        if provider_initiated:
            request = self._bind_provider_generation(speech_id)
            if request is not None:
                self._store_response_request(request)
                return
        request = self._latest_request(speech_id)
        if request is None:
            return
        self._replied_epoch = self._user_activity_epoch
        self._store_response_request(request)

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

    def _bind_provider_generation(self, speech_id: str) -> ResponseRequest | None:
        now = self._clock()
        self._continuations = deque(
            pending for pending in self._continuations if not pending.expired(now)
        )
        if self._ambiguous_generations and now >= self._ambiguous_until:
            self._ambiguous_generations = 0
        epoch = self._user_activity_epoch
        if self._continuations:
            pending = self._continuations.popleft()
            origin = pending.origin
            newer_unanswered = self._replied_epoch < epoch and (
                origin is None or epoch > origin.activity_epoch
            )
            if newer_unanswered:
                # Either this generation or the next one is the continuation;
                # the other answers the newer activity. Order is not observable.
                self._ambiguous_generations = 1
                self._ambiguous_until = now + RESPONSE_CONTINUATION_TTL_SECONDS
                return self._ambiguous_request(speech_id)
            if origin is None or origin.ambiguous:
                return self._ambiguous_request(speech_id)
            return ResponseRequest(
                speech_id,
                origin.activity_epoch,
                origin.baseline_generation,
                origin.accepted_generation,
                parent_speech_id=origin.speech_id,
            )
        if self._ambiguous_generations:
            self._ambiguous_generations -= 1
            # The pair is resolved: one of the two answered the newer activity.
            self._replied_epoch = epoch
            return self._ambiguous_request(speech_id)
        return None

    def _store_response_request(self, request: ResponseRequest) -> None:
        self._response_requests[request.speech_id] = request
        if len(self._response_requests) > 256:
            self._response_requests.pop(next(iter(self._response_requests)))

    def note_tool_results(
        self, origin_speech_ids: tuple[str | None, ...]
    ) -> Callable[[], None]:
        """Record tool results whose provider continuation will follow.

        ``origin_speech_ids`` names the response that issued each call (None
        when the call cannot be mapped). Mixed or unmapped origins make the
        continuation ambiguous. Call the returned function once the results
        have been dispatched to the provider; the expiry bound starts then.
        """
        if (
            self._status is not ConversationStatus.ACTIVE
            or not self._response_requests_enabled
            or not origin_speech_ids
        ):
            return lambda: None
        origins = {
            self._response_requests.get(speech_id) if speech_id else None
            for speech_id in origin_speech_ids
        }
        pending = _PendingContinuation(
            origin=next(iter(origins)) if len(origins) == 1 else None,
            registered_at=self._clock(),
        )
        self._continuations.append(pending)
        while len(self._continuations) > 16:
            self._continuations.popleft()

        def dispatched() -> None:
            if pending.expires_at is None:
                pending.expires_at = self._clock() + RESPONSE_CONTINUATION_TTL_SECONDS

        return dispatched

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
        self._response_requests.clear()
        self._continuations.clear()
        self._ambiguous_generations = 0
        if suspend:
            self._response_requests_enabled = False

    def begin_user_activity(self) -> int:
        """Advance local user activity without creating canonical conversation truth."""

        if self._status is not ConversationStatus.ACTIVE:
            raise RuntimeError(
                f"cannot begin user activity in a {self._status.value} conversation"
            )
        self._user_activity_epoch += 1
        return self._user_activity_epoch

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
