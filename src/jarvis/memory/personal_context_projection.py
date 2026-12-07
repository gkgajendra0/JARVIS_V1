"""Question-bound personal evidence contracts; canonical storage retains truth."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from jarvis.personal_learning_scope import (
    LEGACY_FACETS,
    POLICY_VERSION,
    SUPPRESSION_KEYS,
)

from .assertions import SemanticAssertionRecord
from .context_coordinator import order_evidence
from .types import AssertionState, FreshnessClass, Sensitivity, ValueType

ScopeKey = Literal[
    "owned_item.vehicle",
    "owned_item.device",
    "owned_item.other",
    "food_preference",
    "response_preference",
    "routine",
    "goal",
    "personal_fact",
    "activity",
    "event",
    "plan",
]
SelectionPurpose = Literal["identify", "relevant", "list"]


# A current question that refers back ("When did I sell it?") may name its
# target from the owner's earlier turns in the same authorised session. A
# closed list of referring words gates that; anything else must still quote
# the current question.
_REFERRING = re.compile(
    r"\b(?:it|its|that|this|these|those|them|one|woh|wo|vo|voh|use|usko|"
    r"uska|isko|iska|ye|yeh)\b",
    re.IGNORECASE,
)
_REFERENCE_TURNS = 4


class PersonalContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    scope_key: ScopeKey
    purpose: SelectionPurpose = "list"
    target_quote: str | None = None
    # Set only by parse_context_requests (never by the model): the earlier
    # owner turns of the bound session that the target was quoted from.
    reference: tuple[str, ...] | None = None

    @model_validator(mode="before")
    @classmethod
    def validate_target(cls, value):
        if isinstance(value, dict):
            value = dict(value)
            purpose = value.get(
                "purpose", "identify" if "target_quote" in value else "list"
            )
            if (purpose == "identify") != ("target_quote" in value):
                raise ValueError(
                    "identify requires a target; list/relevant use the canonical question"
                )
        if isinstance(value, dict) and "reference" in value:
            raise ValueError("invalid context request")
        if isinstance(value, dict) and "target_quote" in value:
            quote = value["target_quote"]
            if (
                type(quote) is not str
                or not quote.strip()
                or len(quote.encode("utf-8")) > 256
                or value.get("scope_key") in ("food_preference", "response_preference")
            ):
                raise ValueError("invalid context target")
        return value

    @model_validator(mode="after")
    def infer_legacy_purpose(self):
        if "purpose" not in self.model_fields_set:
            object.__setattr__(
                self, "purpose", "identify" if self.target_quote is not None else "list"
            )
        return self


def parse_context_requests(
    requests: object, *, question: str, context: tuple[str, ...] = ()
) -> tuple[PersonalContextRequest, ...]:
    """Validate the model's requests against the current question.

    A target must be quoted from the current question, except when the
    question refers back (closed referring-word list) and the target is
    quoted from one of the owner's earlier turns in ``context`` (the bound
    session's previous USER turns). Such a request carries those turns; the
    projection then releases the item only if it is the one unambiguous
    referent there, and otherwise asks which item was meant."""
    if type(requests) is not list or not 1 <= len(requests) <= 4:
        raise ValueError("invalid context requests")
    if not isinstance(question, str):
        raise ValueError("invalid current question")  # noqa: TRY004 - closed parser contract
    if frozenset(get_args(ScopeKey)) != SUPPRESSION_KEYS:
        raise ValueError("context scope registry mismatch")
    parsed = []
    seen = set()
    purposes = {}
    for item in requests:
        if isinstance(item, PersonalContextRequest):
            item = item.model_dump(exclude_unset=True)
        if isinstance(item, dict) and "reference" in item:
            raise ValueError("invalid context request")
        request = PersonalContextRequest.model_validate(item, strict=True)
        if (
            request.scope_key in purposes
            and purposes[request.scope_key] != request.purpose
            and "relevant" in {purposes[request.scope_key], request.purpose}
        ):
            raise ValueError("conflicting purposes for one scope")
        purposes[request.scope_key] = request.purpose
        quote = request.target_quote
        if quote is not None and quote not in question:
            earlier = tuple(t for t in context if isinstance(t, str))[
                -_REFERENCE_TURNS:
            ]
            if not (
                _REFERRING.search(question)
                and any(quote.casefold() in t.casefold() for t in earlier)
            ):
                raise ValueError("context target is not current question text")
            request = request.model_copy(update={"reference": earlier})
        key = (request.scope_key, quote)
        if key in seen:
            raise ValueError("duplicate context request")
        seen.add(key)
        parsed.append(request)
    return tuple(parsed)


@dataclass(frozen=True)
class ScopedContextSnapshot:
    entries: tuple[tuple[SemanticAssertionRecord, str], ...]
    suppression: tuple[tuple[str, int, bool], ...]
    # (source_id, canonical_ref) for the entries, read in the same transaction.
    sources: tuple[tuple[str, str], ...] = ()
    # (assertion_id, ((source_class, observed_at, evidence_text), ...)): the
    # fact's own source first, then the sources of the rows it supersedes.
    provenance: tuple[
        tuple[str, tuple[tuple[str, str | None, str | None], ...]], ...
    ] = ()


@dataclass(frozen=True)
class ContextProjection:
    status: str
    reason: str | None
    facts: tuple[dict[str, object], ...]
    selected: tuple[SemanticAssertionRecord, ...]
    scope_keys: tuple[str, ...]
    signature: str
    # Every requested scope's own outcome: "selected", "no_match",
    # "no_named_match" (a target_quote named no saved item, though the scope
    # holds facts: not absence) or "clarification_required". A mixed request releases the matched scopes and
    # names the rest, so a partial result is never presented as complete.
    scope_results: tuple[tuple[str, str], ...] = ()
    # Paging (slice 1 PR C). ``total`` facts match the request; this page
    # starts at ``offset``; ``next_offset`` is None only when the list is
    # complete. ``omitted`` counts items on this page too large to release
    # whole. ``scope_counts`` is (scope, total, released_through) per scope.
    total: int = 0
    offset: int = 0
    next_offset: int | None = None
    omitted: int = 0
    scope_counts: tuple[tuple[str, int, int], ...] = ()
    # Scopes whose target_quote only described the category ("my bike"):
    # nothing was narrowed and every item of that scope was considered.
    generic_targets: tuple[str, ...] = ()
    purposes: tuple[tuple[str, str], ...] = ()
    # Resolved named evidence is a prefix of the stable page order.
    required_count: int = 0
    required_omitted: int = 0  # this page only; session tracks cumulative
    # Per quoted target, not per scope; selection is not provider delivery.
    target_outcomes: tuple[tuple[str, str, str], ...] = ()

    @property
    def unresolved_targets(self):
        return tuple(
            (scope, quote, status)
            for scope, quote, status in self.target_outcomes
            if status not in {"selected", "generic_target"}
        )

    @property
    def target_results(self):
        return [
            {"scope_key": scope, "target_quote": quote, "status": status}
            for scope, quote, status in self.target_outcomes
        ]

    @property
    def selection(self):
        outcomes = dict(self.scope_results)
        totals = {scope: total for scope, total, _ in self.scope_counts}
        unresolved = {scope for scope, _, _ in self.unresolved_targets}
        return {
            scope: {
                "purpose": purpose,
                "requested_purposes": sorted(
                    {p for key, p in self.purposes if key == scope}
                ),
                "identity_resolved": purpose == "identify"
                and outcomes.get(scope) == "selected"
                and scope not in self.generic_targets
                and scope not in unresolved
                and totals.get(scope) == 1,
                "exhaustive": purpose == "list"
                and outcomes.get(scope) == "selected"
                and scope not in unresolved
                and self.complete,
            }
            for scope, purpose in self.purposes
        }

    @property
    def complete(self) -> bool:
        return self.next_offset is None and self.omitted == 0


def _json_default(value):
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, Enum):
        return value.value
    raise ValueError("unsupported context metadata")


def context_scope_signature(
    snapshot: ScopedContextSnapshot, scope_keys: tuple[str, ...]
) -> str:
    provenance = dict(snapshot.provenance)
    rows = sorted(
        (
            (scope, asdict(record), provenance.get(record.assertion_id))
            for record, scope in snapshot.entries
            if scope in scope_keys
        ),
        key=lambda pair: (pair[0], pair[1]["predicate"], pair[1]["assertion_id"]),
    )
    epochs = {k: (epoch, suppressed) for k, epoch, suppressed in snapshot.suppression}
    payload = [rows, [(k, *epochs.get(k, (0, False))) for k in sorted(scope_keys)]]
    return hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
            default=_json_default,
        ).encode()
    ).hexdigest()


def only_additions_from_turn(
    before: ScopedContextSnapshot,
    after: ScopedContextSnapshot,
    scope_keys: tuple[str, ...],
    canonical_ref: str,
) -> bool:
    """Whether ``after`` differs from ``before`` within ``scope_keys`` only by
    new rows learned from ``canonical_ref`` (one accepted owner turn).

    Every looked-up row and its provenance are unchanged, nothing new
    replaces anything, and suppression for those scopes is the same. Any
    other difference - a correction, forget, retraction, disabled category, or
    a row from another turn or source - is not accepted."""
    keys = set(scope_keys)

    def rows(snapshot):
        provenance = dict(snapshot.provenance)
        return {
            record.assertion_id: (scope, record, provenance.get(record.assertion_id))
            for record, scope in snapshot.entries
            if scope in keys
        }

    def suppression(snapshot):
        return {k: (e, x) for k, e, x in snapshot.suppression if k in keys}

    if suppression(before) != suppression(after):
        return False
    old, new = rows(before), rows(after)
    if any(new.get(assertion) != row for assertion, row in old.items()):
        return False
    added = [
        record for assertion, (_, record, _) in new.items() if assertion not in old
    ]
    references = dict(after.sources)
    return bool(added) and all(
        record.supersedes_id is None
        and references.get(record.source_id) == canonical_ref
        for record in added
    )


# Slice 1 PR C: a page holds at most 8 items or 3,000 bytes of facts,
# whichever comes first; an item is never cut.
PAGE_ITEMS = 8
PAGE_BYTES = 3000
RELEASED_STATES = frozenset(
    {
        "owned",
        "not_owned",
        "sold",
        "gave_away",
        "lost",
        "active",
        "completed",
        "planned",
        "cancelled",
    }
)
_ITEM_TIME_KEYS = ("expression", "precision", "earliest", "latest", "basis")
OVERSIZED = "item_exceeds_page_budget"


def _current_label(record, scope):
    value = record.value
    if (
        record.value_type is not ValueType.JSON
        or not isinstance(value, dict)
        or value.get("schema") != POLICY_VERSION
        or value.get("category") != scope.split(".")[0]
        or (
            scope.startswith("owned_item.") and value.get("kind") != scope.split(".")[1]
        )
    ):
        return None
    label = value.get("label")
    return (
        label
        if isinstance(label, str) and label.strip() and len(label) <= 240
        else None
    )


def _normalize_label(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _name_words(record, scope):
    """Word sets of a fact's names (its label and aliases)."""
    from .learning_catalog_page import name_words

    names = [_current_label(record, scope)]
    if isinstance(record.value, dict):
        names += [a for a in record.value.get("aliases") or () if isinstance(a, str)]
    return [w for w in (name_words(n) for n in names if n) if w]


