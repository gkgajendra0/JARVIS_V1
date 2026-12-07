"""Deterministic value rules for personal memory slice 1.

Structural only: nothing here decides meaning from keywords. The model
proposes; these rules enforce structure the application owns.
"""

from __future__ import annotations

import re
import unicodedata
from itertools import combinations

from .personal_time import time_object

QUOTE_CEILING = 500  # a ceiling, not a target
_QUOTE_JOIN = " … "

# Identifiers are excluded from item details in slice 1 (owner decision).
_PLATE = re.compile(r"\b[A-Z]{2}[\s-]?\d{1,2}[\s-]?[A-Z]{0,3}[\s-]?\d{4}\b")
_IDENTIFIER = re.compile(
    r"(?ix)"
    r"\b[a-hj-npr-z0-9]{17}\b"  # VIN-shaped
    r"|\b(?:serial|s/n|imei|chassis|engine\s+no)\b"
    r"|\b(?=[a-z0-9]*\d)(?=[a-z0-9]*[a-z])[a-z0-9]{10,}\b"  # long mixed code
)

SLOT_NAMES = ("destination", "when", "vehicle", "stay", "companions", "other")
PLAN_STATE = {
    "considering": "planned",
    "planned": "planned",
    "cancelled": "cancelled",
    "done": "completed",
}
DISPOSED_STATES = frozenset({"not_owned", "sold", "gave_away", "lost"})


def has_identifier(text: str | None) -> bool:
    return bool(text) and (
        _PLATE.search(text) is not None or _IDENTIFIER.search(text) is not None
    )


def slot_options(slot) -> tuple[str, ...]:
    """Distinct options in the order supplied by the grounded proposal."""
    return tuple(dict.fromkeys(o for o in slot.options or () if o))


def _distinct_uncertain_options(options) -> bool:
    """Conservative surface check, not semantic inference.

    An uncertain proposal with overlapping identities may be an idiom,
    negation or alias, rather than separate choices. Keep it unclear.
    Distinct surfaces only permit asking; they never authorize storage.
    """
    words = [
        set(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))
        for text in options
    ]
    return all(words) and not any(
        a <= b or b <= a for a, b in combinations(words, 2)
    )


def slot_disposition(slot) -> str:
    """Single structural contract for clarification and durable preparation.

    A list of options without a value is a proposal to CHECK the owner's
    alternatives, not proof that the alternatives are real. Do not confuse
    an uncertain choice with an uncertain meaning. A competing value or
    overlapping uncertain options remain unclear. No uncertainty is upgraded
    to truth.
    """
    if slot is None:
        return "absent"
    options = slot_options(slot)
    if len(options) >= 2:
        if slot.certainty != "uncertain" or (
            not slot.value and _distinct_uncertain_options(options)
        ):
            return "pending_alternatives"
        return "unclear"
    if (slot.certainty == "uncertain" and (slot.value or options)) or (
        len(options) == 1 and not slot.value
    ):
        return "unclear"
    return "stated" if slot.value else "absent"


def normalized_slots(slots, confirmed=()) -> dict[str, dict]:
    """Slots as stored. General evidence rules, whatever the wording:

    - A detail is decided only by a value the proposal states. Options are
      never promoted to a value: mentioning something is not choosing it.
    - Alternatives (two or more distinct options) are the model's reading of
      the owner's words, so they are stored only for details the owner
      confirmed in answer to Jarvis's question (``confirmed``, set by the
      learning runtime); until then they stay pending in the conversation,
      whatever certainty the model gave them.
    - A lone option is a mention, not a choice, and is not stored.
    - A slot whose meaning the proposal marks uncertain is not stored: an
      unclear detail is asked about, never saved as a guessed fact.

    Confirmed alternatives are undecided: no value, certainty tentative.
    Options never touch the plan's own status."""
    stored = {}
    if slots is None:
        return stored
    for name in SLOT_NAMES:
        slot = getattr(slots, name)
        if slot is None:
            continue
        disposition = slot_disposition(slot)
        if disposition == "pending_alternatives" and name in confirmed:
            stored[name] = {
                "value": None,
                "options": list(slot_options(slot)),
                "certainty": "tentative",
            }
        elif disposition == "stated":
            stored[name] = {
                "value": slot.value,
                "options": [],
                "certainty": slot.certainty,
            }
    return stored


def item_time(expression: str | None, anchor, *, past: bool = False) -> dict | None:
    """When an item was acquired or disposed of, at the precision said.

    ``past=True`` only when the caller has supporting context that the time
    already happened; a bare month then gets an inferred year, marked
    ``basis="inferred_year"`` (personal_time module). Otherwise a bare month
    stays unresolved with its wording."""
    if not expression:
        return None
    return time_object(expression, anchor, direction="past" if past else None)


def _clauses(fragment: str) -> list[str]:
    parts = re.split(r"(?<=[.!?;])\s+|\n+", fragment)
    return [p.strip() for p in parts if p.strip()]


def _without_others(clause: str, wanted: list[str], others: list[str]) -> str:
    """Where separable, keep only the comma/conjunction part of a clause that
    names this fact and none of the other facts from the same sentence."""
    if not any(o in clause.casefold() for o in others):
        return clause
    parts = [
        re.sub(r"^(?:and|aur)\s+", "", p.strip(" ,"), flags=re.IGNORECASE)
        for p in re.split(r",\s*|\s+(?:and|aur)\s+", clause)
        if p and p.strip(" ,")
    ]
    own = [
        p
        for p in parts
        if any(n in p.casefold() for n in wanted)
        and not any(o in p.casefold() for o in others)
    ]
    return ", ".join(own) if own else clause


