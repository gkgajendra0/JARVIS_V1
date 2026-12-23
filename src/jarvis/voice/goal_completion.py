"""Whole-goal completion for voice Hands goals: a verified requirement ledger.

Architecture (14 Dec 2026 release audit)
---------------------------------------
Understanding WHAT the user asked for is the planner's job; proving that it HAPPENED
is JARVIS's job. The two are kept apart:

1. Requirement ledger. On its first turn the planner decomposes the latest USER
   goal into requirements: a verbatim ``span`` of the transcript, the typed
   ``operation`` that fulfils it, and - only where the user stated them - a
   verbatim ``target``, the verbatim literal ``text`` to enter, the ``keys`` the
   user named, and whether order relative to the previous part does not matter.
   JARVIS validates the ledger mechanically and language-agnostically: spans and
   literals must be verbatim (literals case- and punctuation-exact), every
   requested clause of the transcript must be covered, targets must resolve to
   one installed identity, keys must be named, and every part the deterministic
   grammar can derive must agree with the ledger (the planner cannot drop "mute
   it"). When the planner gives no valid ledger, a ledger derived entirely from the
   deterministic grammar is used if every clause derives; otherwise no requirement
   set exists and success can never be reported.

2. Effect evidence. Each requirement is matched against what EXECUTED, never
   against what the planner claimed: the same operation, the action's own resolved
   target, the exact literal in an executed step, the named chords in executed
   key steps, at a distinct position, in spoken order unless marked order-free.
   UI plans are judged from the executor's per-step records, not from a plan-level
   flag; a mere post-mutation inspection is not proof. Levels:

   * verified - the executor independently confirmed the postcondition (native
     verification, or a later successful ``verify_value`` of the requested
     literal / state);
   * performed - executed successfully, effect not independently confirmed.

   All requirements verified -> success (no further inference). All satisfied but
   some only performed -> ``unverified`` (truthfully reported, never success). Any
   unsatisfied requirement -> never success.

Nothing here knows an application, and no natural-language vocabulary is used to
decide whether an effect happened.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any

from jarvis.voice.hands_canonical_commands import parse_canonical_command
from jarvis.voice.hands_proposals import request_clauses

MAX_REQUIREMENTS = 8
_UI_PLAN = "execute_windows_plan"
_VISUAL_TASK = "execute_visual_desktop_task"
_UI_EFFECT_STEPS = frozenset({"focus", "click", "invoke", "set_value", "press_keys"})
_TEXT_STEPS = frozenset({"send_text", "set_value"})
_REFERENCE_TOKENS = frozenset(
    {"it", "that", "this", "them", "isko", "usko", "ise", "use", "इसे", "उसे", "इसको"}
)


class LedgerError(ValueError):
    """The planner's requirement ledger failed validation (``code`` is content-free)."""

    def __init__(
        self, code: str, message: str = "", *, index: int | None = None
    ) -> None:
        super().__init__(message or code)
        self.code = code
        # Position (in spoken order) of the requirement or clause that failed;
        # content-free, so it can be logged for diagnosis.
        self.index = index


@dataclass(frozen=True, slots=True)
class MentionedTarget:
    app_id: str
    display_name: str


