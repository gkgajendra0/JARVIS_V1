"""Provider-independent conversation truth for JARVIS."""

from __future__ import annotations

import uuid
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
        activity_epoch: int | None = None,
    ) -> ConversationTurn:
        """Accept one turn. A user turn belongs to the latest user activity
        unless ``activity_epoch`` names the earlier activity it transcribes (a
        late provider transcript); it can never name a future one."""
        if self._status is not ConversationStatus.ACTIVE:
            raise RuntimeError(
                f"cannot add a turn to a {self._status.value} conversation"
            )
        generation: int | None = None
        requested = activity_epoch
        activity_epoch = None
        if role is ConversationRole.USER:
            self._user_utterance_generation += 1
            generation = self._user_utterance_generation
            activity_epoch = self._user_activity_epoch or None
            if (
                isinstance(requested, int)
                and not isinstance(requested, bool)
                and activity_epoch is not None
                and 1 <= requested <= activity_epoch
            ):
                activity_epoch = requested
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
