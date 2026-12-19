"""Admission of structured action proposals from the realtime conversation model.

Gemini Live already understands the utterance (and the conversation) before it
calls ``use_computer``. Asking a second model to route and plan the same single
action costs two more cloud calls, and on the free tier those calls were the
only failures in the 12 Dec acceptance run (7x HTTP 429, 2x client timeout).

A proposal is UNTRUSTED. Since the 13 Dec stability release it is admitted only
when it is INDEPENDENTLY CORROBORATED; a model's choice of operation is never
accepted on its own (an evidence quote such as "Mute" is equally consistent with
``unmute_master_volume``):

1. Transcript level: no negation, no condition ("if", "agar", "jab", ...), no
   question. Those requests go to the planner (or a clarification).
2. Clause binding: the utterance is split into request clauses; there must be
   exactly one proposal per clause, IN THE SPOKEN ORDER, and proposal ``i``'s
   evidence must quote clause ``i`` only. One action can never cover two clauses
   and actions cannot be reordered.
3. Corroboration (:func:`corroborate`): the deterministic canonical command
   grammar (``hands_canonical_commands``) must derive the SAME operation and the
   SAME parameter values from that clause alone - after substituting the verified
   context target for a reference word ("close it", "बंद कर दो", "usko 40%").
   Values therefore come from the user's current words for that clause; an older
   value from the execution context or from another clause cannot satisfy it.
4. Parameters are then typed and grounded again by the existing normaliser
   against the bound clause (plus only the verified target identity), and
   Authority, a fresh single-use permit, executor re-resolution and verified
   postconditions apply unchanged at execution.

Anything that cannot be corroborated is not executed from the proposal: the
request falls back to the existing planner path (generic AI planning) before any
side effect. The fast path is therefore restricted to clauses the deterministic
grammar can verify; that restriction is deliberate (13 Dec brief, finding A).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from jarvis.hands.multilingual import romanize
from jarvis.voice.hands_canonical_commands import (
    _CONJUNCTIONS,
    _LEADING_FILLERS,
    _NEGATIONS,
    _REFERENCE_TARGETS,
    _TRAILING_PARTICLES,
    WAKE_VOCATIVES,
    _clauses,
    _normalise,
    _strip_prefix,
    command_agrees,
    parse_canonical_command,
)

MAX_ACTIONS = 4
# A condition makes the action depend on state the proposal does not check.
_CONDITIONS = frozenset(
    {
        "if",
        "unless",
        "when",
        "whenever",
        "until",
        "agar",
        "agr",
        "jab",
        "jabki",
        "अगर",
        "जब",
        "यदि",
        "yadi",
    }
)
# Words that make the spoken order differ from the execution order, or that
# offer alternatives instead of asking for every action ("open X or Y",
# "open Paint after closing Notepad", "uske baad", "pehle"). Planned instead.
_ORDER_OR_CHOICE = frozenset(
    {
        "or",
        "ya",
        "या",
        "either",
        "after",
        "before",
        "baad",
        "बाद",
        "pehle",
        "pahle",
        "पहले",
        "jab",
        "until",
        "once",
    }
)
# "phir se" / "फिर से" means "again", not the conjunction "then".
_AGAIN_PAIRS = frozenset({("phir", "se"), ("fir", "se"), ("फिर", "से")})
# Aspect words that do not change WHICH action is meant ("now", "again", "also").
_ASPECT_LEADING = frozenset(
    {"ab", "abhi", "अब", "अभी", "now", "dobara", "दोबारा", "wapas", "वापस", "again"}
)
_ASPECT_TRAILING = frozenset(
    {"again", "dobara", "दोबारा", "wapas", "वापस", "bhi", "भी", "abhi", "अभी", "too"}
)
# The noun the canonical grammar uses for a level operation's implicit target.
_LEVEL_TARGET = {
    "set_master_volume": "volume",
    "set_display_brightness": "brightness",
}
REFERENCES = frozenset({"none", "previous_target", "previous_action"})
_FILLERS = (
    _LEADING_FILLERS
    | _TRAILING_PARTICLES
    | WAKE_VOCATIVES
    | {
        "the",
        "my",
        "a",
        "to",
        "%",
        "percent",
        "pratishat",
        "प्रतिशत",
        "theek",
        "thik",
        "hai",
        "है",
        "ठीक",
    }
)


@dataclass(frozen=True, slots=True)
class Proposal:
    operation: str
    parameters: dict[str, Any]
    evidence: str
    reference: str = "none"
    # Position in the model's tool call and the parameter names it used
    # (diagnostics only; never user content).
    index: int = 0
    received_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Admission:
    admitted: tuple[Proposal, ...] = ()
    reason: str = ""
    clauses: tuple[str, ...] = field(default_factory=tuple)
    # Content-free rejection category for diagnostics.
    category: str = ""
    index: int | None = None
    # The utterance is a question: only read-only actions may be admitted.
    question: bool = False

    @property
    def ok(self) -> bool:
        return bool(self.admitted) and not self.reason


@dataclass(frozen=True, slots=True)
class Corroboration:
    """Why the deterministic grammar did or did not derive the proposed action."""

    ok: bool
    category: str  # agreed | no_parse | operation_mismatch | parameter_mismatch
    derived_operation: str = ""
    derived_keys: tuple[str, ...] = ()


def _numeric_field(annotation: Any) -> bool:
    text = str(annotation)
    return any(name in text for name in ("int", "float"))


def canonical_parameters(operation: str, parameters: dict[str, Any]) -> dict[str, Any]:
    """Provider parameter names and value representations -> the typed contract.

    Gemini Live writes ``{"app_name": "Notepad"}`` and sometimes ``"30"`` or
    ``"30%"`` for a number. Corroboration compares against the contract
    (``{"app": ...}``, ``30.0``), so canonicalization must happen BEFORE it
    (13 Dec Windows run: ``open_app`` was rejected at step 1 because the alias was
    only resolved later, in normalisation). Uses the operation's own typed
    parameter model; unknown or conflicting names raise ``ValueError``.
    Pronoun targets ("it") pass through for context resolution.
    """

    from jarvis.hands.contracts import parameter_model_for
    from jarvis.voice.hands_fast_path import canonicalize_fast_parameters

    canonical = canonicalize_fast_parameters(operation, dict(parameters))
    model = parameter_model_for(operation)
    fields = model.model_fields
    unknown = sorted(set(canonical) - set(fields))
    if unknown:
        raise ValueError("unknown parameter names: " + ",".join(unknown))
    for name, value in list(canonical.items()):
        if (
            isinstance(value, str)
            and _numeric_field(fields[name].annotation)
            and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*%?\s*", value)
        ):
            canonical[name] = float(value.strip().rstrip("%").strip())
    return {key: value for key, value in canonical.items() if value not in (None, "")}


def expected_keys(operation: str) -> tuple[str, ...]:
    from jarvis.hands.contracts import parameter_model_for

    try:
        return tuple(sorted(parameter_model_for(operation).model_fields))
    except Exception:  # noqa: BLE001 - diagnostics only
        return ()


def _tokens(text: str) -> list[str]:
    """Script-insensitive comparison tokens (Devanagari and Latin both romanized)."""

    return romanize(_normalise(text).replace(",", " ")).split()


def _contains(haystack: list[str], needle: list[str]) -> bool:
    if not needle or len(needle) > len(haystack):
        return False
    return any(
        haystack[index : index + len(needle)] == needle
        for index in range(len(haystack) - len(needle) + 1)
    )


def request_clauses(text: str) -> tuple[str, ...]:
    """Clauses of one utterance split at sentence ends and conjunctions."""

    out: list[str] = []
    for clause in _clauses(_normalise(text)):
        current: list[str] = []
        for index, token in enumerate(clause):
            following = clause[index + 1] if index + 1 < len(clause) else ""
            if (token, following) in _AGAIN_PAIRS:
                current.append(token)
                continue
            if token in _CONJUNCTIONS:
                if current:
                    out.append(" ".join(current))
                current = []
            else:
                current.append(token)
        if current:
            out.append(" ".join(current))
    # A clause that is only a filler or the assistant's name carries no request.
    return tuple(
        clause
        for clause in out
        if any(token not in _FILLERS for token in clause.split())
    )


def parse_proposals(
    *,
    operation_hint: str,
    parameters_json: str,
    evidence: str,
    reference: str,
    actions_json: str,
) -> list[Proposal] | str:
    """Proposals from the tool arguments, or a content-free rejection reason."""

    if actions_json and actions_json.strip() not in {"", "[]"}:
        try:
            raw = json.loads(actions_json)
        except json.JSONDecodeError:
            return "actions_json is not valid JSON"
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ACTIONS:
            return f"actions_json must list 1-{MAX_ACTIONS} actions"
        proposals = []
        for item in raw:
            if not isinstance(item, dict):
                return "each action must be an object"
            params = item.get("parameters", {})
            if isinstance(params, str):
                try:
                    params = json.loads(params or "{}")
                except json.JSONDecodeError:
                    return "action parameters are not valid JSON"
            if not isinstance(params, dict):
                return "action parameters must be an object"
            ref = str(item.get("reference", "none") or "none")
            if ref not in REFERENCES:
                return "unknown reference kind"
            proposals.append(
                Proposal(
                    operation=str(item.get("operation", "")).strip(),
                    parameters=params,
                    evidence=str(item.get("evidence", "") or "").strip(),
                    reference=ref,
                    index=len(proposals),
                    received_keys=tuple(sorted(str(key) for key in params)),
                )
            )
        return proposals
    operation = str(operation_hint or "").strip()
    if not operation or operation == "planner":
        return "no single-action proposal"
    try:
        params = json.loads(parameters_json or "{}")
    except json.JSONDecodeError:
        return "parameters_json is not valid JSON"
    if not isinstance(params, dict):
        return "parameters_json must be an object"
    ref = str(reference or "none")
    if ref not in REFERENCES:
        return "unknown reference kind"
    return [
        Proposal(
            operation,
            params,
            str(evidence or "").strip(),
            ref,
            index=0,
            received_keys=tuple(sorted(str(key) for key in params)),
        )
    ]


def _value_tokens(parameters: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for value in parameters.values():
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            out.add(f"{float(value):g}")
            out.add(str(value))
            continue
        out.update(_tokens(str(value)))
    return out


def evidence_category(evidence: str, transcript: str, clauses: tuple[str, ...]) -> str:
    """Diagnostics only: how the model's optional quote relates to the utterance."""

    tokens = _tokens(evidence)
    if not tokens:
        return "absent"
    hits = [i for i, clause in enumerate(clauses) if _contains(_tokens(clause), tokens)]
    if len(hits) == 1:
        return f"clause_{hits[0]}"
    if hits:
        return "several_clauses"
    if _contains(_tokens(transcript), tokens):
        return "spans_clauses"
    return "not_verbatim"


