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


@dataclass(frozen=True, slots=True)
class Admission:
    admitted: tuple[Proposal, ...] = ()
    reason: str = ""
    clauses: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return bool(self.admitted) and not self.reason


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
                    evidence=str(item.get("evidence", "")).strip(),
                    reference=ref,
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
    return [Proposal(operation, params, str(evidence or "").strip(), ref)]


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


def admit(
    proposals: list[Proposal],
    transcript: str,
    *,
    proposable: frozenset[str],
) -> Admission:
    """Structural admission (steps 1-2). Corroboration needs the context target
    and is done per proposal by :func:`corroborate` after context resolution."""

    if not proposals:
        return Admission(reason="no proposal")
    if len(proposals) > MAX_ACTIONS:
        return Admission(reason="too many actions")
    normalized = _normalise(transcript)
    words = normalized.split()
    if any(token in _NEGATIONS for token in words):
        return Admission(reason="negated request goes to the planner")
    if any(token in _CONDITIONS for token in words):
        return Admission(reason="conditional request goes to the planner")
    if "?" in transcript:
        return Admission(reason="a question is not an instruction")
    clauses = request_clauses(transcript)
    if not clauses:
        return Admission(reason="no request clause")
    if len(proposals) != len(clauses):
        return Admission(reason="actions do not correspond one-to-one to clauses")
    for index, proposal in enumerate(proposals):
        if proposal.operation not in proposable:
            return Admission(reason=f"operation not proposable: {proposal.operation}")
        if proposal.reference not in REFERENCES:
            return Admission(reason="unknown reference kind")
        evidence = _tokens(proposal.evidence)
        if not evidence or not _contains(_tokens(transcript), evidence):
            return Admission(reason="evidence is not a quote of the user's words")
        if not _contains(_tokens(clauses[index]), evidence):
            return Admission(
                reason="evidence does not quote the clause at the action's position"
            )
    return Admission(admitted=tuple(proposals), clauses=clauses)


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


def corroborate(
    operation: str,
    parameters: dict[str, Any],
    clause: str,
    *,
    target_text: str | None = None,
) -> bool:
    """True only if the deterministic grammar derives exactly this action from
    the clause (with ``target_text`` standing in for a reference)."""

    tokens = _strip_aspect(_normalise(clause).split())
    if not tokens:
        return False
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
    return any(
        command_agrees(parse_canonical_command(candidate), operation, parameters)
        for candidate in candidates
    )