_ARTICLES = frozenset({"the", "my", "our", "a", "an", "mera", "meri", "mere"})


GENERIC_TARGET = "generic_target"


# Read-time features only. These are not aliases, mutation targets or a registry
# of every stored detail. A shared vehicle can qualify an identity, not name one.
_PLAN_IDENTITY_SLOTS = ("destination",)
_PLAN_QUALIFIER_SLOTS = ("vehicle",)


def _plan_attribute_match(record, scope, wanted, ignored):
    """Match a current confirmed plan identity, optionally qualified by vehicle.

    Display names remain separate. Never search options, arbitrary prose,
    provenance or previous rows. Each identity is tested separately: words from
    unrelated identities must not manufacture a name. The caller's canonical
    snapshot and existing release checks still own authorization/currentness.
    """
    from .learning_catalog_page import name_words

    if (
        scope != "plan"
        or _current_label(record, scope) is None
        or record.state is not AssertionState.ACTIVE
        or record.system_to is not None
        or record.value.get("certainty") != "confirmed"
    ):
        return False
    slots = record.value.get("slots")
    if not isinstance(slots, dict):
        return False

    def confirmed(name):
        slot = slots.get(name)
        if (
            not isinstance(slot, dict)
            or slot.get("certainty") != "confirmed"
            or slot.get("options") != []
            or not isinstance(slot.get("value"), str)
        ):
            return set()
        return name_words(slot["value"]) - ignored

    identities = [confirmed(name) for name in _PLAN_IDENTITY_SLOTS]
    # Existing names may also be qualified, but a generic head noun cannot
    # turn the vehicle into the identity ("trip" + "Jimny" is not a name).
    identities += [words - ignored for words in _name_words(record, scope)]
    qualifiers = set().union(*(confirmed(name) for name in _PLAN_QUALIFIER_SLOTS))
    return any(
        bool(wanted & identity) and wanted <= identity | qualifiers
        for identity in identities
        if identity
    )


