"""Admission of structured action proposals from the realtime conversation model.

Gemini Live already understands the utterance (and the conversation) before it
calls ``use_computer``. Asking a second model to route and plan the same single
action costs two more cloud calls, and on the free tier those calls were the
only failures in the 12 Dec acceptance run (7x HTTP 429, 2x client timeout) while
every locally admitted action succeeded.

A proposal is UNTRUSTED. It is admitted only through the same independent checks
the cloud planner's output already goes through, plus evidence checks the
planner's output never had:

1. The operation is a registered single-action capability with a typed contract.
2. The proposal quotes ``evidence``: the user's own words for the action. The
   quote must occur in the accepted canonical USER transcript (script- and
   punctuation-insensitive) and must contain at least one word that is not just
   a parameter value, a filler or the assistant's name - it has to point at the
   requested action, not only at a target.
3. The request has one clause per proposed action: a single-clause utterance admits
   exactly one action; a multi-clause utterance must have every clause covered by
   some action's evidence (otherwise part of the request would silently be
   dropped) and at most four actions.
4. Parameters are typed, then grounded by the existing normaliser (numbers,
   materials, app entity resolution) against the transcript, or - for
   ``previous_target``/``previous_action`` references - against the verified
   execution context, whose values are grounded in the utterance that produced
   them.
5. Authority, a fresh single-use permit, executor re-resolution and verified
   postconditions apply unchanged at execution.

Wrong-operation risk is the same class as the cloud planner choosing a wrong
operation (both are model choices); the evidence and clause checks reduce it, the
Authority/permit/postcondition layer bounds it, and anything inadmissible falls
back to the planner (or a clarification) before any execution.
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
    _TRAILING_PARTICLES,
    WAKE_VOCATIVES,
    _clauses,
    _normalise,
)

MAX_ACTIONS = 4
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
        for token in clause:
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
    """Structural admission (steps 1-3). Grounding and Authority happen later."""

    if not proposals:
        return Admission(reason="no proposal")
    if len(proposals) > MAX_ACTIONS:
        return Admission(reason="too many actions")
    transcript_tokens = _tokens(transcript)
    if any(token in _NEGATIONS for token in _normalise(transcript).split()):
        return Admission(reason="negated request goes to the planner")
    clauses = request_clauses(transcript)
    if not clauses:
        return Admission(reason="no request clause")
    if len(clauses) == 1 and len(proposals) != 1:
        return Admission(reason="one request clause but several actions")
    if len(proposals) > len(clauses):
        return Admission(reason="more actions than request clauses")
    covered: set[int] = set()
    for proposal in proposals:
        if proposal.operation not in proposable:
            return Admission(reason=f"operation not proposable: {proposal.operation}")
        if proposal.reference not in REFERENCES:
            return Admission(reason="unknown reference kind")
        evidence = _tokens(proposal.evidence)
        if not evidence or not _contains(transcript_tokens, evidence):
            return Admission(reason="evidence is not a quote of the user's words")
        action_words = [
            token
            for token in evidence
            if token not in _value_tokens(proposal.parameters)
            and token not in {_tokens(word)[0] for word in _FILLERS if _tokens(word)}
            and not re.fullmatch(r"\d+(?:\.\d+)?", token)
        ]
        if not action_words:
            return Admission(reason="evidence names no action")
        hit = [
            index
            for index, clause in enumerate(clauses)
            if _contains(_tokens(clause), evidence)
            or _contains(evidence, _tokens(clause))
        ]
        if not hit:
            return Admission(reason="evidence spans several clauses")
        covered.update(hit)
    if len(covered) != len(clauses):
        return Admission(reason="part of the request is not covered by any action")
    return Admission(admitted=tuple(proposals), clauses=clauses)