def admit(
    proposals: list[Proposal],
    transcript: str,
    *,
    proposable: frozenset[str],
) -> Admission:
    """Structural admission. Which clause each action belongs to, and whether it
    is the action the user asked for, is decided afterwards by corroborating it
    against the canonical transcript (:func:`bind`), NOT by the model's quote.

    The quote (``evidence``) is no longer required: the 13 Dec Windows run showed
    that real model quotes include fillers ("Okay."), conjunctions ("then close
    calculator"), other scripts and paraphrases ("30 percent"), so requiring them
    rejected valid requests while adding no safety that corroboration does not
    already give.
    """

    if not proposals:
        return Admission(reason="no proposal", category="no_proposal")
    if len(proposals) > MAX_ACTIONS:
        return Admission(reason="too many actions", category="too_many_actions")
    normalized = _normalise(transcript)
    words = normalized.split()
    if any(token in _NEGATIONS for token in words):
        return Admission(
            reason="negated request goes to the planner", category="negation"
        )
    if any(token in _CONDITIONS for token in words):
        return Admission(
            reason="conditional request goes to the planner", category="condition"
        )
    if len(proposals) > 1 and any(token in _ORDER_OR_CHOICE for token in words):
        return Admission(
            reason="ordering words or alternatives go to the planner",
            category="order_or_choice",
        )
    clauses = request_clauses(transcript)
    if not clauses:
        return Admission(reason="no request clause", category="no_clause")
    if len(proposals) != len(clauses):
        return Admission(
            reason="actions do not correspond one-to-one to clauses",
            category=f"count_mismatch:{len(proposals)}_actions_{len(clauses)}_clauses",
            clauses=clauses,
        )
    for proposal in proposals:
        if proposal.operation not in proposable:
            return Admission(
                reason=f"operation not proposable: {proposal.operation}",
                category="not_proposable",
                index=proposal.index,
                clauses=clauses,
            )
        if proposal.reference not in REFERENCES:
            return Admission(
                reason="unknown reference kind",
                category="bad_reference",
                index=proposal.index,
                clauses=clauses,
            )
    return Admission(
        admitted=tuple(proposals),
        clauses=clauses,
        question="?" in transcript,
    )