def _word_reference(candidates, scope, quote, *, exact=()):
    """Conservative read matching within one permitted scope.

    Exact plan names also check for conflicting structured identities.
    Returns (items, None) or ([], reason).

    Words are compared whole (the same normalized words learning uses), never
    as substrings; articles and the scope's category words ("bike", "trip")
    are ignored. A quote of only those names no item: every item of the scope
    is returned with GENERIC_TARGET (the category is not narrowed). Otherwise
    first an item whose name contains every quoted word ("Goa" -> "Goa plan",
    "Tigor" -> "Tata Tigor"); failing that, an item whose whole name is inside
    the quote ("Goa plan" -> "Goa"). For plans every discriminating query word
    must be covered by a name or its registered confirmed attributes: extra
    words cannot silently discard a conflicting vehicle. Exactly one item is
    released; two or more ask which one was meant."""
    from .learning_catalog_page import CATEGORY_HEAD_NOUNS, name_words

    ignored = _ARTICLES | CATEGORY_HEAD_NOUNS.get(scope, frozenset())
    words = name_words(quote)
    if not words:
        return list(exact), None  # an exact name need not tokenize as words
    wanted = words - ignored
    if not wanted:
        return (list(exact), None) if exact else (list(candidates), GENERIC_TARGET)
    names = {r.assertion_id: _name_words(r, scope) for r in candidates}
    matched = list(exact)
    if not matched:
        for test in (
            lambda n: wanted <= n,
            lambda n: scope != "plan" and bool(n - ignored) and (n - ignored) <= wanted,
        ):
            matched = [
                r for r in candidates if any(test(n) for n in names[r.assertion_id])
            ]
            if matched:
                break
    # Include attribute matches even after an exact display-name match; an
    # equally supported different plan requires clarification, never priority.
    selected = {r.assertion_id: r for r in matched}
    selected.update(
        (r.assertion_id, r)
        for r in candidates
        if _plan_attribute_match(r, scope, wanted, ignored)
    )
    if not selected and scope == "plan":
        # Several incomplete names still mean "which one?", as before. This
        # preserves clarification without releasing a plan whose qualifiers
        # were ignored. A fully supported identity above needs no such guess.
        partial = {
            r.assertion_id
            for r in candidates
            if any(
                bool(n - ignored) and (n - ignored) <= wanted
                for n in names[r.assertion_id]
            )
        }
        if len(partial) > 1:
            return [], "ambiguous_target"
    if len(selected) > 1:
        return [], "ambiguous_target"
    return list(selected.values()), None


