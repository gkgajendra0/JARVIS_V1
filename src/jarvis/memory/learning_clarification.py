"""Open questions from learning: unclear meaning and unconfirmed alternatives.

Learning stores nothing it cannot tell the meaning of, and it does not store
alternatives on the model's reading alone (learning_values.normalized_slots,
LearningPolicy ``meaning_unclear``). This module turns those same structural
conditions into an open question for the conversation:

- ``unclear``: a proposal the extractor marked uncertain (whole fact), an
  unresolved detail, or a lone option (a mention, not a choice);
- ``confirm_alternatives``: a detail proposed as two or more options, including
  a value-less proposal marked uncertain. The question checks the proposed
  meaning; options stay pending until an owner answer is validated and the
  canonical update commits. A conflicting uncertain value stays unclear.

Nothing here interprets wording: the conditions are the proposal's own
structure. Every other skip (duplicates, suppression, unsupported or unsaid
text, ambiguous targets, questions) stays silent.

A question carries the owner's own words, the details already known (never
asked again) and nothing about storage, so the reply has no receipt to claim.
It is asked once and stays open in its conversation until the owner answers
it (the extractor reads the answer; code decides what it allows):

- ``confirmed`` alternatives are stored as an undecided choice;
- ``chosen``: the decided value, said in a statement of the owner's current
  turn, is stored on the same plan (:func:`chosen_values`);
- ``doesnt_matter`` discards the pending detail;
- no answer leaves it unsaved; it ends with the conversation.

An answer never depends on the extractor repeating the plan's name or its
earlier evidence: the question supplies both (:func:`answer_candidate`), and
reconciliation is bound to the question's canonical plan. The extractor's own
version of the same answer is replaced, not stored beside it. An answer that
cannot be checked (not said in the current turn, contradictory, ambiguous
between plans, or whose original words have left the source) stores nothing
and leaves the question open.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from uuid import uuid4

from jarvis.conversation import ConversationRole, ConversationStatus

from .learning_values import SLOT_NAMES, slot_disposition, slot_options

MAX_OPEN = 4
UNCLEAR, ALTERNATIVES = "unclear", "confirm_alternatives"


def _slot_parts(slot):
    return list(slot_options(slot))


def unclear_slot_names(slots) -> tuple[str, ...]:
    """Details the proposal mentions without a meaning learning can store:
    marked uncertain, or a single option with no stated value."""
    if slots is None:
        return ()
    names = []
    for name in SLOT_NAMES:
        slot = getattr(slots, name)
        if slot is None:
            continue
        if slot_disposition(slot) == "unclear":
            names.append(name)
    return tuple(names)


def pending_alternatives(candidate) -> dict[str, tuple[str, ...]]:
    """Plan details proposed as alternatives (two or more options) that the
    owner has not confirmed: they are not stored, only asked about."""
    slots = candidate.slots
    if candidate.category != "plan" or slots is None:
        return {}
    out = {}
    for name in SLOT_NAMES:
        slot = getattr(slots, name)
        if slot is None or name in candidate.owner_confirmed:
            continue
        if slot_disposition(slot) == "pending_alternatives":
            out[name] = slot_options(slot)
    return out


def _known(candidate, skip) -> dict[str, str]:
    known = {}
    slots = candidate.slots
    if slots is not None:
        for name in SLOT_NAMES:
            slot = getattr(slots, name)
            if name not in skip and slot_disposition(slot) == "stated":
                known[name] = slot.value
    return known


@dataclass(frozen=True)
class LearningClarification:
    session_id: str
    turn_id: str
    category: str
    subject: str
    details: tuple[str, ...]
    owner_words: tuple[str, ...]
    known: tuple[tuple[str, str], ...] = field(default=())
    kind: str = UNCLEAR
    choices: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())
    question_id: str = field(default_factory=lambda: uuid4().hex[:12])
    # The proposal the question came from (for a confirmation); never shown.
    candidate: object = field(default=None, compare=False, hash=False, repr=False)
    # A plan's predicate survives changes to its assertion and display name.
    plan_predicate: str | None = field(default=None, repr=False)

    @property
    def identity(self):
        return self.plan_predicate, (
            self.subject.casefold() if self.plan_predicate is None else None
        )

    @property
    def key(self):
        return (
            self.session_id,
            self.category,
            self.identity,
            self.details,
            self.kind,
        )

    def model_view(self) -> dict:
        """What the reply and the extractor see: inert data in the owner's own
        words, no storage status."""
        view = {
            "question_id": self.question_id,
            "question": self.kind,
            "about": self.category,
            "subject": self.subject,
        }
        if self.kind == ALTERNATIVES:
            view["choices"] = {name: list(options) for name, options in self.choices}
        else:
            view["unclear"] = list(self.details) or ["what was meant"]
            view["owner_words"] = list(self.owner_words)
        view["already_known"] = dict(self.known)
        return view


def _subject(candidate):
    return candidate.label or candidate.value or ""


def clarification_for(source, candidate, *, dropped_unclear=False):
    """The ``unclear`` question for one proposal, or None. ``dropped_unclear``:
    the policy dropped the whole proposal as meaning_unclear."""
    subject = _subject(candidate)
    if not subject:
        return None
    if dropped_unclear:
        details, words = (), [candidate.label, candidate.value]
        known = {}
    else:
        details = unclear_slot_names(candidate.slots)
        if not details:
            return None
        words = []
        for name in details:
            slot = getattr(candidate.slots, name)
            words += [slot.value, *_slot_parts(slot)]
        known = _known(candidate, set(details) | set(pending_alternatives(candidate)))
    words = tuple(w for w in dict.fromkeys(words) if w)
    return LearningClarification(
        source.session_id,
        source.turn_id,
        candidate.category,
        subject,
        details,
        words,
        tuple(known.items()),
        # A detail question keeps its proposal: the plan's identity and the
        # owner's original words for a later answer. A whole-fact question
        # has no detail to answer.
        candidate=None if dropped_unclear else candidate,
    )


def alternatives_questions(source, candidate):
    """One independently answerable question per unconfirmed plan detail."""
    pending = pending_alternatives(candidate)
    subject = _subject(candidate)
    if not pending or not subject:
        return []
    skip = set(pending) | set(unclear_slot_names(candidate.slots))
    known = tuple(_known(candidate, skip).items())
    return [
        LearningClarification(
            source.session_id,
            source.turn_id,
            candidate.category,
            subject,
            (detail,),
            options,
            known,
            kind=ALTERNATIVES,
            choices=((detail, options),),
            candidate=candidate,
        )
        for detail, options in pending.items()
    ]


def _statement_sentences(text):
    """Spans of the sentences of ``text`` that are statements, not questions."""
    out, start = [], 0
    for index, char in enumerate(text):
        if char in ".!?\n":
            if char != "?" and text[start:index].strip():
                out.append((start, index + 1))
            start = index + 1
    if text[start:].strip() and not text[start:].rstrip().endswith("?"):
        out.append((start, len(text)))
    return out


def has_statement(text) -> bool:
    """Whether a turn says anything other than questions."""
    return bool(_statement_sentences(text))


def clarification_answer_route(note, answer, current_text):
    """Route a semantic answer proposal without granting it write authority.

    Confirmation can resolve only a specific alternatives question, a
    choice requires a specific detail and later value/evidence validation,
    and an explicit dismissal may close without a write. An affirmative
    answer to an unclear question establishes no value. Keep it open until
    an eligible, committed detail settles it or the owner dismisses it.
    """
    if not has_statement(current_text):
        return "unusable", "question_not_answer"
    if answer == "confirmed" and note.kind == ALTERNATIVES and note.choices:
        return "confirm", None
    if answer == "chosen" and note.details:
        return "choose", None
    if answer == "doesnt_matter":
        return "dismiss", None
    return "unusable", "answer_does_not_resolve_question"


def said_now(text, value):
    """The owner's own spelling of ``value`` in a statement (not a question)
    of the current turn, or None. Case is the only difference allowed."""
    if not value:
        return None
    sentences = _statement_sentences(text)
    folded, wanted = text.lower(), value.lower()
    if len(folded) != len(text):
        folded, wanted = text, value
    at = folded.find(wanted)
    while at >= 0:
        end = at + len(wanted)
        whole = (at == 0 or not text[at - 1].isalnum()) and (
            end == len(text) or not text[end].isalnum()
        )
        if whole and any(s <= at and end <= e for s, e in sentences):
            return text[at:end]
        at = folded.find(wanted, at + 1)
    return None


def _options(note, detail):
    return dict(note.choices).get(detail) or (
        note.owner_words if note.kind == UNCLEAR else ()
    )


def _decided(slot):
    return (
        slot is not None
        and slot.value
        and not _slot_parts(slot)
        and slot.certainty == "confirmed"
    )


def _whole(text, phrase) -> bool:
    """``phrase`` occurs as whole words in ``text`` (case aside)."""
    if not phrase:
        return False
    folded, wanted = text.casefold(), phrase.casefold()
    at = folded.find(wanted)
    while at >= 0:
        end = at + len(wanted)
        if (at == 0 or not folded[at - 1].isalnum()) and (
            end == len(folded) or not folded[end].isalnum()
        ):
            return True
        at = folded.find(wanted, at + 1)
    return False


def _original_words(source, note) -> str:
    """The owner's words the question was asked from (its proposal's cited
    spans still in this source) and its subject."""
    turns = {t.turn_id: t.text for t in source.turns}
    parts = [note.subject]
    for span in getattr(note.candidate, "evidence", ()) or ():
        text = turns.get(span.turn_id)
        if text is not None:
            parts.append(text[span.start : span.end])
    return "\n".join(parts)


def _names_in(text, name) -> bool:
    """``name`` is said, as whole words, in ``text`` (case aside)."""
    return _whole(text, name)


def _plan_words(note) -> set[str]:
    """The words that can name the question's plan: its known destination and
    its name, without the head nouns that only say what kind of plan it is."""
    from .learning_catalog_page import PLAN_HEAD_NOUNS, name_words

    words = name_words(dict(note.known).get("destination"))
    words |= name_words(getattr(note.candidate, "label", None) or note.subject)
    return words - PLAN_HEAD_NOUNS


def _names_the_plan(name, plan) -> bool:
    """The project's naming rule for plans (``_names_entry``): without a
    leading article and head nouns, every remaining word of ``name`` is a word
    of the plan's name ("the Spiti trip" names Spiti; "family trip" does not
    name the office trip)."""
    from .learning_catalog_page import PLAN_HEAD_NOUNS, name_words
    from .learning_reconciliation import _without_article

    wanted = name_words(_without_article(name)) - PLAN_HEAD_NOUNS
    return bool(wanted) and wanted <= plan


def about_the_question(source, candidate, note) -> bool:
    """Whether a proposal can be about this question's plan, judged only by
    the identity it states in the owner's words (its name, value and
    destination), never by its wording:

    - a destination said in the cited words must be the question's plan's
      own (said in the words the question was asked from);
    - a name said in the cited words must name the plan by the project's
      naming rule (``_names_the_plan``: "the Spiti trip" for Spiti, never
      "family trip" for the office trip) or be one of the question's options
      (a detail used as a name, "Jimny");
    - a name not said in the cited words names no plan of its own (a
      paraphrase or reference, D28's "trip to Spiti"): the extractor's reading
      that it answers the question stands.

    A proposal stating another plan in the owner's words ("For Goa ...",
    "Ladakh in May ...", destination Goa) is neither read as this answer nor
    replaced by it, and it is learned on its own."""

    if candidate.category != "plan" or candidate.slots is None:
        return False
    turns = {t.turn_id: t.text for t in source.turns}
    cited = "\n".join(
        turns[s.turn_id][s.start : s.end]
        for s in candidate.evidence
        if s.turn_id in turns
    )
    original = _original_words(source, note)
    destination = candidate.slots.destination
    if (
        destination is not None
        and destination.value
        and _names_in(cited, destination.value)
        and not _names_in(original, destination.value)
    ):
        return False
    names = [n for n in dict.fromkeys((candidate.label, candidate.value)) if n]
    grounded = [n for n in names if _names_in(cited, n)]
    options = {o.casefold() for d in note.details for o in _options(note, d)}
    plan = _plan_words(note)
    return all(n.casefold() in options or _names_the_plan(n, plan) for n in grounded)


def chosen_values(source, notes, candidates):
    """The value the owner chose for each answered question, or why not.

    The extractor reads the meaning (which question, which value: its proposed
    slot for the detail). Code accepts a value only when it can check it: a
    decided value (confirmed, no options) from a proposal that can be about
    that question's plan (:func:`about_the_question`), said in a statement of
    the owner's current turn, and attributable to exactly one question (one of
    that question's own options, or the only question about that detail).
    Several values for one question, or one value claimed by questions on
    different plans, decide nothing.

    Returns ``({question_id: {detail: value}}, [(note, reason)])``.
    """
    text = next((t.text for t in source.turns if t.turn_id == source.turn_id), "")
    asking: dict[str, int] = {}
    for note in notes:
        for detail in note.details:
            asking[detail] = asking.get(detail, 0) + 1
    values, refused = {}, []
    for note in notes:
        if note.plan_predicate is None or note.candidate is None:
            refused.append((note, "unbound_question"))
            continue
        said: dict[str, list[str]] = {}
        for candidate in candidates:
            if not about_the_question(source, candidate, note):
                continue
            for detail in note.details:
                slot = getattr(candidate.slots, detail, None)
                if _decided(slot) and (owner := said_now(text, slot.value)):
                    said.setdefault(detail, []).append(owner)
        chosen, reason = {}, None
        for detail in note.details:
            heard = list(dict.fromkeys(v.casefold() for v in said.get(detail, ())))
            options = {o.casefold() for o in _options(note, detail)}
            among = [v for v in heard if v in options]
            pick = among or (heard if asking[detail] == 1 else [])
            if not pick:
                reason = "choice_not_stated"
                break
            if len(pick) > 1:
                reason = "contradictory_choice"
                break
            chosen[detail] = next(v for v in said[detail] if v.casefold() == pick[0])
        if reason:
            refused.append((note, reason))
        else:
            values[note.question_id] = chosen
    claims: dict[tuple, set] = {}
    for note in notes:
        for detail, value in values.get(note.question_id, {}).items():
            claims.setdefault((detail, value.casefold()), set()).add(
                note.plan_predicate
            )
    for note in notes:
        chosen = values.get(note.question_id)
        if chosen and any(
            len(claims[(d, v.casefold())]) > 1 for d, v in chosen.items()
        ):
            del values[note.question_id]
            refused.append((note, "ambiguous_choice"))
    return values, refused


def answers_the_question(source, candidate, notes, values) -> bool:
    """Whether a proposal is the extractor's own version of these answers: it
    can be about the question's plan and states an answered detail as one of
    that question's options, as its chosen value, or as those options again.
    It is replaced by the answer the question supports, never stored beside
    it."""
    for note in notes:
        if not about_the_question(source, candidate, note):
            continue
        for detail in note.details:
            slot = getattr(candidate.slots, detail, None)
            if slot is None:
                continue
            known = {o.casefold() for o in _options(note, detail)}
            chosen = values.get(note.question_id, {}).get(detail)
            if chosen:
                known.add(chosen.casefold())
            stated = {o.casefold() for o in _slot_parts(slot)}
            if slot.value:
                stated.add(slot.value.casefold())
            if stated & known:
                return True
    return False


def answer_candidate(source, confirmed, chosen):
    """One proposal for the owner's answers to questions on one plan.

    Identity (label, value, kind) and the original evidence come from the
    trusted question: the owner's original words, which must still be in this
    learning source; the current turn is cited in full. Only the answered
    details are proposed: confirmed alternatives stay undecided
    (``owner_confirmed``); a choice is the decided value code checked
    (:func:`chosen_values`). It then passes the ordinary policy, resolution
    and reconciliation bound to the question's plan. ``(None, reason)`` when
    the original words are no longer available or the answer cannot form a
    valid proposal (nothing is stored)."""
    from pydantic import ValidationError

    from .learning_contracts import EvidenceSpan, LearningCandidate

    notes = [*confirmed, *(note for note, _ in chosen)]
    original = notes[0].candidate
    if original is None:
        return None, "unbound_question"
    window = {t.turn_id for t in source.turns}
    spans = []
    for note in notes:
        if note.candidate is None or note.turn_id not in window:
            return None, "original_evidence_expired"
        kept = [s for s in note.candidate.evidence if s.turn_id in window]
        if not kept:
            return None, "original_evidence_expired"
        spans += [s for s in kept if s not in spans]
    latest = next(t for t in source.turns if t.turn_id == source.turn_id)
    if all(s.turn_id != latest.turn_id for s in spans):
        spans.append(
            EvidenceSpan(turn_id=latest.turn_id, start=0, end=len(latest.text))
        )
    slots = {}
    for note in confirmed:
        for name, options in note.choices:
            slots[name] = {
                "value": None,
                "options": list(options),
                "certainty": "tentative",
            }
    for _, values in chosen:
        for name, value in values.items():
            slots[name] = {"value": value, "options": [], "certainty": "confirmed"}
    # Identity only: the question's earlier restated facts (time, place,
    # status, aliases) are not part of the answer and could be stale.
    data = original.model_dump(mode="json", exclude={"evidence", "slots"})
    data.update(
        {
            "time_expression": None,
            "location": None,
            "reason": None,
            "details": None,
            "aliases": [],
            "acquired_expression": None,
            "disposed_expression": None,
            "plan_status": None,
        }
    )
    try:
        candidate = LearningCandidate.model_validate(
            {
                **data,
                "intent": "new",
                "slots": slots,
                "evidence": [s.model_dump() for s in spans],
                "owner_confirmed": tuple(
                    name for note in confirmed for name, _ in note.choices
                ),
            }
        )
    except ValidationError:
        # For example more cited spans than a proposal may carry.
        return None, "answer_not_representable"
    return candidate, None


def stated_details(candidate) -> set[str]:
    """Details this proposal states clearly (a value that is not uncertain)."""
    slots = candidate.slots
    if slots is None:
        return set()
    return {
        name
        for name in SLOT_NAMES
        if slot_disposition(getattr(slots, name)) == "stated"
    }


class ClarificationBoard:
    """Open questions of each conversation. A question is asked once and
    stays open until answered, settled by a later clear statement, or its
    conversation ends; the same question is not raised again while open.
    Bounded; cleared on close or invalidation."""

    def __init__(self, limit: int = MAX_OPEN):
        self._limit = limit
        self._open: dict[tuple, LearningClarification] = {}
        self._asked: set[tuple] = set()
        # Question identity -> canonical assistant turn. Dispatch is not delivery.
        self._delivered: dict[str, str] = {}

    def offer(self, note: LearningClarification) -> bool:
        """Open a question unless this fact and detail already have one."""
        if note.key in self._open or any(
            n.session_id == note.session_id
            and n.category == note.category
            and n.identity == note.identity
            and (set(n.details) & set(note.details) or not (n.details or note.details))
            for n in self._open.values()
        ):
            return False
        self._open[note.key] = note
        while len(self._open) > self._limit:
            self.close(next(iter(self._open.values())))
        return True

    def close(self, note) -> None:
        # A delayed answer/closure for an older identity cannot close a
        # replacement question about the same plan/detail.
        if self._open.get(note.key) is not note:
            return
        self._open.pop(note.key, None)
        self._asked.discard(note.key)
        self._delivered.pop(note.question_id, None)

    def by_id(self, session_id, question_id):
        return next(
            (
                n
                for n in self._open.values()
                if n.session_id == session_id and n.question_id == question_id
            ),
            None,
        )

    def resolve(
        self, session_id, category, subject, details, *, plan_predicate=None
    ) -> list:
        """A later clear statement of these details settles the questions
        about them on the same fact."""
        identity = (
            plan_predicate,
            (subject or "").casefold() if plan_predicate is None else None,
        )
        settled = []
        for note in list(self._open.values()):
            if (
                note.session_id == session_id
                and note.category == category
                and note.identity == identity
                and note.details
                and set(note.details) <= set(details)
            ):
                self.close(note)
                settled.append(note)
        return settled

    def pending(self, session_id, turn_id=None) -> list[LearningClarification]:
        """Open questions of this conversation (optionally of one turn)."""
        return [
            n
            for n in self._open.values()
            if n.session_id == session_id and (turn_id is None or n.turn_id == turn_id)
        ]

    def take(self, session_id, turn_id=None) -> list[LearningClarification]:
        """The questions to ask now; each is asked once and stays open."""
        notes = [
            n for n in self.pending(session_id, turn_id) if n.key not in self._asked
        ]
        self._asked.update(n.key for n in notes)
        return notes

    def record_delivery(self, conversation, notes, assistant_turn) -> tuple[str, ...]:
        """Record an attributed completed, canonical clarification response.

        The transport establishes completion before calling this method.
        Exact option/subject surfaces are conservative attribution anchors,
        not proof of semantic understanding or physical audibility.
        """
        turns = conversation.turns
        if (
            conversation.status is not ConversationStatus.ACTIVE
            or not turns
            or turns[-1] is not assistant_turn
            or assistant_turn.role is not ConversationRole.ASSISTANT
            or assistant_turn.interrupted
        ):
            return ()
        owner = next(
            (t for t in reversed(turns) if t.role is ConversationRole.USER), None
        )
        if (
            owner is None
            or (owner.user_activity_epoch or 0) != conversation.user_activity_epoch
        ):
            return ()
        pending = self.pending(conversation.session_id)
        offered = {
            n.question_id
            for n in notes
            if n.session_id == conversation.session_id
            and n.turn_id == owner.turn_id
            and self.by_id(n.session_id, n.question_id) is n
        }
        delivered = set()
        for segment in assistant_turn.text.split("?")[:-1]:
            question = re.split(r"[.!।\n]+", segment)[-1]
            matches = []
            for note in pending:
                anchors = (
                    tuple(option for _, options in note.choices for option in options)
                    if note.kind == ALTERNATIVES
                    else note.owner_words
                )
                if (
                    anchors
                    and all(_whole(question, word) for word in anchors)
                    or (
                        note.kind == UNCLEAR
                        and _whole(question, note.subject)
                        and any(_whole(question, detail) for detail in note.details)
                    )
                ):
                    matches.append(note)
            if len(matches) > 1:
                matches = [n for n in matches if _whole(question, n.subject)]
            if len(matches) == 1 and matches[0].question_id in offered:
                delivered.add(matches[0].question_id)
        for question_id in delivered:
            self._delivered[question_id] = assistant_turn.turn_id
        return tuple(sorted(delivered))

    def answerable_ids(self, conversation, owner_turn) -> tuple[str, ...]:
        """Snapshot contextual answer eligibility at canonical owner admission.

        An unrelated later assistant response supersedes the question as the
        reply antecedent. Explicit grounded choices retain their existing
        validation path; an open note alone cannot authorize yes/dismiss.
        """
        turns = conversation.turns
        if (
            conversation.status is not ConversationStatus.ACTIVE
            or not turns
            or turns[-1] is not owner_turn
            or owner_turn.role is not ConversationRole.USER
        ):
            return ()
        previous = next(
            (t for t in reversed(turns[:-1]) if t.role is ConversationRole.ASSISTANT),
            None,
        )
        if previous is None or previous.interrupted:
            return ()
        return tuple(
            sorted(
                note.question_id
                for note in self.pending(conversation.session_id)
                if self._delivered.get(note.question_id) == previous.turn_id
            )
        )

    def clear(self, session_id=None) -> None:
        for note in list(self._open.values()):
            if session_id is None or note.session_id == session_id:
                self.close(note)
