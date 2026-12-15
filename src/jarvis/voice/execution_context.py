"""Verified execution context for generic follow-up resolution.

Every Hands action that ran AND verified is recorded with its operation, the
typed parameters it actually executed with, its verified entity identity (when
the executor reported one), the canonical USER utterance that caused it and when.
Follow-ups ("close it", "isko 40% kar do", "do that again", "open it again",
"move it to the other monitor") are resolved against this record, never against
the foreground window or unverified model claims.

Resolution rules (generic over operations and entity kinds):

* Entity fields are the typed parameters that name a resource the operation acts
  on (``app``, ``path``, ``repo``, ``display``). No per-command patterns.
* ``previous_target``: the proposed operation's missing or pronoun entity field is
  filled from verified entries whose same field is set AND whose resource state
  makes the operation applicable now (an app last verified closed cannot be
  "closed again"; one verified open cannot be "opened again"). Exactly one
  distinct candidate resolves; several -> clarification naming them; none ->
  clarification. Recency alone never chooses between several candidates.
* ``previous_action``: the most recent verified action (within a short window) is
  the base; the proposal must be the same operation, or the same domain, and its
  explicit parameters override the base's (a parameter modification such as
  "make it 40%"). Missing parameters come from the base ("do that again").
* Context is evidence for *which* target/parameters, never authorization:
  Authority, a fresh permit, executor re-resolution and postconditions still
  apply to every follow-up. Entries expire by utterance count and age.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

ENTITY_FIELDS: tuple[str, ...] = ("app", "path", "repo", "display")
PRONOUNS = frozenset(
    {
        "it",
        "this",
        "that",
        "this app",
        "that app",
        "the app",
        "this one",
        "that one",
        "same",
        "the same",
        "same one",
        "isko",
        "isse",
        "ise",
        "isey",
        "usko",
        "use",
        "usse",
        "yeh",
        "ye",
        "woh",
        "wo",
        "इसे",
        "इसको",
        "उसे",
        "उसको",
        "यह",
        "वह",
        "ये",
        "वो",
    }
)
# Operation -> lifecycle effect on an app target. Derived from the operation's
# declared semantics (open/close), not from phrasing.
_STATE_EFFECT = {"open_app": "open", "close_app": "closed"}
_REQUIRES_STATE = {"open_app": "closed"}  # every other app operation needs "open"
MAX_UTTERANCES = 4
MAX_AGE_S = 600.0
ACTION_WINDOW_UTTERANCES = 3

Reference = Literal["none", "previous_target", "previous_action"]


@dataclass(frozen=True, slots=True)
class ExecutedAction:
    operation: str
    parameters: dict[str, Any]
    ok: bool
    verified: bool
    identity: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ContextEntry:
    generation: int
    operation: str
    domain: str
    parameters: dict[str, Any]
    identity: dict[str, str]
    source_text: str
    at: float


@dataclass(frozen=True, slots=True)
class Resolution:
    kind: Literal["resolved", "clarify", "unsupported", "unchanged"]
    parameters: dict[str, Any] = field(default_factory=dict)
    identity: dict[str, str] = field(default_factory=dict)
    grounding_text: str = ""
    question: str = ""
    reason: str = ""


def is_pronoun(value: object) -> bool:
    text = " ".join(str(value or "").casefold().split())
    text = text.removeprefix("the ") if text not in PRONOUNS else text
    return text in PRONOUNS or text == ""


def entity_field(
    operation: str, parameters: dict[str, Any] | None = None
) -> str | None:
    """The typed parameter that names the resource ``operation`` acts on."""

    from jarvis.hands.contracts import parameter_model_for

    try:
        fields = parameter_model_for(operation).model_fields
    except Exception:  # noqa: BLE001 - unknown operation: no entity field
        return None
    for name in ENTITY_FIELDS:
        if name in fields:
            return name
    return None


class ExecutionContext:
    def __init__(self, clock=time.monotonic) -> None:
        self._entries: list[ContextEntry] = []
        self._clock = clock

    @property
    def entries(self) -> tuple[ContextEntry, ...]:
        return tuple(self._entries)

    def record(
        self,
        *,
        generation: int,
        source_text: str,
        actions: list[ExecutedAction],
        domain_of,
    ) -> None:
        for action in actions:
            if not (action.ok and action.verified):
                continue
            self._entries.append(
                ContextEntry(
                    generation=generation,
                    operation=action.operation,
                    domain=str(domain_of(action.operation) or ""),
                    parameters=dict(action.parameters),
                    identity=dict(action.identity),
                    source_text=str(source_text),
                    at=self._clock(),
                )
            )
        del self._entries[:-64]

    def _live(self, generation: int, utterances: int) -> list[ContextEntry]:
        now = self._clock()
        return [
            entry
            for entry in self._entries
            if 0 < generation - entry.generation <= utterances
            and now - entry.at <= MAX_AGE_S
        ]

    def _app_state(self, entries: list[ContextEntry], target: str) -> str | None:
        state = None
        for entry in entries:
            if entry.parameters.get("app") == target:
                state = _STATE_EFFECT.get(entry.operation, "open")
        return state

    def resolve(
        self,
        *,
        generation: int,
        operation: str,
        parameters: dict[str, Any],
        reference: Reference,
        domain_of,
    ) -> Resolution:
        field_name = entity_field(operation)
        value = parameters.get(field_name) if field_name is not None else None
        # A pronoun ("it", "usko") always refers back; a MISSING target only does
        # when the proposal says so (an optional field such as brightness'
        # ``display`` is simply absent, not a reference: 13 Dec audit).
        needs_target = field_name is not None and (
            (isinstance(value, str) and value.strip() != "" and is_pronoun(value))
            or (value in (None, "") and reference == "previous_target")
        )
        explicit = (
            field_name is not None
            and isinstance(parameters.get(field_name), str)
            and bool(str(parameters.get(field_name)).strip())
            and not needs_target
        )
        if reference == "previous_target" and explicit:
            # A target the user named explicitly always wins over context.
            return Resolution("unchanged", parameters=dict(parameters))
        if reference == "previous_action":
            return self._resolve_action(generation, operation, parameters, domain_of)
        if reference == "previous_target" or needs_target:
            if field_name is None:
                return Resolution("unsupported", reason="operation has no target field")
            return self._resolve_target(generation, operation, parameters, field_name)
        return Resolution("unchanged", parameters=dict(parameters))

    def _resolve_target(
        self,
        generation: int,
        operation: str,
        parameters: dict[str, Any],
        field_name: str,
    ) -> Resolution:
        """The pronoun's referent is the most recently acted-on entity of this
        kind; it resolves only if it is applicable now AND no other applicable
        entity of the same kind is in the recent context."""

        entries = self._live(generation, MAX_UTTERANCES)
        noun = "app" if field_name == "app" else field_name
        named = [
            entry
            for entry in entries
            if isinstance(entry.parameters.get(field_name), str)
            and entry.parameters.get(field_name)
            and not is_pronoun(entry.parameters.get(field_name))
        ]
        if not named:
            verb = operation.split("_", 1)[0]
            return Resolution(
                "clarify",
                question=f"Which {noun} would you like me to {verb}?",
                reason="no verified target in this conversation",
            )

        def applicable(name: str) -> bool:
            if field_name != "app":
                return True
            return self._app_state(entries, name) == _REQUIRES_STATE.get(
                operation, "open"
            )

        salient = named[-1]
        target = salient.parameters[field_name]
        others = sorted(
            {
                entry.parameters[field_name]
                for entry in named
                if entry.parameters[field_name] != target
                and applicable(entry.parameters[field_name])
            }
        )
        if not applicable(target):
            choices = others[:3]
            question = (
                f"Which {noun} do you mean: {' or '.join(choices)}?"
                if choices
                else f"Which {noun} do you mean?"
            )
            return Resolution(
                "clarify",
                question=question,
                reason="the most recent target is not applicable to this action",
            )
        if others:
            return Resolution(
                "clarify",
                question=f"Which {noun} do you mean: {' or '.join([target, *others][:3])}?",
                reason="several verified targets could be meant",
            )
        resolved = dict(parameters)
        resolved[field_name] = target
        return Resolution(
            "resolved",
            parameters=resolved,
            identity=dict(salient.identity),
            # Provenance: only the verified target identity is carried forward,
            # never the earlier utterance (its other values are obsolete).
            grounding_text=str(target),
        )

    def _resolve_action(
        self,
        generation: int,
        operation: str,
        parameters: dict[str, Any],
        domain_of,
    ) -> Resolution:
        entries = self._live(generation, ACTION_WINDOW_UTTERANCES)
        if not entries:
            return Resolution(
                "clarify",
                question="Which action should I repeat or change?",
                reason="no recent verified action",
            )
        base = entries[-1]
        if operation != base.operation:
            # "Change/repeat the previous action" keeps its operation; a different
            # operation is a new request and is planned, not inherited.
            return Resolution(
                "unsupported",
                reason="proposal does not continue the previous verified action",
            )
        merged = dict(base.parameters)
        field_name = entity_field(operation)
        if field_name and field_name in base.parameters and field_name not in merged:
            merged[field_name] = base.parameters[field_name]
        for key, value in parameters.items():
            if value is None or (key == field_name and is_pronoun(value)):
                continue
            merged[key] = value
        target = merged.get(field_name) if field_name else None
        return Resolution(
            "resolved",
            parameters=merged,
            identity=dict(base.identity),
            grounding_text=str(target) if isinstance(target, str) else "",
        )