def _referent(candidates, scope, quote, turns):
    """The single item a referring question means, from the owner's earlier
    turns only. Returns (items, None) or ([], reason).

    The referent is what the most recent earlier owner turn that names any
    item of this scope names (by a word that belongs to that item's names
    and to no other item's). It is released only when that turn names exactly
    one item and the model's quote names that same item; two named items ask
    which one was meant."""
    from .learning_catalog_page import name_words

    names = {r.assertion_id: _name_words(r, scope) for r in candidates}
    every = {r.assertion_id: set().union(*names[r.assertion_id]) for r in candidates}
    distinct = {
        r.assertion_id: {
            w
            for w in every[r.assertion_id]
            if len(w) >= 3
            and not any(w in every[o.assertion_id] for o in candidates if o is not r)
        }
        for r in candidates
    }
    mentioned = []
    for text in reversed(turns):
        words = name_words(text)
        mentioned = [r for r in candidates if distinct[r.assertion_id] & words]
        if mentioned:
            break
    wanted = name_words(quote)
    quoted = [
        r
        for r in candidates
        if wanted and any(wanted <= n for n in names[r.assertion_id])
    ]
    if len(mentioned) > 1:
        return [], "ambiguous_reference"
    if len(mentioned) == 1 and quoted == mentioned:
        return mentioned, None
    return [], "unresolved_target"


