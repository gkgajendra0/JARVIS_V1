"""Whole-goal completion verification for voice Hands goals.

One verified operation - or several - is never, by itself, proof that the user's
request is done. The canonical transcript is split into requested parts (clauses)
and each part becomes a requirement that must be satisfied by a verified action:

* exact requirement: the deterministic grammar derives the part's operation and
  parameters (including coordinated ellipsis such as "close Calculator and
  Notepad" -> close Notepad, and reference pronouns such as "mute it"). It is
  satisfied only by a distinct verified action with that operation and those
  parameters; an app target must match the action's own resolved target.
* semantic requirement: the part is not derivable deterministically ("type hello
  world"). It is satisfied only by a verified action whose planner evidence
  (verbatim from the transcript) covers that part and an independently relevant
  verified effect matches it. Every app the part names
  must be that action's own target - never a name merely appearing in result
  data or in some other parameter.

Requirements are matched in execution order without reusing effects.
Any unsatisfied requirement prevents success. Planner-free completion is used only
when every requirement is exact and satisfied (compound commands finish without an
extra inference), or for a one-part request whose single verified action the
planner declared complete. Generic: nothing here knows any application.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from jarvis.voice.hands_canonical_commands import (
    command_agrees,
    is_single_request,
    parse_canonical_command,
)
from jarvis.voice.hands_proposals import request_clauses

# Operations whose verified result is the complete effect of a one-part request.
SELF_CONTAINED_OPERATIONS = frozenset(
    {
        "system_status",
        "list_processes",
        "get_master_volume",
        "set_master_volume",
        "mute_master_volume",
        "unmute_master_volume",
        "get_current_media",
        "play_media",
        "pause_media",
        "toggle_media_playback",
        "next_media",
        "previous_media",
        "stop_media",
        "get_clipboard_text",
        "set_clipboard_text",
        "clear_clipboard",
        "open_app",
        "close_app",
        "open_chrome_tab",
        "list_windows",
        "focus_window",
        "maximize_window",
        "minimize_window",
        "restore_window",
        "move_window_to_next_monitor",
        "file_info",
        "list_directory",
        "list_project_files",
        "read_file",
        "read_document",
        "search_project",
        "list_displays",
        "get_display_brightness",
        "set_display_brightness",
        "list_bluetooth_devices",
        "pair_bluetooth_device",
        "unpair_bluetooth_device",
        "search_software",
        "list_installed_software",
        "git_status",
        "git_active_branch",
    }
)
_REFERENCE_TOKENS = frozenset(
    {"it", "that", "this", "them", "isko", "usko", "ise", "use", "इसे", "उसे", "इसको"}
)
# Words that carry no requested action or target of their own.
_FUNCTION_WORDS = frozenset(
    {
        "a", "an", "the", "to", "in", "on", "of", "for", "at", "and", "then",
        "it", "that", "this", "me", "my", "please", "now", "also", "too", "just",
        "bit", "like", "jarvis", "ok", "okay", "karo", "kar", "do", "dijiye",
        "ko", "ka", "ki", "ke", "mein", "par", "pe", "phir", "aur", "bhi",
        "और", "फिर", "को", "में", "करो", "कर", "दो",
    }
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class MentionedTarget:
    app_id: str
    display_name: str


@dataclass(frozen=True, slots=True)
class ExecutedStep:
    action: Any  # NormalizedAction
    result: Any  # CapabilityResult
    evidence: str = ""  # the planner's verbatim evidence phrase


@dataclass(frozen=True, slots=True)
class Requirement:
    clause: str
    operation: str | None = None  # None = semantic requirement
    parameters: dict[str, Any] = field(default_factory=dict)
    app_ids: tuple[str, ...] = ()
    app_names: tuple[str, ...] = ()

    @property
    def exact(self) -> bool:
        return self.operation is not None


@dataclass(frozen=True, slots=True)
class CompletionAssessment:
    complete: bool
    unsatisfied_parts: tuple[str, ...] = ()
    unaddressed_targets: tuple[str, ...] = ()
    all_exact: bool = False
    requirement_count: int = 0

    @property
    def target_gap(self) -> bool:
        return bool(self.unaddressed_targets)

    def observation(self, step: int) -> dict[str, Any]:
        """Feedback to the planner when a completion claim is refused."""

        reasons = []
        if self.unsatisfied_parts:
            reasons.append(
                "requested part(s) not yet satisfied by a verified action: "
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


def _tokens(text: str) -> list[str]:
    return re.sub(r"[^\w]+", " ", str(text or "").casefold()).split()


def _content(text: str) -> set[str]:
    return {token for token in _tokens(text) if token not in _FUNCTION_WORDS}


def _verified(result) -> bool:
    return bool(result.ok) and bool(result.data.get("verification_passed", result.ok))


def _parse(text: str):
    command = parse_canonical_command(text)
    return command if command is not None and command.kind == "action" else None


def _without_references(clause: str) -> str:
    return " ".join(t for t in clause.split() if t not in _REFERENCE_TOKENS)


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
        if (
            derived[index] is not None
            or len(_tokens(clause)) > 4
            or not names_app(clause)
        ):
            continue
        # Coordinated ellipsis: "close Calculator and Notepad" (verb before) or
        # "Calculator aur Notepad band karo" (verb after) share one verb.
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


def requirements(goal: str, resolver=None) -> tuple[Requirement, ...]:
    clauses = request_clauses(goal) or (str(goal).strip(),)
    mentions = {clause: mentioned_targets(resolver, clause) for clause in clauses}

    def names_app(clause: str) -> bool:
        if resolver is None:
            # No catalogue: only a one/two-word bare name can be a coordinated target.
            return 1 <= len(_tokens(clause)) <= 2
        return bool(mentions[clause])

    out = []
    for clause, command in zip(clauses, _derive(clauses, names_app), strict=True):
        targets = mentions[clause]
        out.append(
            Requirement(
                clause=clause,
                operation=None if command is None else command.operation,
                parameters={} if command is None else dict(command.parameters),
                app_ids=tuple(t.app_id for t in targets),
                app_names=tuple(t.display_name for t in targets),
            )
        )
    return tuple(out)


def _acted_on(step: ExecutedStep) -> tuple[set[str], set[str]]:
    """App identities/names this action itself targeted (never result data)."""

    ids = {
        str(item["app_id"]) for item in step.action.entity_trace if item.get("app_id")
    }
    app = step.action.parameters.get("app")
    names = {app.casefold().strip()} if isinstance(app, str) else set()
    return ids, names


def _app_matches(requirement: Requirement, step: ExecutedStep, spoken: str) -> bool:
    ids, names = _acted_on(step)
    if requirement.app_ids and set(requirement.app_ids) & ids:
        return True
    if requirement.app_names and {n.casefold() for n in requirement.app_names} & names:
        return True
    return spoken.casefold().strip() in names


def _exact_satisfied(requirement: Requirement, step: ExecutedStep) -> bool:
    if step.action.operation != requirement.operation:
        return False
    expected = dict(requirement.parameters)
    spoken_app = expected.pop("app", None)
    if spoken_app is not None and not _app_matches(requirement, step, str(spoken_app)):
        return False
    if not expected:
        return True
    actual = {k: v for k, v in step.action.parameters.items() if k != "app"}
    template = _parse(requirement.clause) or _parse(
        _without_references(requirement.clause)
    )
    if template is None:
        return all(actual.get(k) == v for k, v in expected.items())
    return command_agrees(
        replace(template, operation=requirement.operation, parameters=expected),
        step.action.operation,
        actual,
    )


def _semantic_positions(
    requirement: Requirement, step: ExecutedStep
) -> tuple[int, ...]:
    """Positions of relevant effects, not merely quoted intent.

    Unknown semantic effects remain incomplete. UI plans can satisfy multiple
    clauses only through distinct, ordered primitives in a verified execution.
    """

    clause_words = _content(requirement.clause)
    if not clause_words or not clause_words <= _content(step.evidence):
        return ()
    if step.result.data.get("verification_passed") is not True:
        return ()
    ids, names = _acted_on(step)
    if not all(
        app_id in ids or name.casefold() in names
        for app_id, name in zip(requirement.app_ids, requirement.app_names, strict=True)
    ):
        return ()

    clause = " ".join(_tokens(requirement.clause))
    # Window-management verbs denote native, independently verified effects.
    window_verbs = {
        "minimize_window": ("minimize", "minimise"),
        "maximize_window": ("maximize", "maximise"),
        "restore_window": ("restore",),
        "focus_window": ("focus",),
    }
    verbs = window_verbs.get(step.action.operation, ())
    if verbs and requirement.app_names and any(
        re.match(rf"^(?:please |now )?{verb}\b", clause) for verb in verbs
    ):
        return (0,)
    if step.action.operation != "execute_windows_plan":
        return ()

    plan = step.action.parameters.get("plan") or []
    if not isinstance(plan, list):
        return ()
    # Strip only an explicit app-location suffix from the requested literal.
    literal_match = re.search(r"\b(?:type|write|input|enter) (.+)$", clause)
    literal = literal_match.group(1) if literal_match else ""
    for app_name in (*requirement.app_names, *sorted(names)):
        suffix = " ".join(_tokens(app_name))
        if suffix:
            literal = re.sub(
                rf" (?:in|into|on) (?:the )?{re.escape(suffix)}(?: window)?$",
                "",
                literal,
            )

    from jarvis.hands.keys import KeyChordError, parse_chords, spoken_in

    # Explicit control requests require the actual selector to match.
    control = re.search(r"\b(?:click|invoke|add|create|open|select) (.+)$", clause)
    control_words = _content(control.group(1)) if control else set()
    for app_name in (*requirement.app_names, *sorted(names)):
        control_words -= set(_tokens(app_name))
    control_words -= {"window", "button", "control"}
    positions = []
    records = step.result.data.get("steps")
    for index, item in enumerate(plan, start=1):
        if not isinstance(item, dict):
            continue
        kind = item.get("action")
        # Production structured execution returns its actual step records.
        if isinstance(records, list) and not any(
            isinstance(record, dict)
            and record.get("index") == index
            and record.get("action") == kind
            for record in records
        ):
            continue
        if kind in {"send_text", "set_value"} and literal:
            if _tokens(item.get("text", "")) != _tokens(literal):
                continue
            # An unrelated value verification cannot prove typing. Require a
            # later successful check of the requested material on that control.
            if isinstance(records, list) and not any(
                isinstance(check, dict)
                and check.get("action") == "verify_value"
                and _tokens(literal) == _tokens(check.get("expected", ""))
                and (
                    not item.get("selector")
                    or item.get("selector") == check.get("selector")
                )
                and any(
                    isinstance(record, dict)
                    and record.get("index") == check_index
                    and record.get("action") == "verify_value"
                    and record.get("verified") is True
                    for record in records
                )
                for check_index, check in enumerate(plan, start=1)
                if check_index > index
            ):
                continue
            positions.append(index * 10)
        elif kind == "press_keys":
            try:
                chords = parse_chords(item.get("keys"))
            except KeyChordError:
                continue
            if not literal and re.search(
                r"\b(?:press|select|delete|copy|cut|paste|undo|redo)\b", clause
            ):
                positions.extend(
                    index * 10 + offset
                    for offset, chord in enumerate(chords)
                    if spoken_in(chord, clause)
                )
        elif (
            kind in {"click", "invoke"}
            and control_words
            and control_words <= set(_tokens(item.get("selector", "")))
        ):
            positions.append(index * 10)
    return tuple(positions)


def assess(
    goal: str,
    executed: list[ExecutedStep],
    resolver=None,
) -> CompletionAssessment:
    reqs = requirements(goal, resolver)
    verified = [step for step in executed if _verified(step.result)]
    unsatisfied: set[int] = set()
    cursor = (-1, -1)
    # Match requirements in spoken order. Exact operations consume the entire
    # execution step; semantic UI primitives have distinct positions.
    for position, requirement in enumerate(reqs):
        match = None
        for index, step in enumerate(verified):
            if requirement.exact:
                if index > cursor[0] and _exact_satisfied(requirement, step):
                    match = (index, 0)
                    break
            else:
                match = next(
                    (
                        (index, substep)
                        for substep in _semantic_positions(requirement, step)
                        if (index, substep) > cursor
                        and not (index == cursor[0] and cursor[1] == 0)
                    ),
                    None,
                )
                if match is not None:
                    break
        if match is None:
            unsatisfied.add(position)
        else:
            cursor = match
    acted_ids: set[str] = set()
    acted_names: set[str] = set()
    for step in verified:
        ids, names = _acted_on(step)
        acted_ids |= ids
        acted_names |= names
    unaddressed = tuple(
        dict.fromkeys(
            name
            for requirement in reqs
            for app_id, name in zip(
                requirement.app_ids, requirement.app_names, strict=True
            )
            if app_id not in acted_ids and name.casefold() not in acted_names
        )
    )
    return CompletionAssessment(
        complete=bool(verified) and not unsatisfied and not unaddressed,
        unsatisfied_parts=tuple(
            req.clause for position, req in enumerate(reqs) if position in unsatisfied
        ),
        unaddressed_targets=unaddressed,
        all_exact=all(req.exact for req in reqs),
        requirement_count=len(reqs),
    )


def deterministic_terminal(
    goal: str,
    step: ExecutedStep,
    *,
    planner_completes_goal: bool,
    assessment: CompletionAssessment,
) -> bool:
    """Planner-free completion: never while any requirement is unsatisfied."""

    if not _verified(step.result) or not assessment.complete:
        return False
    if assessment.all_exact:
        # Every part was derived deterministically and is satisfied by a distinct
        # verified action: no further inference is needed, compound or not.
        return True
    return (
        assessment.requirement_count == 1
        and is_single_request(goal)
        and step.action.operation in SELF_CONTAINED_OPERATIONS
        and planner_completes_goal
    )