def minimal_quote(
    fragments: list[str], needles: list[str], others: list[str] | None = None
) -> str | None:
    """The minimum supporting owner quote: only the clauses of the grounded
    evidence that contain the fact's own words, joined in order. 500
    characters is a ceiling; if even the shortest supporting clause exceeds
    it, no quote is kept."""
    wanted = [n.casefold() for n in needles if n]
    if not wanted:
        return None
    other_names = [
        o.casefold()
        for o in (others or [])
        if o and not any(o.casefold() in n or n in o.casefold() for n in wanted)
    ]
    chosen = []
    for fragment in fragments:
        for clause in _clauses(fragment):
            if any(n in clause.casefold() for n in wanted):
                clause = _without_others(clause, wanted, other_names)
                if clause not in chosen:
                    chosen.append(clause)
    if not chosen:
        return None
    quote = _QUOTE_JOIN.join(chosen)
    if len(quote) <= QUOTE_CEILING:
        return quote
    primary = wanted[0]
    single = sorted((c for c in chosen if primary in c.casefold()), key=len) or sorted(
        chosen, key=len
    )
    return single[0] if len(single[0]) <= QUOTE_CEILING else None


def _within(new: dict, old: dict) -> bool:
    """A refined time must be the same or finer and inside the old bounds."""
    if old.get("precision") in (None, "unresolved") or not old.get("earliest"):
        return True
    if new.get("precision") in (None, "unresolved") or not new.get("earliest"):
        return False
    return old["earliest"] <= new["earliest"] and new["latest"] <= old["latest"]


def _option_key(text) -> str:
    return " ".join(str(text).casefold().split())


def option_keys(value) -> set[str]:
    """Normalized options of every undecided slot of a stored plan value."""
    keys = set()
    if not isinstance(value, dict):
        return keys
    for slot in (value.get("slots") or {}).values():
        if isinstance(slot, dict) and not slot.get("value"):
            keys |= {_option_key(o) for o in slot.get("options") or () if o}
    return keys


def decided_options(old: dict, added: dict) -> dict[str, str]:
    """The slots a new statement decides among the owner's stated alternatives,
    as {slot: normalized chosen option}; empty when it is not such a decision.

    A decision is: a stored slot with no value and options, and a new value
    that is one of those options ("Ladakh or winter Spiti" -> "winter Spiti"),
    stated with confirmed certainty in a plan that is not merely being
    considered. Any other disagreement (a value never offered, an
    already-decided slot, a tentative choice, conflicting details) means it is
    not a decision and keeps its existing handling."""
    if added.get("plan_status") in {"considering", "cancelled", "done"}:
        return {}
    old_slots = old.get("slots") or {}
    rest = {}
    decided = {}
    for name, slot in (added.get("slots") or {}).items():
        current = old_slots.get(name)
        if current is None or current == slot:
            rest[name] = slot
            continue
        options = {_option_key(o) for o in current.get("options") or () if o}
        value = slot.get("value")
        if (
            not current.get("value")
            and value
            and _option_key(value) in options
            and slot.get("certainty") == "confirmed"
        ):
            decided[name] = _option_key(value)
            continue
        return {}
    if not decided:
        return {}
    merged, reason = refine_merge(old, {**added, "slots": rest})
    return decided if merged is not None or reason == "already_stored" else {}


def decides_stated_options(old: dict, added: dict) -> bool:
    """True when ``added`` decides among the plan's stated alternatives
    (see :func:`decided_options`). That is a real change of the plan (the
    earlier row, with its options, stays in history), never a refine and never
    a conflict."""
    return bool(decided_options(old, added))


def refine_merge(old: dict, added: dict) -> tuple[dict | None, str]:
    """Merge detail into a true-but-less-complete stored value.

    Returns (merged, "") when something consistent was added, (None,
    "already_stored") when nothing new was said, or (None, reason) when the
    new detail contradicts the stored one (that is a correction or a real
    change, never a refine)."""
    merged = dict(old)
    changed = False
    aliases = list(old.get("aliases") or [])
    for alias in added.get("aliases") or []:
        if (
            alias.casefold() not in {a.casefold() for a in aliases}
            and alias.casefold() != str(old.get("label", "")).casefold()
        ):
            aliases.append(alias)
            changed = True
    if aliases:
        merged["aliases"] = aliases[:8]
    details = added.get("details")
    if details:
        current = old.get("details")
        if not current:
            merged["details"] = details
            changed = True
        elif details.casefold() != current.casefold():
            if current.casefold() in details.casefold():
                merged["details"] = details
                changed = True
            else:
                return None, "refine_conflicts_existing_detail"
    for key in ("acquired", "disposed"):
        new_time = added.get(key)
        if not new_time:
            continue
        current = old.get(key)
        if not current:
            merged[key] = new_time
            changed = True
        elif (current.get("earliest"), current.get("latest")) == (
            new_time.get("earliest"),
            new_time.get("latest"),
        ) and current.get("precision") == new_time.get("precision"):
            continue
        elif _within(new_time, current):
            merged[key] = new_time
            changed = True
        else:
            return None, "refine_conflicts_existing_detail"
    slots = dict(old.get("slots") or {})
    for name, slot in (added.get("slots") or {}).items():
        if name not in slots:
            slots[name] = slot
            changed = True
        elif slots[name] != slot:
            # Deciding or changing a plan detail is a real change, not a refine.
            return None, "refine_conflicts_existing_detail"
    if slots:
        merged["slots"] = slots
    return (merged, "") if changed else (None, "already_stored")