def _encoded_size(facts) -> int:
    return len(
        json.dumps(
            facts, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    )


def _owner_today(temporal, now):
    anchor = temporal.get("anchor_at") if isinstance(temporal, dict) else None
    zone = datetime.fromisoformat(anchor).tzinfo if isinstance(anchor, str) else None
    return now.astimezone(zone).date() if zone is not None else now.date()


def _sort_label(record, scope):
    label = _current_label(record, scope)
    return _normalize_label(label if label is not None else record.normalized_text)


_OWNER_SOURCES = {
    "owner_direct": "owner_said",
    "owner_explicit": "owner_asked_to_remember",
}


def _told_date(observed_at):
    """The owner's local date for a source's observed time, or None when it is
    missing or unreadable (never guessed)."""
    if not isinstance(observed_at, str) or not observed_at:
        return None
    try:
        moment = datetime.fromisoformat(observed_at)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone().date().isoformat()


def _learned(chain):
    """How and when the owner told Jarvis this fact.

    ``told.date`` is the owner's local date of the turn the current row came
    from; ``first_told`` is the earliest owner turn in the same item's lineage
    when that is a different telling (for example the original statement
    before a correction). A date that is unknown is null, never inferred from
    the recording time. Only owner sources carry a told date; other sources
    are named by class with an unknown date."""
    if not chain:
        return {"told": {"how": "unknown", "date": None}}
    source_class, observed_at, quote = chain[0]
    how = _OWNER_SOURCES.get(source_class)
    told = {
        "how": how or source_class,
        "date": _told_date(observed_at) if how else None,
    }
    if quote and how:
        told["quote"] = quote
    learned = {"told": told}
    earlier = [
        (c, o, q) for c, o, q in chain[1:] if c in _OWNER_SOURCES and _told_date(o)
    ]
    if earlier:
        c, o, q = earlier[-1]
        if _told_date(o) != told["date"] or (q and q != told.get("quote")):
            first = {"how": _OWNER_SOURCES[c], "date": _told_date(o)}
            if q:
                first["quote"] = q
            learned["first_told"] = first
    return learned


def _released_fact(r, scope, ordinal, now, chain=None, clock_context=None):
    """One fact as released, or None when the stored row is not releasable."""
    from .personal_time import date_status

    if (
        r.subject_scope != "personal"
        or r.subject != "owner"
        or r.state is not AssertionState.ACTIVE
        or r.valid_to is not None
        or r.sensitivity is not Sensitivity.STANDARD
        or r.freshness_class is FreshnessClass.TIME_SENSITIVE
        or not isinstance(r.normalized_text, str)
        or not r.normalized_text
    ):
        return None
    text = r.normalized_text
    if r.value_type is ValueType.TEXT and r.predicate not in LEGACY_FACETS:
        if not isinstance(r.value, str) or not r.value:
            return None
        # Registered corrections retain scope, not the opaque display prefix.
        text = f"{scope}: {r.value}"
    fact = {
        "evidence_ref": ordinal,
        "scope_key": scope,
        "text": text,
        "recorded_at": _json_default(r.system_from),
        "freshness": "last_known",
    }
    if chain is not None:
        fact.update(_learned(chain))
    if isinstance(r.value, dict) and r.value.get("schema") == POLICY_VERSION:
        state = r.value.get("state")
        if state not in RELEASED_STATES:
            return None
        fact["state"] = state
        for key in (
            "certainty",
            "temporal",
            "location",
            "reason",
            "aliases",
            "details",
            "plan_status",
            "slots",
        ):
            if key in r.value:
                fact[key] = r.value[key]
        for key in ("acquired", "disposed"):
            stated = r.value.get(key)
            if isinstance(stated, dict):
                fact[key] = {k: stated.get(k) for k in _ITEM_TIME_KEYS}
        temporal = fact.get("temporal")
        if isinstance(temporal, dict) and temporal.get("precision"):
            # Only the precision held is released; a passed window says
            # nothing about whether the plan happened.
            fact["temporal"] = {
                **temporal,
                "date_status": date_status(
                    temporal,
                    clock_context.at.date()
                    if clock_context
                    else _owner_today(temporal, now),
                ),
            }
    if clock_context is not None:
        from .request_clock import calendar_evidence

        calendar = {
            key: calendar_evidence(fact[key])
            for key in ("acquired", "disposed", "temporal")
            if isinstance(fact.get(key), dict)
        }
        if calendar:
            fact["calendar"] = calendar
    return fact


def _oversized_fact(fact, label):
    """An item larger than a whole page: released in a reduced, explicitly
    marked form that names it by its stored label when that is short (never
    cut mid-value, never an empty page). The omitted details are not
    summarized or guessed."""
    reduced = {
        key: fact[key]
        for key in ("evidence_ref", "scope_key", "state", "recorded_at", "freshness")
        if key in fact
    }
    if label is not None:
        reduced["label"] = label
    reduced["omitted"] = OVERSIZED
    return reduced


def project_personal_context(
    snapshot: ScopedContextSnapshot,
    requests: tuple[PersonalContextRequest, ...],
    *,
    offset: int = 0,
    now: datetime | None = None,
    question: str | None = None,
    clock_context=None,
) -> ContextProjection:
    """One page of the requested scopes' current facts.

    Resolved named evidence precedes ranked evidence, then list items.
    Within each group ordering is deterministic; ``offset`` counts
    facts already released for this question. The projection reports the
    total, how many this page holds, and the next offset, so a partial list is
    never presented as complete."""
    scopes = tuple(sorted({r.scope_key for r in requests}))
    now = clock_context.at if clock_context else (now or datetime.now(UTC))
    provenance = dict(snapshot.provenance)

    outcome = {}
    target_outcome = {}

    def target_results():
        for (scope, quote), status in sorted(target_outcome.items()):
            if (
                status in {"selected", "generic_target"}
                and outcome[scope] == "clarification_required"
            ):
                status = "withheld"
            yield scope, quote, status

    def result(status, reason=None, facts=(), selected=(), signature="", **paging):
        targets = () if status == "unavailable" else tuple(target_results())
        return ContextProjection(
            status,
            reason,
            tuple(facts),
            tuple(selected),
            scopes,
            signature,
            ()
            if status == "unavailable"  # nothing was reliably checked
            else tuple((scope, outcome[scope]) for scope in scopes if scope in outcome),
            **paging,
            generic_targets=tuple(sorted(set(generic))),
            purposes=tuple(sorted({(r.scope_key, r.purpose) for r in requests})),
            target_outcomes=targets,
        )

    generic = []

    def settle(request, status, *, generic_target=False):
        scope = request.scope_key
        if request.target_quote is not None:
            target_outcome[scope, request.target_quote] = (
                "generic_target" if generic_target and status == "selected" else status
            )
        # Preserve the conservative scope-level release rule. Individual quoted
        # targets retain their own outcomes even when another target matches.
        rank = {
            "no_match": 0,
            "no_named_match": 0,
            "selected": 1,
            "clarification_required": 2,
        }
        if rank[status] >= rank.get(outcome.get(scope), -1):
            outcome[scope] = status

    try:
        if type(offset) is not int or offset < 0:
            return result("unavailable", "storage_unavailable")
        relevance_scopes = {r.scope_key for r in requests if r.purpose == "relevant"}
        relevance_rank = {}
        if relevance_scopes:
            if not isinstance(question, str) or not question.strip():
                return result("unavailable", "missing_canonical_question")
            from .personal_search import rank_current_records

            ranked = rank_current_records(
                [row for row, scope in snapshot.entries if scope in relevance_scopes],
                question,
                scopes={
                    row.assertion_id: scope
                    for row, scope in snapshot.entries
                    if scope in relevance_scopes
                },
            )
            relevance_rank = {ident: index for index, ident in enumerate(ranked)}
        chosen = {}
        identified = set()
        clarification = None
        for request in requests:
            generic_target = False
            candidates = [
                r for r, scope in snapshot.entries if scope == request.scope_key
            ]
            if request.purpose == "relevant":
                candidates = [r for r in candidates if r.assertion_id in relevance_rank]
            elif request.reference is not None:
                candidates, unclear = _referent(
                    candidates,
                    request.scope_key,
                    request.target_quote,
                    request.reference,
                )
                if unclear:
                    clarification = clarification or unclear
                    settle(request, "clarification_required")
                    continue
            elif request.target_quote is not None:
                labels = [(r, _current_label(r, request.scope_key)) for r in candidates]
                candidates = [
                    r
                    for r, label in labels
                    if label is not None
                    and _normalize_label(label)
                    == _normalize_label(request.target_quote)
                ]
                unclear = None
                if len(candidates) > 1:
                    unclear = "ambiguous_target"
                elif not candidates or request.scope_key == "plan":
                    candidates, unclear = _word_reference(
                        [r for r, _ in labels],
                        request.scope_key,
                        request.target_quote,
                        exact=candidates,
                    )
                    if unclear == GENERIC_TARGET:
                        # Only a description of the category: not narrowed.
                        unclear = None
                        generic.append(request.scope_key)
                        generic_target = True
                    elif (
                        not candidates
                        and not unclear
                        and any(label is None for _, label in labels)
                    ):
                        unclear = "unresolved_target"
                    elif not candidates and not unclear and labels:
                        # The quote named no saved item, but the category is
                        # not empty: never report that as absence.
                        settle(request, "no_named_match")
                        continue
                if unclear:
                    # That scope releases nothing; matched scopes still do.
                    clarification = clarification or unclear
                    settle(request, "clarification_required")
                    continue
            settle(
                request,
                "selected" if candidates else "no_match",
                generic_target=generic_target,
            )
            if (
                request.purpose == "identify"
                and len(candidates) == 1
                and not generic_target
            ):
                identified.add(candidates[0].assertion_id)
            for r in candidates:
                chosen[r.assertion_id] = (r, request.scope_key)
        chosen = {k: v for k, v in chosen.items() if outcome[v[1]] == "selected"}
        if not chosen:
            if clarification:
                return result("clarification_required", clarification)
            return result("no_match")
        ordered, required_count = order_evidence(
            chosen, identified, relevance_rank, _sort_label
        )
        total = len(ordered)
        if offset >= total:
            return result("unavailable", "storage_unavailable")
        facts = []
        selected = []
        omitted = 0
        required_omitted = 0
        for ordinal, (r, scope) in enumerate(ordered[offset:], start=offset + 1):
            if len(facts) >= PAGE_ITEMS:
                break
            fact = _released_fact(
                r, scope, ordinal, now, provenance.get(r.assertion_id), clock_context
            )
            if fact is None:
                return result("unavailable", "storage_unavailable")
            if _encoded_size([*facts, fact]) > PAGE_BYTES:
                if facts:
                    break  # the page ends by bytes; the next page starts here
                fact = _oversized_fact(fact, _current_label(r, scope))
                if _encoded_size([fact]) > PAGE_BYTES:
                    return result("unavailable", "storage_unavailable")
                omitted += 1
                if ordinal <= required_count:
                    required_omitted += 1
            facts.append(fact)
            selected.append(r)
        released_through = offset + len(facts)
        per_scope = {}
        for index, (_, scope) in enumerate(ordered):
            entry = per_scope.setdefault(scope, [0, 0])
            entry[0] += 1
            if index < released_through:
                entry[1] += 1
        return result(
            "selected",
            facts=facts,
            selected=selected,
            signature=context_scope_signature(snapshot, scopes),
            total=total,
            offset=offset,
            next_offset=released_through if released_through < total else None,
            omitted=omitted,
            required_count=required_count,
            required_omitted=required_omitted,
            scope_counts=tuple(
                (scope, counts[0], counts[1])
                for scope, counts in sorted(per_scope.items())
            ),
        )
    except (TypeError, ValueError, AttributeError):
        return result("unavailable", "storage_unavailable")
