"""Latency-optimized voice tool surface for governed JARVIS Hands.

The realtime model has already semantically understood the user's utterance before it
calls ``use_computer``. This tool surface makes that routing decision explicit instead
of optional: every call must choose either one approved single-action fast operation or
``planner`` for the full Hands orchestrator. The selected hint is still only a hint;
JARVIS re-validates the canonical transcript, typed parameters, grounding, Authority,
permit and postcondition before any local execution begins.
"""

from __future__ import annotations

import asyncio
from typing import Literal

from livekit.agents import RunContext, function_tool
from livekit.agents.llm import ToolError

from jarvis.hands.orchestrator import HandsOrchestrationError, HandsOrchestrator
from jarvis.hands.planner import HandsPlanningError
from jarvis.voice.hands_fast_path import LIVE_PROPOSABLE_OPERATIONS
from jarvis.voice.hands_goal_tools import HandsGoalAgentTools, _compact_voice_result
from jarvis.voice.hands_orchestrator import VoiceHandsOrchestrator
from jarvis.voice.hands_transaction import (
    LeaseAwareCapabilityRuntime,
    LeaseAwareHandsPlanner,
)
from jarvis.voice.request_binding import bind_invocation, unbound_invocation_result

# Derived from the registry-backed proposable set: no hand-maintained duplicate.
FastHandsMode = Literal[("planner", *sorted(LIVE_PROPOSABLE_OPERATIONS))]  # type: ignore[valid-type]