def bind(
    candidates: list[tuple[Any, dict[str, Any], str | None]],
    clauses: tuple[str, ...],
) -> tuple[list[int] | None, list[Corroboration]]:
    """Bind each clause, IN SPOKEN ORDER, to the proposal the grammar derives
    from it. ``candidates`` are ``(operation, parameters, target_text)``.

    Returns the proposal index for each clause (or ``None``) and, per clause,
    the best corroboration found (for diagnostics). The model's own ordering is
    irrelevant: execution follows the user's order. Two proposals can only
    corroborate the same clause if they are identical, so greedy matching is
    exact.
    """

    order: list[int] = []
    explanations: list[Corroboration] = []
    used: set[int] = set()
    previous: tuple[str, str, dict[str, Any]] | None = None
    if len(clauses) > 1:
        # "close BOTH calculator and notepad", "notepad dono": coordination
        # words only say that the clauses belong together.
        clauses = [_without_coordination(clause) for clause in clauses]
    for clause in clauses:
        found = None
        best: Corroboration | None = None
        for index, (operation, parameters, target_text) in enumerate(candidates):
            if index in used:
                continue
            result = explain_corroboration(
                operation, parameters, clause, target_text=target_text
            )
            if not result.ok and previous is not None and previous[0] == operation:
                # Coordinated ellipsis: "close calculator and notepad". A
                # clause that only names a target shares the verb of the
                # clause before it, for the same operation only.
                for elided in _with_shared_verb(clause, previous[1], previous[2]):
                    retry = explain_corroboration(
                        operation, parameters, elided, target_text=target_text
                    )
                    if retry.ok:
                        result = retry
                        break
            if result.ok:
                found = index
                best = result
                break
            if best is None or _RANK[result.category] > _RANK[best.category]:
                best = result
        explanations.append(best or Corroboration(False, "no_parse"))
        if found is None:
            return None, explanations
        used.add(found)
        order.append(found)
        previous = (candidates[found][0], clause, candidates[found][1])
    return order, explanations