@dataclass(frozen=True, slots=True)
class LedgerRequirement:
    index: int
    span: str
    start: int
    operation: str
    target: str | None = None
    text: str | None = None
    keys: tuple[str, ...] = ()
    order_free: bool = False
    kind: str = "change"  # "change" (state mutation) or "read" (information)
    app_ids: tuple[str, ...] = ()
    app_names: tuple[str, ...] = ()
    source: str = "planner"
    # Parameters the deterministic grammar derived for this part (e.g. a level).
    parameters: tuple[tuple[str, Any], ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutedStep:
    action: Any  # NormalizedAction
    result: Any  # CapabilityResult
    evidence: str = ""  # retained for diagnostics only; never used as proof
    read_only: bool = False  # from the governed executor's side-effect profile


@dataclass(frozen=True, slots=True)
class CompletionAssessment:
    complete: bool
    verified: bool
    has_ledger: bool
    unsatisfied_parts: tuple[str, ...] = ()
    unverified_parts: tuple[str, ...] = ()
    unaddressed_targets: tuple[str, ...] = ()
    requirement_count: int = 0

    @property
    def target_gap(self) -> bool:
        return bool(self.unaddressed_targets)

    def observation(self, step: int) -> dict[str, Any]:
        """Feedback to the planner when a completion claim is refused."""

        reasons = []
        if not self.has_ledger:
            reasons.append(
                "no valid requirement ledger was given; return goal_requirements"
            )
        if self.unsatisfied_parts:
            reasons.append(
                "requested part(s) without a matching executed effect: "
                + "; ".join(self.unsatisfied_parts)
            )
        if self.unaddressed_targets:
            reasons.append(
                "named target(s) not acted on: " + ", ".join(self.unaddressed_targets)
            )
        return {
            "step": step,
            "operation": "completion_check",
            "status": "rejected",
            "ok": False,
            "verified": False,
            "reason": "; ".join(reasons) or "the whole USER goal is not yet verified",
            "data": {
                "unsatisfied_parts": list(self.unsatisfied_parts),
                "unaddressed_targets": list(self.unaddressed_targets),
            },
        }


# ----------------------------------------------------------------- text helpers


def _norm(text: object) -> str:
    """NFKC, whitespace collapsed, case and punctuation preserved."""

    return " ".join(unicodedata.normalize("NFKC", str(text or "")).split())


def _fold(text: object) -> str:
    return _norm(text).lower()


def _tokens(text: object) -> list[str]:
    return re.sub(r"[^\w]+", " ", _fold(text)).split()


# ------------------------------------------------- deterministic grammar parts


def _parse(text: str):
    command = parse_canonical_command(text)
    return command if command is not None and command.kind == "action" else None


def _without_references(clause: str) -> str:
    return " ".join(t for t in clause.split() if t not in _REFERENCE_TOKENS)


def mentioned_targets(resolver, text: str) -> tuple[MentionedTarget, ...]:
    """Installed-app identities named in the text."""

    if resolver is None:
        return ()
    try:
        ranked = resolver._mentioned_apps((text,))
    except Exception:  # noqa: BLE001 - assessment must never crash a goal
        return ()
    seen: dict[str, MentionedTarget] = {}
    for _score, app, _text in ranked:
        seen.setdefault(app.app_id, MentionedTarget(app.app_id, app.display_name))
    return tuple(seen.values())


def _derive(clauses: tuple[str, ...], names_app) -> list[Any]:
    """Deterministic command per clause, with references and coordination.

    Coordinated ellipsis applies only to a clause that is a bare app target the
    user named ("... and Notepad"), never to a clause with its own verb.
    """

    direct = []
    for clause in clauses:
        command = _parse(clause)
        if command is None:
            stripped = _without_references(clause)
            if stripped and stripped != clause:
                command = _parse(stripped)
        direct.append(command)
    derived = list(direct)
    for index, clause in enumerate(clauses):
        if derived[index] is not None or len(_tokens(clause)) > 4:
            continue
        if not names_app(clause):
            continue
        for neighbour in (index - 1, index + 1):
            if not 0 <= neighbour < len(clauses) or direct[neighbour] is None:
                continue
            other = direct[neighbour]
            app = other.parameters.get("app")
            if not isinstance(app, str) or app not in clauses[neighbour]:
                continue
            candidate = _parse(clauses[neighbour].replace(app, clause.strip(), 1))
            if (
                candidate is not None
                and candidate.operation == other.operation
                and candidate.parameters.get("app") == clause.strip()
            ):
                derived[index] = candidate
                break
    return derived


def _clauses(goal: str) -> tuple[str, ...]:
    return tuple(request_clauses(goal)) or (_fold(goal),)


# Connectors as the deterministic grammar itself splits on them (its own
# vocabulary, used only where that grammar already understood every clause).
_SEQUENCE_CONNECTORS = frozenset({"then", "phir", "fir", "फिर", "before"})
_ALTERNATIVE_CONNECTORS = frozenset({"or", "या"})
_RELATIVE_CONNECTORS = frozenset({"after"})


def _goal_tokens(goal: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in re.finditer(r"\w+", _fold(goal))]


def _locate_clauses(
    goal: str, clauses: tuple[str, ...]
) -> list[tuple[int, int] | None]:
    """Token index range [first, last) of each clause in the goal, in order."""

    tokens = [token for token, _start, _end in _goal_tokens(goal)]
    out: list[tuple[int, int] | None] = []
    cursor = 0
    for clause in clauses:
        wanted = _tokens(clause)
        found = None
        if wanted:
            for begin in (cursor, 0):
                for index in range(begin, len(tokens) - len(wanted) + 1):
                    if tokens[index : index + len(wanted)] == wanted:
                        found = (index, index + len(wanted))
                        break
                if found is not None:
                    break
        out.append(found)
        if found is not None:
            cursor = found[1]
    return out


def _connectors(
    goal: str, located: list[tuple[int, int] | None]
) -> list[set[str]] | None:
    """Words between consecutive clauses, or ``None`` if a clause is unlocated."""

    if any(item is None for item in located):
        return None
    tokens = [token for token, _start, _end in _goal_tokens(goal)]
    return [
        set(tokens[located[i][1] : located[i + 1][0]])  # type: ignore[index]
        for i in range(len(located) - 1)
    ]


def _names_app(resolver):
    """Whether a clause IS a bare app name (for coordinated ellipsis only).

    "Mentions an app" is not enough: fuzzy entity grounding matches "type hello
    world" to installed apps named "Word" and "Hello" (15 Dec physical run),
    which turned the typing part into ``open_app "type hello world"`` and made
    every correct planner ledger "contradict" the transcript. A clause qualifies
    only when every content word of it belongs to one mentioned app's name.
    """

    from jarvis.voice.hands_proposals import _FILLERS

    def names_app(clause: str) -> bool:
        if resolver is None:
            return 1 <= len(_tokens(clause)) <= 2
        words = {token for token in _tokens(clause) if token not in _FILLERS}
        if not words:
            return False
        return any(
            words <= set(_tokens(target.display_name))
            for target in mentioned_targets(resolver, clause)
        )

    return names_app


def _derived_parameters(command) -> tuple[tuple[str, Any], ...]:
    return tuple(sorted((k, v) for k, v in command.parameters.items() if k != "app"))


def transcript_ledger(goal: str, resolver=None) -> tuple[LedgerRequirement, ...] | None:
    """A ledger derived entirely from the deterministic grammar, or ``None``."""

    clauses = _clauses(goal)
    derived = _derive(clauses, _names_app(resolver))
    if any(command is None for command in derived):
        return None
    folded = _fold(goal)
    ledger = []
    cursor = 0
    for index, (clause, command) in enumerate(zip(clauses, derived, strict=True)):
        start = folded.find(clause, cursor)
        start = cursor if start < 0 else start
        cursor = start + len(clause)
        app = command.parameters.get("app")
        targets = mentioned_targets(resolver, str(app)) if app else ()
        ledger.append(
            LedgerRequirement(
                index=index,
                span=clause,
                start=start,
                operation=command.operation,
                target=str(app) if app else None,
                app_ids=tuple(t.app_id for t in targets[:1]),
                app_names=tuple(t.display_name for t in targets[:1]),
                source="transcript",
                parameters=_derived_parameters(command),
            )
        )
    connectors = _connectors(goal, _locate_clauses(goal, clauses))
    words = set().union(*connectors) if connectors else set()
    if words & _ALTERNATIVE_CONNECTORS:
        # "Open Notepad or Calculator" asks for one of them, never both: no
        # deterministic ledger; the planner (or a clarification) decides.
        return None
    for index, gap in enumerate(connectors or ()):
        following = _tokens(clauses[index + 1])[:1]
        if gap & _RELATIVE_CONNECTORS and not set(following) & _REFERENCE_TOKENS:
            # "Open Paint after closing Notepad" inverts the spoken order: not
            # derivable here ("after that ..." stays sequential).
            return None
    # Order: the user's explicit sequencing ("then", "phir", "after that",
    # "before") is always kept, even across different applications. Without it,
    # requirements on pairwise-distinct named targets reach the same end state in
    # any order ("close Calculator and Notepad"); anything sharing a target or
    # acting on an unnamed device ("set the volume ... and mute it") keeps the
    # spoken order. An unlocatable clause also keeps the spoken order.
    sequenced = connectors is None or bool(
        words & (_SEQUENCE_CONNECTORS | _RELATIVE_CONNECTORS)
    )
    targets = [
        item.app_ids or ((item.target,) if item.target else ()) for item in ledger
    ]
    independent = (
        len(ledger) > 1
        and not sequenced
        and all(targets)
        and len({key for group in targets for key in group})
        == sum(len(group) for group in targets)
    )
    if independent:
        ledger = [replace(item, order_free=True) for item in ledger]
    return tuple(ledger)


# ---------------------------------------------------------------- the ledger


def build_ledger(
    goal: str,
    raw: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    candidate_operations: frozenset[str] | set[str],
    resolver=None,
) -> tuple[LedgerRequirement, ...]:
    """Validate the planner's requirement ledger against the transcript."""

    if not raw:
        raise LedgerError("missing", "no requirements were given")
    if len(raw) > MAX_REQUIREMENTS:
        raise LedgerError("too_many", "too many requirements")
    norm_goal = _norm(goal)
    fold_goal = norm_goal.lower()
    located = []
    for item in raw:
        span = _norm(item.get("span"))
        if not span:
            raise LedgerError("empty_span")
        start = fold_goal.find(span.lower())
        if start < 0:
            raise LedgerError("span_not_verbatim", "a span is not in the USER goal")
        located.append((start, span, item))
    located.sort(key=lambda entry: entry[0])
    previous_end = -1
    ledger: list[LedgerRequirement] = []
    for index, (start, span, item) in enumerate(located):
        try:
            requirement = _validated_requirement(
                index,
                start,
                span,
                item,
                previous_end,
                norm_goal,
                candidate_operations,
                resolver,
            )
        except LedgerError as exc:
            exc.index = index
            raise
        previous_end = start + len(span)
        ledger.append(requirement)
    return _cross_check(goal, tuple(ledger), resolver)


def _validated_requirement(
    index, start, span, item, previous_end, norm_goal, candidate_operations, resolver
) -> LedgerRequirement:
    from jarvis.hands.keys import KeyChordError, canonical_keys, parse_chords, spoken_in

    if start < previous_end:
        raise LedgerError("overlapping_spans")
    operation = str(item.get("operation") or "").strip()
    if operation not in candidate_operations:
        raise LedgerError("unknown_operation")
    target = _norm(item.get("target")) or None
    if target is not None and target.lower() not in span.lower():
        raise LedgerError("target_not_in_span")
    text = _norm(item.get("text")) or None
    if text is not None and text not in norm_goal[start : start + len(span)]:
        # Literals are exact: case and punctuation as spoken/transcribed.
        raise LedgerError("text_not_verbatim")
    keys: tuple[str, ...] = ()
    if item.get("keys"):
        try:
            keys = tuple(canonical_keys(item.get("keys")).split())
        except KeyChordError as exc:
            raise LedgerError("invalid_keys", str(exc)) from exc
        for chord in parse_chords(" ".join(keys)):
            if not spoken_in(chord, span):
                raise LedgerError("keys_not_named")
    app_ids: tuple[str, ...] = ()
    app_names: tuple[str, ...] = ()
    if target is not None:
        targets = mentioned_targets(resolver, target)
        if len(targets) > 1:
            raise LedgerError("ambiguous_target")
        app_ids = tuple(t.app_id for t in targets)
        app_names = tuple(t.display_name for t in targets)
    return LedgerRequirement(
        index=index,
        span=span,
        start=start,
        operation=operation,
        target=target,
        text=text,
        keys=keys,
        order_free=bool(item.get("order_free", False)),
        kind="read" if item.get("kind") == "read" else "change",
        app_ids=app_ids,
        app_names=app_names,
    )


def _span_token_indexes(goal: str, requirement: LedgerRequirement) -> set[int]:
    end = requirement.start + len(requirement.span)
    return {
        index
        for index, (_token, start, stop) in enumerate(_goal_tokens(goal))
        if start >= requirement.start and stop <= end
    }


def _claims(
    goal: str,
    clause: str,
    location: tuple[int, int] | None,
    requirements: tuple[LedgerRequirement, ...] | list[LedgerRequirement],
) -> bool:
    """Whether these requirements' spans positionally contain the clause.

    Coverage is by POSITION in the transcript, never by shared words: a span
    claims a clause when it contains most of that clause's content tokens.
    "Open Notepad" does not cover "type hello in Notepad" because both mention
    Notepad.
    """

    from jarvis.voice.hands_proposals import _FILLERS

    if location is None:
        # Not locatable after normalisation: require every content word.
        words = {t for t in _tokens(clause) if t not in _FILLERS} or set(
            _tokens(clause)
        )
        spans = set().union(*(set(_tokens(r.span)) for r in requirements))
        return bool(words) and words <= spans
    tokens = _goal_tokens(goal)
    indexes = [i for i in range(*location) if tokens[i][0] not in _FILLERS] or list(
        range(*location)
    )
    inside = set().union(*(_span_token_indexes(goal, r) for r in requirements))
    return 2 * sum(i in inside for i in indexes) > len(indexes)


def _cross_check(
    goal: str, ledger: tuple[LedgerRequirement, ...], resolver
) -> tuple[LedgerRequirement, ...]:
    """Every clause covered; every derivable part agrees (and lends its derived
    parameters to the agreeing planner requirement)."""

    from dataclasses import replace

    enriched = list(ledger)
    clauses = _clauses(goal)
    located = _locate_clauses(goal, clauses)
    for position, (clause, location) in enumerate(zip(clauses, located, strict=True)):
        if _tokens(clause) and not _claims(goal, clause, location, ledger):
            raise LedgerError(
                "uncovered_part",
                "a requested part of the goal has no requirement",
                index=position,
            )
    for position, (clause, location, command) in enumerate(
        zip(clauses, located, _derive(clauses, _names_app(resolver)), strict=True)
    ):
        if command is None:
            continue
        app = command.parameters.get("app")
        app_ids = (
            {t.app_id for t in mentioned_targets(resolver, str(app))} if app else set()
        )
        agreeing = [
            r
            for r in ledger
            if r.operation == command.operation
            and _claims(goal, clause, location, (r,))
            and (
                app is None
                or (app_ids and set(r.app_ids) & app_ids)
                or _fold(r.target) == _fold(app)
            )
        ]
        if not agreeing:
            raise LedgerError(
                "contradicts_transcript",
                "a deterministically understood part is missing or different",
                index=position,
            )
        parameters = _derived_parameters(command)
        if parameters:
            chosen = agreeing[0]
            if chosen.parameters and chosen.parameters != parameters:
                raise LedgerError("contradicts_transcript", index=position)
            enriched[chosen.index] = replace(chosen, parameters=parameters)
    return tuple(enriched)


# ------------------------------------------------------------- effect evidence


def _step_record_ok(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    payload = record.get("payload")
    if isinstance(payload, dict):
        code = payload.get("exit_code")
        if isinstance(code, int) and code != 0:
            return False
    return True


def _executed_plan_steps(step: ExecutedStep) -> list[tuple[int, dict[str, Any], dict]]:
    """(index, planned step, executor record) for steps the executor reports run."""

    plan = step.action.parameters.get("plan")
    records = step.result.data.get("steps")
    if not isinstance(plan, list) or not isinstance(records, list):
        return []
    by_index = {
        record.get("index"): record for record in records if isinstance(record, dict)
    }
    out = []
    for index, planned in enumerate(plan, start=1):
        record = by_index.get(index)
        if (
            isinstance(planned, dict)
            and record is not None
            and record.get("action") == planned.get("action")
            and _step_record_ok(record)
        ):
            out.append((index, planned, record))
    return out


def _identity(step: ExecutedStep) -> tuple[set[str], set[str]]:
    ids = {
        str(item["app_id"])
        for item in getattr(step.action, "entity_trace", ())
        if isinstance(item, dict) and item.get("app_id")
    }
    app = step.action.parameters.get("app")
    names = {_fold(app)} if isinstance(app, str) else set()
    return ids, names


def _target_matches(requirement: LedgerRequirement, step: ExecutedStep) -> bool:
    if requirement.target is None:
        return True
    ids, names = _identity(step)
    if requirement.app_ids:
        return bool(set(requirement.app_ids) & ids) or bool(
            {_fold(name) for name in requirement.app_names} & names
        )
    wanted = set(_tokens(requirement.target))
    values = [
        value
        for key, value in step.action.parameters.items()
        if isinstance(value, str) and key not in {"text", "task"}
    ]
    if not values:
        # A system-wide action (volume, media) names no app or window: a
        # described target ("volume") has nothing to match or contradict.
        # Owner run 23 Dec 2026: a verified volume change was refused here.
        return True
    return any(wanted <= set(_tokens(value)) for value in values)


def _parameters_agree(requirement: LedgerRequirement, step: ExecutedStep) -> bool:
    from jarvis.voice.hands_canonical_commands import CanonicalCommand, command_agrees

    actual = {k: v for k, v in step.action.parameters.items() if k != "app"}
    return command_agrees(
        CanonicalCommand(
            kind="action",
            operation=requirement.operation,
            parameters=dict(requirement.parameters),
        ),
        step.action.operation,
        actual,
    )


_SELECTING_STEPS = frozenset({"focus", "click", "invoke", "set_value", "send_text"})


def _effect_control(plan: list[Any], index: int) -> str | None:
    """The control a plan step changed (1-based index), if it is known.

    A step with its own selector acts on it. Text or keys without a selector go
    to the control focused by the most recent earlier step that named one;
    otherwise the control is unknown.
    """

    if not 1 <= index <= len(plan) or not isinstance(plan[index - 1], dict):
        return None
    own = plan[index - 1]
    if isinstance(own.get("selector"), str) and own["selector"]:
        return own["selector"]
    if own.get("action") not in {"send_text", "press_keys"}:
        return None
    for planned in reversed(plan[: index - 1]):
        if not isinstance(planned, dict):
            return None
        selector = planned.get("selector")
        if (
            planned.get("action") in _SELECTING_STEPS
            and isinstance(selector, str)
            and selector
        ):
            return selector
    return None


def _verified_by_check(
    step: ExecutedStep,
    executed: list[tuple[int, dict[str, Any], dict]],
    after: int,
    requirement: LedgerRequirement,
) -> bool:
    """A later, passed ``verify_value`` that checks THIS effect.

    It must read the control the effect changed (when that control is known)
    and expect the requirement's own literal; without a literal, the expected
    value must be stated in the requirement's own span and not merely name the
    target. A check of some other control or state never proves the effect.
    """

    plan = step.action.parameters.get("plan") or []
    control = _effect_control(plan, after)
    literal = requirement.text
    for index, planned, record in executed:
        if index <= after or planned.get("action") != "verify_value":
            continue
        if record.get("verified") is not True:
            continue
        if control is not None and planned.get("selector") != control:
            continue
        expected = _norm(planned.get("expected"))
        if literal is not None:
            if expected == literal:
                return True
            continue
        if control is None or not expected:
            # Without a literal, an unknown control cannot be bound to the effect.
            continue
        if expected.lower() not in requirement.span.lower():
            continue
        if requirement.target is not None and _fold(expected) == _fold(
            requirement.target
        ):
            continue
        return True
    return False


def _candidate_positions(
    requirement: LedgerRequirement,
    order: int,
    step: ExecutedStep,
) -> list[tuple[tuple[int, int], str]]:
    """Positions in the execution at which this step fulfils the requirement."""

    operation = step.action.operation
    if not step.result.ok or not _target_matches(requirement, step):
        return []
    if operation == _VISUAL_TASK and requirement.operation in {_UI_PLAN, _VISUAL_TASK}:
        task = _norm(step.action.parameters.get("task"))
        if requirement.text is not None and requirement.text not in task:
            return []
        level = (
            "verified"
            if step.result.data.get("verification_passed") is True
            else "performed"
        )
        return [((order, 0), level)]
    if operation != requirement.operation:
        return []
    if operation != _UI_PLAN:
        if requirement.parameters and not _parameters_agree(requirement, step):
            return []
        if requirement.text is not None and not any(
            isinstance(value, str) and _norm(value) == requirement.text
            for value in step.action.parameters.values()
        ):
            return []
        verification = step.result.data.get("verification_passed")
        if verification is True or (verification is None and step.read_only):
            return [((order, 0), "verified")]
        return [((order, 0), "performed")]

    executed = _executed_plan_steps(step)
    if requirement.text is not None:
        return [
            (
                (order, index * 100),
                "verified"
                if _verified_by_check(step, executed, index, requirement)
                else "performed",
            )
            for index, planned, _record in executed
            if planned.get("action") in _TEXT_STEPS
            and _norm(planned.get("text")) == requirement.text
        ]
    if requirement.keys:
        # One position per chord: "ctrl+a delete" in one step fulfils two
        # ordered requirements, never one requirement twice.
        pressed = [
            (index * 100 + offset, chord)
            for index, planned, _record in executed
            if planned.get("action") == "press_keys"
            for offset, chord in enumerate(str(planned.get("keys", "")).split())
        ]
        wanted = list(requirement.keys)
        found = []
        for start in range(len(pressed)):
            if pressed[start][1] != wanted[0]:
                continue
            matched = []
            cursor = start
            for chord in wanted:
                while cursor < len(pressed) and pressed[cursor][1] != chord:
                    cursor += 1
                if cursor == len(pressed):
                    break
                matched.append(pressed[cursor][0])
                cursor += 1
            if len(matched) == len(wanted):
                found.append(
                    (
                        (order, matched[0]),
                        "verified"
                        if _verified_by_check(
                            step, executed, matched[-1] // 100, requirement
                        )
                        else "performed",
                    )
                )
        return found
    # A UI effect without literal or keys: each executed mutating step is a
    # distinct candidate position; reads alone never fulfil a mutation.
    if requirement.kind == "read":
        return _read_only_plan(step, executed, order)
    return [
        (
            (order, index * 100),
            "verified"
            if _verified_by_check(step, executed, index, requirement)
            else "performed",
        )
        for index, planned, _record in executed
        if planned.get("action") in _UI_EFFECT_STEPS
    ]


def _read_only_plan(step, executed, order) -> list[tuple[tuple[int, int], str]]:
    """A fully executed, purely observational plan answers a read request."""

    plan = step.action.parameters.get("plan") or []
    if (
        executed
        and len(executed) == len(plan)
        and all(
            planned.get("action") in {"inspect", "search", "get_value", "verify_value"}
            for _index, planned, _record in executed
        )
    ):
        return [((order, executed[-1][0] * 100), "verified")]
    return []


def assess(
    ledger: tuple[LedgerRequirement, ...] | None,
    executed: list[ExecutedStep],
) -> CompletionAssessment:
    if not ledger:
        return CompletionAssessment(complete=False, verified=False, has_ledger=False)
    used: set[tuple[int, int]] = set()
    previous: tuple[int, int] = (-1, -1)
    unsatisfied: list[LedgerRequirement] = []
    unverified: list[LedgerRequirement] = []
    for requirement in sorted(ledger, key=lambda item: item.start):
        best = None
        for order, step in enumerate(executed):
            for position, level in _candidate_positions(requirement, order, step):
                if position in used:
                    continue
                if not requirement.order_free and position <= previous:
                    continue
                if best is None or (level == "verified" and best[1] != "verified"):
                    best = (position, level)
                if level == "verified":
                    break
            if best is not None and best[1] == "verified":
                break
        if best is None:
            unsatisfied.append(requirement)
            continue
        used.add(best[0])
        if not requirement.order_free:
            previous = best[0]
        if best[1] != "verified":
            unverified.append(requirement)
    unaddressed = tuple(
        dict.fromkeys(
            name for requirement in unsatisfied for name in requirement.app_names
        )
    )
    return CompletionAssessment(
        complete=not unsatisfied,
        verified=not unsatisfied and not unverified,
        has_ledger=True,
        unsatisfied_parts=tuple(r.span for r in unsatisfied),
        unverified_parts=tuple(r.span for r in unverified),
        unaddressed_targets=unaddressed,
        requirement_count=len(ledger),
    )


def ledger_summary(
    ledger: tuple[LedgerRequirement, ...] | None,
) -> list[dict[str, Any]]:
    """Content-light view for logs/reports (operations and flags, no literals)."""

    return [
        {
            "operation": r.operation,
            "has_target": r.target is not None,
            "has_text": r.text is not None,
            "keys": list(r.keys),
            "order_free": r.order_free,
            "source": r.source,
        }
        for r in ledger or ()
    ]


__all__ = [
    "CompletionAssessment",
    "ExecutedStep",
    "LedgerError",
    "LedgerRequirement",
    "assess",
    "build_ledger",
    "ledger_summary",
    "mentioned_targets",
    "transcript_ledger",
]
