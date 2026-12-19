"""Opt-in silent results for independently verified interactive local actions.

This is a presentation policy, not execution admission. It cannot grant a
permit, change a result, suppress a read, or turn a failure into success.
LiveKit 1.8.3 serializes ToolResult(reply_required=False) into a no-reply tool
output. Its Google plugin schedules that output SILENT for NON_BLOCKING
non-Vertex sessions. Unsupported sessions retain ordinary speech behaviour.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from livekit.agents.llm import ToolResult
from livekit.plugins.google.realtime import realtime_api

LOGGER = logging.getLogger(__name__)
SILENT_INTERACTIVE_ENV = "JARVIS_HANDS_SILENT_INTERACTIVE"

# Deliberately bounded first slice: screen-visible local changes whose native
# executor explicitly verified the postcondition. Arbitrary UI plans, reads,
# external sends and mixed goals are NOT eligible in this qualification slice.
_VISIBLE_OPERATIONS = frozenset(
    {
        "open_app",
        "close_app",
        "focus_window",
        "maximize_window",
        "minimize_window",
        "restore_window",
        "move_window_to_next_monitor",
        "set_master_volume",
        "mute_master_volume",
        "unmute_master_volume",
        "set_display_brightness",
    }
)
_DIRECT_MODES = frozenset(
    {
        "canonical_transcript",
        "canonical_context",
        "live_proposal",
        "live_proposal_context",
        "interactive_ui",
    }
)


def _provider_supports_silence(context: Any) -> bool:
    session = getattr(context, "session", None)
    if session is None:
        return False
    try:
        agent = session.current_agent
    except (AttributeError, RuntimeError):
        agent = None
    model = getattr(agent, "llm", None) or getattr(session, "llm", None)
    # GuardedGeminiRealtimeModel wraps the installed Google plugin.
    for _ in range(5):
        if isinstance(model, realtime_api.RealtimeModel):
            opts = getattr(model, "_opts", None)
            behavior = getattr(opts, "tool_behavior", None)
            return getattr(opts, "vertexai", True) is False and (
                str(getattr(behavior, "value", behavior)).upper() == "NON_BLOCKING"
            )
        model = getattr(model, "inner", None)
    return False


def _verified_visible_action(result: dict[str, object]) -> bool:
    if (
        result.get("ok") is not True
        or result.get("status") != "succeeded"
        or result.get("completion_mode") not in _DIRECT_MODES
        or result.get("completed_steps") != 1
        or result.get("failed_operation")
        or result.get("superseded_by_newer_request")
        or result.get("execution_outcome") not in (None, "succeeded")
        or result.get("unsatisfied_parts")
        or result.get("unverified_parts")
        or result.get("unaddressed_targets")
    ):
        return False
    records = result.get("results")
    observations = result.get("observations")
    if not (
        isinstance(records, list)
        and len(records) == 1
        and isinstance(records[0], dict)
        and isinstance(observations, list)
        and len(observations) == 1
        and isinstance(observations[0], dict)
    ):
        return False
    record, observation = records[0], observations[0]
    operation = record.get("operation")
    data = record.get("data")
    direct_focus = (
        result.get("completion_mode") == "interactive_ui"
        and operation == "execute_windows_plan"
        and isinstance(data, dict)
        and isinstance(data.get("interactive_ui"), dict)
        and data["interactive_ui"].get("action") == "focus"
    )
    return (
        isinstance(operation, str)
        and (
            direct_focus
            or (
                result.get("completion_mode") != "interactive_ui"
                and operation in _VISIBLE_OPERATIONS
            )
        )
        and record.get("ok") is True
        and record.get("status") == "succeeded"
        and isinstance(data, dict)
        and data.get("verification_passed") is True
        and observation.get("operation") == operation
        and observation.get("status") == "succeeded"
        and observation.get("ok") is True
        and observation.get("verified") is True
    )


def interactive_tool_result(
    context: Any,
    result: dict[str, object],
    compact: dict[str, object],
) -> dict[str, object] | ToolResult:
    """Only an explicitly verified, eligible success can omit its voice reply."""
    if (
        os.environ.get(SILENT_INTERACTIVE_ENV) != "1"
        or not _verified_visible_action(result)
        or not _provider_supports_silence(context)
    ):
        return compact
    payload = {
        **compact,
        "guidance": (
            "Verified visible action completed. Remain silent and listen for the "
            "next user instruction. Do not repeat this action."
        ),
    }
    LOGGER.info("Hands verified interactive success | reply_required=False")
    return ToolResult(output=payload, reply_required=False)


def desktop_tool_result(
    context: Any, result: dict[str, object], *, eligible: bool
) -> dict[str, object] | ToolResult:
    """Silence a verified final desktop step; everything else is answered."""

    if (
        not eligible
        or os.environ.get(SILENT_INTERACTIVE_ENV) != "1"
        or not _provider_supports_silence(context)
    ):
        return result
    payload = {
        **result,
        "guidance": (
            "Verified desktop action completed. Remain silent and listen for the "
            "next user instruction. Do not repeat this action."
        ),
    }
    LOGGER.info("Desktop verified final step | reply_required=False")
    return ToolResult(output=payload, reply_required=False)


def quiet_repeat_result(
    context: Any, result: dict[str, object]
) -> dict[str, object] | ToolResult:
    """Answer a repeated, already-handled step without inviting another turn.

    Not a success claim: the payload still carries the earlier result. It
    only stops the model from re-calling the same step in a loop.
    """

    if not _provider_supports_silence(context):
        return result
    payload = {
        **result,
        "guidance": "Already handled. Stop calling tools and wait for the user.",
    }
    LOGGER.info("Desktop repeated step answered silently | reply_required=False")
    return ToolResult(output=payload, reply_required=False)