_COORDINATION = frozenset({"both", "also", "dono", "donon", "दोनों", "दोनो"})


def _without_coordination(clause: str) -> str:
    tokens = [t for t in _normalise(clause).split() if t not in _COORDINATION]
    return " ".join(tokens) if tokens else clause


def _with_shared_verb(
    clause: str, previous_clause: str, previous_parameters: dict[str, Any]
) -> list[str]:
    """``clause`` completed with the previous clause's verb words.

    Only a short clause (at most three words) that is not itself a request is
    completed; the verb words are the previous clause minus its own target.
    """

    tokens = _normalise(clause).split()
    if not tokens or len(tokens) > 3:
        return []
    target = previous_parameters.get("app")
    if not isinstance(target, str) or not target.strip():
        return []
    target_tokens = set(_normalise(target).split())
    previous_tokens = _normalise(previous_clause).split()
    verb = [token for token in previous_tokens if token not in target_tokens]
    if not verb or len(verb) == len(previous_tokens):
        return []
    position = next(
        (i for i, token in enumerate(previous_tokens) if token in target_tokens), 0
    )
    before = [t for t in previous_tokens[:position] if t not in target_tokens]
    after = [t for t in previous_tokens[position:] if t not in target_tokens]
    return [" ".join(before + tokens + after)]


