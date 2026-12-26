"""Validated zero-extra-planner fast path for obvious single-action voice goals.

The realtime voice model already performed semantic understanding before it invoked
``use_computer``. For a small set of read/reversible local operations it may therefore
supply an optional semantic hint. JARVIS never trusts that hint directly: this module
re-validates the typed parameter contract, canonical USER grounding, entity resolution,
Authority, one-time permit and executor postcondition. Any unsupported or ungrounded hint
falls back to the normal semantic Hands planner before local execution begins.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from jarvis.authority.types import ActionOrigin
from jarvis.hands.app_catalog import without_kind_words
from jarvis.hands.contracts import PlannedAction, parameter_model_for
from jarvis.hands.orchestrator import (
    GroundingContext,
    HandsOrchestrationError,
    NormalizedAction,
)
from jarvis.performance import stages as perf_timing
from jarvis.voice.atomic_worker import run_atomic_worker
from jarvis.voice.hands_canonical_commands import (
    SIMPLE_GOALS,
    command_agrees,
    parse_canonical_command,
)
from jarvis.voice.hands_orchestrator import VoiceHandsOrchestrator

LOGGER = logging.getLogger(__name__)

# Intentionally excludes persistent writes, browser/UI plans, visual Computer Use,
# software mutation, power/session changes, Bluetooth pairing and development mutation.
# Those always retain the full dedicated Hands planning/Authority path.
LIVE_PROPOSABLE_EXCLUDED = frozenset(
    {
        "file_info",
        "list_directory",
        "list_project_files",
        "read_document",
        "read_file",
        "search_project",
    }
)

FAST_PATH_OPERATIONS = frozenset(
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
        "list_windows",
        "focus_window",
        "maximize_window",
        "minimize_window",
        "restore_window",
        "move_window_to_next_monitor",
        "open_app",
        "open_chrome_tab",
        "close_app",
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
        "search_software",
        "list_installed_software",
        "git_status",
        "git_active_branch",
    }
)

# Single actions the realtime model may propose directly (registry-derived: the
# typed single-step capabilities, minus private file reads, which stay on the
# planner path). Adding a capability here needs no natural-language grammar.
LIVE_PROPOSABLE_OPERATIONS = FAST_PATH_OPERATIONS - LIVE_PROPOSABLE_EXCLUDED

# Realtime providers can express the same bounded scalar using different field names.
# Normalize only known semantic synonyms for known operations; all other keys remain in
# the payload and are rejected by the operation's strict Pydantic contract.
_FAST_PARAMETER_ALIASES: dict[str, dict[str, str]] = {
    "set_master_volume": {
        "level": "percent",
        "percentage": "percent",
        "value": "percent",
        "volume_percent": "percent",
        "volume": "percent",
    },
    "set_display_brightness": {
        "level": "percent",
        "percentage": "percent",
        "value": "percent",
        "brightness_percent": "percent",
    },
    "open_app": {
        "app_name": "app",
    },
    "close_app": {
        "app_name": "app",
    },
}


def canonicalize_fast_parameters(
    operation: str,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    """Canonicalize only operation-bounded provider synonyms, failing on conflicts."""

    aliases = _FAST_PARAMETER_ALIASES.get(str(operation).strip(), {})
    if not aliases:
        return dict(parameters)

    canonical = dict(parameters)
    for alias, target in aliases.items():
        if alias not in canonical:
            continue
        alias_value = canonical.pop(alias)
        if target in canonical and canonical[target] != alias_value:
            raise ValueError(
                f"conflicting fast-path parameters for {target}: {target} and {alias}"
            )
        canonical[target] = alias_value
    return canonical


# Whole-goal admission is derived from the canonical transcript by the bounded
# deterministic grammar in ``hands_canonical_commands``. Unsupported language/phrasing,
# negation, additional clauses and complex targets use the full planner.
_SIMPLE_GOALS = SIMPLE_GOALS


def _whole_goal_matches(operation: str, goal: str, parameters: dict[str, Any]) -> bool:
    if operation == "open_chrome_tab":
        from jarvis.capabilities.browser_chrome_tab import is_chrome_tab_goal

        return not parameters and is_chrome_tab_goal(goal)
    if operation == "set_display_brightness" and parameters.get("display"):
        return False
    return command_agrees(parse_canonical_command(goal), operation, parameters)


def _phrase_tokens(value: object) -> list[str]:
    return re.sub(r"[^\w]+", " ", str(value).casefold()).split()


def _target_phrase_covered(parameters: dict[str, Any], normalized) -> bool:
    """A fast-path app phrase may not carry words beyond the resolved app's name.

    The resolver can find "Notepad" inside "riya ne kaha notepad" (reported
    speech) because it searches the transcript for app mentions. On the fast
    path the phrase IS the target, so a phrase with more words than the resolved
    display name is not a plain target and goes to the planner instead (13 Dec
    stability brief, finding A: quoted/reported instructions).
    """

    spoken = parameters.get("app")
    if not isinstance(spoken, str) or normalized is None:
        return True
    names = [
        str(item.get("display_name") or "")
        for item in normalized.entity_trace
        if item.get("kind", "app") == "app" and item.get("display_name")
    ]
    if not names:
        return True
    longest = max(len(_phrase_tokens(n)) for n in names)
    return (
        len(_phrase_tokens(spoken)) <= longest
        or len(_phrase_tokens(without_kind_words(spoken))) <= longest
    )


async def normalize_fast_action(
    orchestrator: VoiceHandsOrchestrator,
    *,
    goal: str,
    recent_user_turns: tuple[str, ...],
    operation: str,
    parameters: dict[str, Any],
    transcript_admitted: bool = False,
    verified_identity: dict[str, str] | None = None,
    context_grounding_text: str = "",
) -> NormalizedAction | None:
    """Typed validation + grounding of one action; ``None`` = not admissible.

    Shared by the single-action fast path and multi-action Live plans, so every
    admitted action passes the same contract, grounding and entity resolution.
    """

    operation = str(operation).strip()
    latest = str(goal).strip()
    if operation not in FAST_PATH_OPERATIONS or not latest:
        return None
    try:
        parameter_model = parameter_model_for(operation)
        canonical_parameters = canonicalize_fast_parameters(operation, parameters)
        typed = parameter_model.model_validate(canonical_parameters)
        if not transcript_admitted and not _whole_goal_matches(
            operation, latest, typed.model_dump(exclude_none=True)
        ):
            return None
        action = PlannedAction(
            operation=operation,
            parameters=typed.model_dump(exclude_none=True),
            evidence=latest,
        )
        if (
            verified_identity is not None
            and transcript_admitted
            and "app" in action.parameters
            and action.parameters.get("app") == verified_identity.get("display_name")
            and verified_identity.get("app_id")
        ):
            return NormalizedAction(
                operation=operation,
                parameters=dict(action.parameters),
                entity_trace=(
                    {
                        "kind": "app",
                        "display_name": str(verified_identity["display_name"]),
                        "app_id": str(verified_identity["app_id"]),
                        "source": "verified_execution_ledger",
                    },
                ),
            )
        # Values taken from the verified execution context are grounded in the
        # utterance that produced that verified action.
        grounding_text = (
            f"{latest} {context_grounding_text}".strip()
            if context_grounding_text
            else latest
        )
        with perf_timing.stage("grounding"):
            normalized = await asyncio.to_thread(
                orchestrator._normalize_action,
                action,
                GroundingContext(grounding_text, recent_user_turns),
            )
        if not _target_phrase_covered(action.parameters, normalized):
            LOGGER.info(
                "Hands fast hint rejected before execution | operation=%s | "
                "reason=spoken target has words the resolved app does not explain",
                operation,
            )
            return None
        return normalized
    except (HandsOrchestrationError, TypeError, ValueError) as exc:
        LOGGER.info(
            "Hands fast hint rejected before execution | operation=%s | reason=%s",
            operation,
            exc,
        )
        # Lets the caller tell "no such app name" from any other refusal.
        orchestrator.fast_target_error = str(exc)
        return None


async def execute_fast_hint(
    orchestrator: VoiceHandsOrchestrator,
    *,
    session_id: str,
    goal: str,
    recent_user_turns: tuple[str, ...],
    operation_hint: str,
    parameters: dict[str, Any],
    transcript_admitted: bool = False,
    completion_mode: str = "voice_fast_hint",
    verified_identity: dict[str, str] | None = None,
    context_grounding_text: str = "",
) -> dict[str, object] | None:
    """Execute one validated fast hint or return ``None`` before any local execution.

    ``transcript_admitted`` is set only by the caller that derived ``operation_hint``
    and ``parameters`` itself from the canonical transcript (including a contextual
    reference resolved from verified execution outcomes). Grounding, entity
    resolution, Authority, permit and postcondition verification still apply.

    ``verified_identity`` (``display_name`` + ``app_id``) is supplied only for a
    contextual reference ("close it") resolved from an app lifecycle outcome that
    this conversation's governed ledger recorded as verified. That identity is the
    grounding evidence, so the fuzzy transcript re-grounding (and its cold
    romanizer/catalogue cost) is skipped; the executor still re-resolves the exact
    name against the live catalogue, and Authority/permit/postcondition apply.
    """

    operation = str(operation_hint).strip()
    latest = str(goal).strip()
    normalize_started = time.perf_counter()
    normalized = await normalize_fast_action(
        orchestrator,
        goal=latest,
        recent_user_turns=recent_user_turns,
        operation=operation,
        parameters=parameters,
        transcript_admitted=transcript_admitted,
        verified_identity=verified_identity,
        context_grounding_text=context_grounding_text,
    )
    if normalized is None:
        return None

    normalize_ms = (time.perf_counter() - normalize_started) * 1000
    started = time.perf_counter()
    result = await run_atomic_worker(
        orchestrator._runtime.execute_operation,
        session_id=session_id,
        operation=normalized.operation,
        parameters=normalized.parameters,
        origin=ActionOrigin.DIRECT_USER,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000
    observation = orchestrator._observation(
        normalized,
        result,
        step_number=1,
    )
    verified = bool(observation["verified"])
    LOGGER.info(
        "Hands fast path | operation=%s | status=%s | ok=%s | verified=%s | "
        "normalization_ms=%.1f | execution_ms=%.1f | reason=%s",
        normalized.operation,
        result.status.value,
        result.ok,
        verified,
        normalize_ms,
        elapsed_ms,
        # Content-free cause, e.g. "Microsoft winapp CLI is not installed".
        (str(result.reason)[:160] if result.reason else "-"),
    )

    success = bool(result.ok and verified)
    reason = result.reason
    if result.ok and not verified and not reason:
        reason = "fast-path execution did not produce a verified postcondition"

    # Once local execution has started, the fast path returns that authoritative result.
    # It never falls through to a second planner-driven execution of the same utterance.
    return {
        "ok": success,
        # Accepted by the executor but its effect not observed: performed, not
        # confirmed. Distinct from a definite failure and never a success.
        "status": "succeeded" if success else "unverified" if result.ok else "failed",
        "goal": latest,
        "completed_steps": 1 if success else 0,
        "failed_operation": None if success else normalized.operation,
        "reason": reason,
        "route_groups": ["voice_fast_path"],
        "results": [orchestrator._result_payload(result)],
        "entity_trace": list(normalized.entity_trace),
        "observations": [observation],
        "completion_mode": completion_mode,
        "stage_ms": {
            "normalization": round(normalize_ms, 1),
            "execution": round(elapsed_ms, 1),
        },
    }
