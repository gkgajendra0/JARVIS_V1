"""Lab-only response policy; trusted lifecycle input, not a memory writer."""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class TurnBinding:
    runtime_id: str
    session_id: str
    turn_id: str
    source_digest: str
    revision: int


@dataclass(frozen=True)
class QuestionView:
    question_id: str
    session_id: str
    origin_turn_id: str
    kind: str
    subject: str
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class LifecycleSnapshot:
    binding: TurnBinding
    # These are runtime-owned outputs, NOT fields produced by the model.
    answerable_ids: tuple[str, ...] = ()
    offered_ids: tuple[str, ...] = ()
    questions: tuple[QuestionView, ...] = ()


@dataclass(frozen=True)
class Assessment:
    # The caller associates its request binding with a semantic proposal.
    binding: TurnBinding
    intent: str
    question_id: str | None = None


@dataclass(frozen=True)
class ResponsePlan:
    binding: TurnBinding
    action: str
    question: QuestionView | None = None


def snapshot_from_board(binding, source, board, *, offered=()):
    """Adapt the newer board's admission receipts, without taking new notes.

    Source and offered notes must come from the existing runtime, not a model.
    The older R4 source lacks clarification_ids and cannot establish eligibility.
    The caller owns permission checks, dispatch-once state and revision updates.
    """
    if (
        source.runtime_id != binding.runtime_id
        or source.session_id != binding.session_id
        or source.turn_id != binding.turn_id
        or source.digest != binding.source_digest
        or not hasattr(source, "clarification_ids")
    ):
        raise ValueError("Missing current canonical clarification snapshot")
    window = {turn.turn_id for turn in source.turns}
    questions = []
    for note in board.pending(binding.session_id):
        if (
            note.turn_id in window
            and note.session_id == binding.session_id
            and board.by_id(binding.session_id, note.question_id) is note
            and note.kind == "confirm_alternatives"
            and len(note.details) == 1
            and len(note.choices) == 1
            and note.choices[0][0] == note.details[0]
        ):
            questions.append(
                QuestionView(
                    note.question_id,
                    note.session_id,
                    note.turn_id,
                    note.kind,
                    note.subject,
                    tuple(note.choices[0][1]),
                )
            )
    offered_ids = tuple(
        note.question_id
        for note in offered
        if note.session_id == binding.session_id
        and note.turn_id == binding.turn_id
        and board.by_id(binding.session_id, note.question_id) is note
    )
    return LifecycleSnapshot(
        binding, tuple(source.clarification_ids), offered_ids, tuple(questions)
    )


def snapshot_for_turn(binding, source, board, conversation, owner, *, offered=()):
    """Pre-reply adapter for a canonical, current owner turn in the lab.

    Never grants eligibility beyond admission receipts. A superseding owner
    turn, raw speech activity, closed session or intervening assistant response
    invalidates this pre-reply snapshot. Authority is still checked elsewhere.
    """
    turns = conversation.turns
    if (
        conversation.status.value != "active"
        or conversation.session_id != binding.session_id
        or not turns
        or turns[-1] is not owner
        or owner.role.value != "user"
        or owner.turn_id != binding.turn_id
        or not source.turns
        or source.turns[-1] is not owner
        or (owner.user_activity_epoch or 0) != conversation.user_activity_epoch
    ):
        raise ValueError("Owner turn no longer current")
    snapshot = snapshot_from_board(binding, source, board, offered=offered)
    # A previously delivered question cannot authorize a bare confirmation
    # after another owner turn has already intervened.
    if (
        len(turns) < 2
        or turns[-2].role.value != "assistant"
        or turns[-2].interrupted
    ):
        return replace(snapshot, answerable_ids=())
    return snapshot


def _valid_options(note: QuestionView) -> bool:
    return (
        0 < len(note.subject.strip()) <= 240
        and 2 <= len(note.options) <= 4
        and all(0 < len(option.strip()) <= 120 for option in note.options)
        and len({option.strip().casefold() for option in note.options})
        == len(note.options)
    )


def plan_response(
    snapshot: LifecycleSnapshot,
    proposal: Assessment,
    *,
    current: TurnBinding,
) -> ResponsePlan:
    """Constrain a semantic proposal using the current lifecycle snapshot.

    This function neither interprets user wording nor grants write/release
    authority. The caller must obtain canonical question identities, eligibility
    and offered-once state from the existing board and revalidate at delivery.
    """
    if snapshot.binding != current or proposal.binding != current:
        return ResponsePlan(current, "blocked")
    intent = proposal.intent
    if intent == "unresolved_reference":
        return ResponsePlan(current, "clarify")
    if intent in {"explicit_choice", "explicit_request", "ordinary"}:
        if proposal.question_id is not None:
            return ResponsePlan(current, "blocked")
        return ResponsePlan(current, "delegate")
    if intent not in {
        "confirm_alternatives",
        "dismiss_alternatives",
        "fresh_alternatives",
    }:
        return ResponsePlan(current, "blocked")

    fresh = intent == "fresh_alternatives"
    ids = snapshot.offered_ids if fresh else snapshot.answerable_ids
    # Do not let a model pick among ambiguous active question identities.
    if len(ids) != 1 or ids[0] != proposal.question_id:
        return ResponsePlan(current, "clarify")
    matches = [note for note in snapshot.questions if note.question_id == ids[0]]
    if len(matches) != 1:
        return ResponsePlan(current, "clarify")
    note = matches[0]
    if (
        note.session_id != current.session_id
        or (note.origin_turn_id == current.turn_id) != fresh
        or (fresh and note.question_id in snapshot.answerable_ids)
        or note.kind != "confirm_alternatives"
        or not _valid_options(note)
    ):
        return ResponsePlan(current, "clarify")
    action = {
        "confirm_alternatives": "acknowledge_undecided",
        "dismiss_alternatives": "acknowledge_dismissal",
        "fresh_alternatives": "ask_once",
    }[intent]
    return ResponsePlan(current, action, note)


def render_english(plan: ResponsePlan, *, current: TurnBinding) -> str | None:
    """Deterministic English lab output only; NOT a production voice renderer."""
    if plan.binding != current:
        return None
    if plan.action == "clarify":
        return "Which options or topic are you referring to?"
    if plan.action in {"blocked", "delegate"}:
        return None
    note = plan.question
    if note is None or not _valid_options(note):
        raise ValueError("Missing bound alternatives")
    options = ", ".join(note.options[:-1]) + " and " + note.options[-1]
    if plan.action == "acknowledge_undecided":
        return f"Understood. You're still deciding between {options}."
    if plan.action == "acknowledge_dismissal":
        return "Understood. You do not have a preference between those options."
    if plan.action == "ask_once":
        return f"For {note.subject}, are you still deciding between {options}?"
    raise ValueError("Unknown response action")