_RANK = {"no_parse": 0, "operation_mismatch": 1, "parameter_mismatch": 2, "agreed": 3}


def _strip_aspect(tokens: list[str]) -> list[str]:
    result = list(tokens)
    changed = True
    while changed and result:
        changed = False
        if tuple(result[:2]) in _AGAIN_PAIRS:
            result = result[2:]
            changed = True
        elif result and result[0] in _ASPECT_LEADING:
            result = result[1:]
            changed = True
    while result and result[-1] in _ASPECT_TRAILING:
        result = result[:-1]
    return result


def target_text_for(
    operation: str, parameters: dict[str, Any], reference: str
) -> str | None:
    """The verified target a reference stands for, as the grammar names it."""

    if reference == "none":
        return None
    app = parameters.get("app")
    if isinstance(app, str) and app.strip():
        return app.strip()
    if reference == "previous_action":
        return _LEVEL_TARGET.get(operation)
    return None


def _candidate_texts(clause: str, target_text: str | None) -> list[str]:
    # Leading fillers ("aap", "okay", "ab") are removed BEFORE a context target
    # is inserted, so "आप क्लोज कर दो" becomes "notepad क्लोज कर दो", not
    # "notepad आप क्लोज कर दो".
    tokens = _strip_aspect(_strip_prefix(_normalise(clause).split()))
    if not tokens:
        return []
    # The clause on its own first: an explicitly named target or value always
    # wins; the context target is only tried where the clause has none.
    candidates: list[str] = [" ".join(tokens)]
    if target_text:
        target = _normalise(target_text)
        replaced = [
            target if token in _REFERENCE_TARGETS else token for token in tokens
        ]
        if replaced != tokens:
            candidates.append(" ".join(replaced))
        else:
            # Verb-only follow-ups: "बंद कर दो" / "30% kar do" (target first,
            # Hindi word order) or "close" (target last, English word order).
            candidates.append(f"{target} {' '.join(tokens)}")
            candidates.append(f"{' '.join(tokens)} {target}")
    return candidates


def explain_corroboration(
    operation: str,
    parameters: dict[str, Any],
    clause: str,
    *,
    target_text: str | None = None,
) -> Corroboration:
    """Does the deterministic grammar derive exactly this action from the clause
    (with ``target_text`` standing in for a reference)? Explains why not."""

    best = Corroboration(False, "no_parse")
    for candidate in _candidate_texts(clause, target_text):
        command = parse_canonical_command(candidate)
        if command is None or command.kind != "action":
            continue
        derived = Corroboration(
            False,
            "operation_mismatch"
            if command.operation != operation
            else "parameter_mismatch",
            derived_operation=command.operation,
            derived_keys=tuple(sorted(command.parameters)),
        )
        if command_agrees(command, operation, parameters):
            return Corroboration(
                True, "agreed", command.operation, derived.derived_keys
            )
        if _RANK[derived.category] > _RANK[best.category]:
            best = derived
    return best


def corroborate(
    operation: str,
    parameters: dict[str, Any],
    clause: str,
    *,
    target_text: str | None = None,
) -> bool:
    """True only if the deterministic grammar derives exactly this action from
    the clause (with ``target_text`` standing in for a reference)."""

    return explain_corroboration(
        operation, parameters, clause, target_text=target_text
    ).ok
