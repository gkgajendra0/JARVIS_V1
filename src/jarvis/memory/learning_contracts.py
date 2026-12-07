"""Bounded proposals and immutable canonical input snapshots; never authority."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pydantic.json_schema import SkipJsonSchema

from jarvis.conversation import (
    ConversationRole,
    ConversationSession,
    ConversationStatus,
    ConversationTurn,
)

Category = Literal[
    "owned_item",
    "food_preference",
    "response_preference",
    "routine",
    "goal",
    "personal_fact",
    "activity",
    "event",
    "plan",
]


@dataclass(frozen=True)
class AcceptedLearningSource:
    runtime_id: str
    session_id: str
    receipt_id: str
    turns: tuple[ConversationTurn, ...]
    created_monotonic: float
    digest: str
    # Runtime-owned question receipt snapshot; never owner evidence or authority.
    clarification_ids: tuple[str, ...] = ()

    @classmethod
    def from_turn(cls, runtime_id, conversation, turn, *, now, current_only=False):
        if (
            not isinstance(conversation, ConversationSession)
            or conversation.status is not ConversationStatus.ACTIVE
            or turn.role is not ConversationRole.USER
            or not any(t is turn for t in conversation.turns)
        ):
            raise ValueError("canonical accepted USER source required")
        users = tuple(t for t in conversation.turns if t.role is ConversationRole.USER)
        if not users or users[-1] is not turn or not runtime_id:
            raise ValueError("latest canonical user source required")
        window = users[-1:] if current_only else users[-4:]
        if sum(len(t.text.encode("utf-8")) for t in window) > 8000:
            raise ValueError("learning source exceeds 8000 bytes")
        encoded = json.dumps([(t.turn_id, t.text) for t in window], ensure_ascii=False)
        return cls(
            runtime_id,
            conversation.session_id,
            str(uuid4()),
            window,
            now,
            hashlib.sha256(encoded.encode()).hexdigest(),
        )

    @property
    def turn_id(self):
        return self.turns[-1].turn_id

    @property
    def text(self):
        return self.turns[-1].text


class EvidenceSpan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    turn_id: str = Field(min_length=1, max_length=128)
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)


ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class SlotValue(BaseModel):
    """One detail of a plan: a decided value, or the alternatives still open.

    Options are alternatives the owner is weighing for this detail only; they
    never say whether the plan itself will happen (``plan_status`` does)."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    value: str | None = Field(default=None, min_length=1, max_length=240)
    options: list[ShortText] = Field(default_factory=list, max_length=4)
    certainty: Literal["confirmed", "tentative", "uncertain"] = "confirmed"


class PlanSlots(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    destination: SlotValue | None = None
    when: SlotValue | None = None
    vehicle: SlotValue | None = None
    stay: SlotValue | None = None
    companions: SlotValue | None = None
    other: SlotValue | None = None


class LearningCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    category: Category
    kind: Literal["vehicle", "device", "other"] = "other"
    intent: Literal["new", "change", "correction", "retraction", "transient", "none"]
    label: str = Field(min_length=1, max_length=240)
    value: str = Field(min_length=1, max_length=1200)
    evidence: list[EvidenceSpan] = Field(min_length=1, max_length=8)
    qualification: Literal["direct", "quoted", "hypothetical", "uncertain"] = "direct"
    importance: Literal["stable", "ongoing", "transient"] = "stable"
    sensitivity: Literal["standard", "private", "local_only", "secret_prohibited"] = (
        "standard"
    )
    state: Literal[
        "owned",
        "not_owned",
        "sold",
        "gave_away",
        "lost",
        "active",
        "completed",
        "planned",
        "cancelled",
    ] = "active"
    certainty: Literal["confirmed", "tentative", "uncertain"] = "confirmed"
    time_expression: str | None = Field(default=None, min_length=1, max_length=240)
    location: str | None = Field(default=None, min_length=1, max_length=240)
    reason: str | None = Field(default=None, min_length=1, max_length=500)
    scalar_facet: (
        Literal["diet_preference", "response_language", "response_style"] | None
    ) = None
    confidence: float = Field(default=0, ge=0, le=1)
    # Personal memory slice 1 (all optional; absent means "not said").
    aliases: list[ShortText] = Field(default_factory=list, max_length=4)
    details: str | None = Field(default=None, min_length=1, max_length=240)
    acquired_expression: str | None = Field(default=None, min_length=1, max_length=240)
    disposed_expression: str | None = Field(default=None, min_length=1, max_length=240)
    plan_status: Literal["considering", "planned", "cancelled", "done"] | None = None
    slots: PlanSlots | None = None
    # Plan details whose alternatives the OWNER confirmed in answer to Jarvis's
    # question (learning_clarification). Set only by the learning runtime from
    # an open question, never by a model: hidden from the provider schema and
    # dropped from every dump. Without it, alternatives are not stored.
    owner_confirmed: SkipJsonSchema[tuple[str, ...]] = Field(default=(), exclude=True)

    @field_validator("owner_confirmed")
    @classmethod
    def _plan_detail_names(cls, names):
        allowed = {"destination", "when", "vehicle", "stay", "companions", "other"}
        if not set(names) <= allowed:
            raise ValueError("owner_confirmed names plan details only")
        return tuple(names)

    @property
    def suppression_key(self):
        return (
            f"owned_item.{self.kind}"
            if self.category == "owned_item"
            else self.category
        )


class QuestionAnswer(BaseModel):
    """How the current turn answers one of Jarvis's open questions (the
    extractor's reading of the owner's words; code decides what it allows)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    question_id: str = Field(min_length=1, max_length=64)
    answer: Literal["confirmed", "chosen", "doesnt_matter"]


class LearningBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    candidates: list[LearningCandidate] = Field(default_factory=list, max_length=8)
    answers: list[QuestionAnswer] = Field(default_factory=list, max_length=8)


class LearningCatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    assertion_id: str
    predicate: str
    category: str
    text: str = Field(max_length=1800)
    value: str = Field(max_length=20000)
    kind: str = "other"


class LearningCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    entries: list[LearningCatalogEntry] = Field(default_factory=list, max_length=96)
    suppression_epochs: dict[str, int] = Field(default_factory=dict)
    # Proposal indices whose identity could not be resolved from a bounded
    # page (PR C). Never sent to the model; each is skipped and recorded.
    page_ambiguous: list[int] = Field(default_factory=list, exclude=True)


class LearningResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    candidate_index: int = Field(ge=0, lt=8, strict=True)
    decision: Literal["match", "new", "uncertain", "duplicate"]
    target_id: str | None = None


class LearningResolutionBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    resolutions: list[LearningResolution] = Field(default_factory=list, max_length=8)


@dataclass(frozen=True)
class LearningEligibility:
    status: str
    reason: str = ""


@dataclass(frozen=True)
class LearningAdmissionResult:
    status: str
    assertion_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class LearningSuppressionSnapshot:
    epochs: dict[str, int]
    suppressed: frozenset[str]