def _ignore_task_result(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


class LatencyOptimizedVoiceHandsOrchestrator(VoiceHandsOrchestrator):
    """Voice orchestrator with deterministic completion for full-goal visual work."""

    @staticmethod
    def _verified_terminal(operation: str, selected: tuple[str, ...]) -> bool:
        # execute_visual_desktop_task always receives the complete canonical USER task,
        # not a planner-created subtask. If its window-scoped Computer Use loop returns
        # a verified success, asking the planner to confirm completion is redundant.
        if operation == "execute_visual_desktop_task":
            return True
        return VoiceHandsOrchestrator._verified_terminal(operation, selected)

    def _planner_free_completion(
        self, goal, action, result, *, decision, assessment
    ) -> bool:
        # The visual task carries the complete canonical USER task; a verified
        # window-scoped Computer Use success covers it, provided every named
        # target was part of it.
        if action.operation == "execute_visual_desktop_task":
            return (
                bool(result.ok)
                and bool(result.data.get("verification_passed", result.ok))
                and not assessment.target_gap
            )
        return super()._planner_free_completion(
            goal, action, result, decision=decision, assessment=assessment
        )


class LatencyOptimizedHandsGoalAgentTools(HandsGoalAgentTools):
    """Expose one governed Hands tool with an explicit fast/planner mode decision."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Built once per realtime session (i.e. at wake): open the planner's pooled
        # TLS connection while the user is still speaking. No model call, no key.
        planner = getattr(self._runtime, "hands_planner", None)
        warm = getattr(planner, "warm_connection", None)
        if callable(warm):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                task = loop.create_task(warm(), name="jarvis-planner-connection-warm")
                task.add_done_callback(_ignore_task_result)

    def _build_orchestrator(
        self, is_current, *, ledger=None, action_log=None
    ) -> HandsOrchestrator:
        if self._orchestrator is not None:
            return self._orchestrator
        planner = self._runtime.hands_planner
        if planner is None:
            raise HandsOrchestrationError(
                "JARVIS Hands semantic planner is not configured"
            )
        return LatencyOptimizedVoiceHandsOrchestrator(
            LeaseAwareCapabilityRuntime(
                self._runtime, is_current, ledger=ledger, action_log=action_log
            ),
            LeaseAwareHandsPlanner(planner, is_current),
        )

    @function_tool()
    async def use_computer(
        self,
        context: RunContext,
        operation_hint: FastHandsMode,
        parameters_json: str,
        evidence: str = "",
        reference: Literal["none", "previous_target", "previous_action"] = "none",
        actions_json: str = "",
    ) -> dict[str, object]:
        """Operate or inspect the local computer through governed JARVIS Hands.

        Structured proposal (preferred; avoids a slower separate planning call).
        ``reference`` says where a missing target or value comes from:
        ``previous_target`` when the user refers to something JARVIS just acted on
        ("close it", "isko band karo", "open it again"), ``previous_action`` when the
        user changes or repeats the last action ("make it 40%", "phir se 40% kar do");
        otherwise ``none``. For a follow-up, put only the values the user actually
        said in ``parameters_json`` (e.g. {"percent": 40}); JARVIS fills the rest from
        what it verifiably did. For a request with several simple actions ("mute and
        open Notepad", "open Calculator then close Calculator"), set
        ``operation_hint`` to ``planner`` and ``actions_json`` to a JSON list of up to
        four objects {"operation", "parameters"}, one per part (optional per item:
        "reference"). Parameter names are the operation's own: ``app`` for
        ``open_app``/``close_app`` (e.g. {"app": "Notepad"}), ``percent`` for volume
        and brightness. ``evidence`` (optional) may carry the user's words for the
        action; it is used only for diagnostics. JARVIS treats every proposal as
        untrusted: it derives each action again from the user's own transcript,
        grounds every value, resolves references only from verified actions, asks
        when a reference is ambiguous, keeps the user's order, applies Authority, a
        fresh permit and verification per action, and decides itself what may run
        concurrently. Anything it cannot verify is planned instead.

        ``operation_hint`` is REQUIRED on every call. Choose the exact approved fast
        operation when the USER's ENTIRE request is one obvious simple local read or
        reversible action. Examples: ``get_master_volume``, ``set_master_volume``,
        ``pause_media``, ``open_app``, ``focus_window`` or ``set_display_brightness``.
        For those fast operations, ``parameters_json`` must be one JSON object containing
        only values explicitly stated in the current USER utterance; use ``{}`` when the
        operation takes no parameters. For ``set_master_volume``, the field is
        ``percent``, for example `{"percent": 30}`.

        Use ``open_chrome_tab`` with {} only for one blank tab in foreground
        Chrome; never for browsing websites or tabs in another application.
        Choose ``planner`` with ``parameters_json='{}'`` (adding ``actions_json`` when
        every part is one of these simple operations) for every multi-step request,
        any task inside application content/UI, browser work, file/document writes,
        visual Computer Use, installs/uninstalls, power/session changes, Bluetooth
        pairing, Git mutations, or whenever one single fast operation would not fully
        satisfy the whole USER request. Never use an empty operation hint and never split
        one multi-step USER goal into repeated calls.

        Fast mode does NOT bypass safety. JARVIS independently re-validates the typed
        contract, canonical USER transcript, entity resolution, grounding, Authority,
        one-time permit and execution postcondition. If a fast hint is not grounded, it
        falls back before execution to the full planner. Once any local action starts,
        the request is never replayed through fallback.

        Desktop app/window/screen inspection belongs here, not to Pocket3 physical-camera
        vision. If status is ``superseded``, continue with the newer USER request rather
        than reporting the older goal as a failure. If ``superseded_by_newer_request`` is
        true, the action already ran with the reported ``execution_outcome``: do not
        announce it unless asked and never repeat it. If status is ``outcome_unknown``,
        the action may or may not have happened: never retry it; tell the user. If status
        is ``request_unverified``, nothing ran: follow its guidance. If status is
        ``clarification_required``, ask the returned clarification question. For reason
        ``canonical_user_transcript_unavailable``, wait for new USER speech rather than
        retrying the tool automatically. The tool result is authoritative: never claim
        success for denied, failed,
        unavailable or unverified work.

        Never call this tool when the USER only says "stop", "cancel", "ruko", "bas" or
        similar: just stop talking ("stop the music" is a media request). Status
        ``conversational_stop`` means nothing ran. ``already_handled`` or
        ``already_in_progress`` mean an earlier call owns this same request: never call
        again; ``earlier_result`` is its outcome. If ``execution_outcome`` is
        ``not_started`` (for example a ``planning_failure`` of timeout, unavailable,
        rejected or rate_limited), say that nothing was changed and that the user can
        ask again; do not say the action itself failed. ``step_outcomes`` reports each
        part of a multi-action request: report exactly which parts succeeded and which
        were not started.
        """
        invocation = bind_invocation(context, self._conversation)
        if invocation is None:
            return unbound_invocation_result(self._conversation)
        try:
            mode = str(operation_hint)
            return _compact_voice_result(
                await self.execute_goal(
                    operation_hint="" if mode == "planner" else mode,
                    parameters_json=parameters_json,
                    invocation=invocation,
                    evidence=evidence,
                    reference=str(reference or "none"),
                    actions_json=actions_json,
                )
            )
        except (
            HandsOrchestrationError,
            HandsPlanningError,
            TypeError,
            ValueError,
        ) as exc:
            raise ToolError(str(exc)) from exc
