"""Whole-goal completion verification for voice Hands goals.

One verified operation is never, by itself, proof that the user's whole request is
done. Completion is assessed against the canonical transcript:

* targets: every installed-app identity the user named must be addressed by a
  verified successful action (or appear in a verified result) - "Close Calculator
  and Notepad" is not complete after Calculator alone;
* parts: the request's clauses (sentence ends / conjunctions) are compared with
  the number of verified mutating steps; a shortfall is reported back to the
  planner once before a completion claim is accepted;
* deterministic (planner-free) completion additionally requires a single-request
  utterance and either an exact canonical-transcript match or the planner's
  explicit statement that this one action completes the entire goal.

Generic: nothing here knows any application.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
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
_UI_MUTATING_STEPS = frozenset(
    {"focus", "click", "invoke", "send_text", "press_keys", "set_value"}
)


@dataclass(frozen=True, slots=True)
class MentionedTarget:
    app_id: str
    display_name: str


@dataclass(frozen=True, slots=True)
class CompletionAssessment:
    complete: bool
    unaddressed_targets: tuple[str, ...] = ()
    requested_parts: int = 1
    verified_parts: int = 0
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def target_gap(self) -> bool:
        return bool(self.unaddressed_targets)

    @property
    def part_gap(self) -> bool:
        return self.verified_parts < self.requested_parts

    def observation(self, step: int) -> dict[str, Any]:
        """Content-free feedback to the planner when a completion claim is refused."""

        return {
            "step": step,
            "operation": "completion_check",
            "status": "rejected",
            "ok": False,
            "verified": False,
            "reason": "; ".join(self.reasons)
            or "the whole USER goal is not yet verified",
            "data": {
                "unaddressed_targets": list(self.unaddressed_targets),
                "requested_parts": self.requested_parts,
                "verified_parts": self.verified_parts,
            },
        }


def mentioned_targets(resolver, goal: str) -> tuple[MentionedTarget, ...]:
    """Installed-app identities the user named in the canonical goal."""

    if resolver is None:
        return ()
    try:
        ranked = resolver._mentioned_apps((goal,))
    except Exception:  # noqa: BLE001 - assessment must never crash a goal
        return ()
    seen: dict[str, MentionedTarget] = {}
    for _score, app, _text in ranked:
        seen.setdefault(app.app_id, MentionedTarget(app.app_id, app.display_name))
    return tuple(seen.values())


def _verified(result) -> bool:
    return bool(result.ok) and bool(result.data.get("verification_passed", result.ok))


def _parts(action, result) -> int:
    if action.operation == "execute_windows_plan":
        plan = action.parameters.get("plan") or []
        return max(
            1,
            sum(
                1
                for step in plan
                if isinstance(step, dict)
                and str(step.get("action", "")).casefold() in _UI_MUTATING_STEPS
            ),
        )
    return 1


def assess(
    goal: str,
    executed: list[tuple[Any, Any]],
    targets: tuple[MentionedTarget, ...],
) -> CompletionAssessment:
    """``executed`` = [(NormalizedAction, CapabilityResult)] in execution order."""

    verified = [(action, result) for action, result in executed if _verified(result)]
    addressed_ids: set[str] = set()
    addressed_text = []
    for action, result in verified:
        for item in action.entity_trace:
            if item.get("app_id"):
                addressed_ids.add(str(item["app_id"]))
        addressed_text.append(
            json.dumps(action.parameters, ensure_ascii=False, default=str).casefold()
        )
        addressed_text.append(
            json.dumps(result.data, ensure_ascii=False, default=str).casefold()
        )
    haystack = " ".join(addressed_text)
    unaddressed = tuple(
        target.display_name
        for target in targets
        if target.app_id not in addressed_ids
        and target.display_name.casefold() not in haystack
    )
    requested = max(1, len(request_clauses(goal)))
    verified_parts = sum(_parts(action, result) for action, result in verified)
    reasons = []
    if unaddressed:
        reasons.append(
            "named target(s) not yet addressed by a verified action: "
            + ", ".join(unaddressed)
        )
    if verified_parts < requested:
        reasons.append(
            f"the request has {requested} parts but only {verified_parts} verified "
            "action(s); finish every remaining part or say what cannot be done"
        )
    return CompletionAssessment(
        complete=bool(verified) and not unaddressed and verified_parts >= requested,
        unaddressed_targets=unaddressed,
        requested_parts=requested,
        verified_parts=verified_parts,
        reasons=tuple(reasons),
    )


def deterministic_terminal(
    goal: str,
    action,
    result,
    *,
    planner_completes_goal: bool,
    assessment: CompletionAssessment,
) -> bool:
    """Planner-free completion of a one-action request (never for compound goals)."""

    if not _verified(result) or action.operation not in SELF_CONTAINED_OPERATIONS:
        return False
    if not is_single_request(goal) or not assessment.complete:
        return False
    command = parse_canonical_command(goal)
    if command is not None and command.kind == "action":
        return command_agrees(
            command,
            action.operation,
            {
                key: (str(value).casefold() if isinstance(value, str) else value)
                for key, value in action.parameters.items()
            },
        )
    return planner_completes_goal
