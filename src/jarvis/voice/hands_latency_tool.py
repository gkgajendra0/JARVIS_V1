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
from livekit.agents.llm import ToolError, ToolResult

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
from jarvis.voice.silent_hands import (
    desktop_tool_result,
    interactive_tool_result,
    quiet_repeat_result,
)

# Derived from the registry-backed proposable set: no hand-maintained duplicate.
FastHandsMode = Literal[("planner", *sorted(LIVE_PROPOSABLE_OPERATIONS))]  # type: ignore[valid-type]


def _ignore_task_result(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


class LatencyOptimizedVoiceHandsOrchestrator(VoiceHandsOrchestrator):
    """Voice orchestrator; a verified full-task visual run satisfies UI requirements
    through the requirement ledger (goal_completion), not a terminal shortcut."""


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

    @property
    def tools(self) -> list:
        from jarvis.operator.service import operator_service

        if self._desktop is None or operator_service() is not None:
            # With the operator on, in-app work goes to it, not to Live.
            return [self.use_computer]
        return [self.use_computer, self.operate_app]

    @function_tool()
    async def operate_app(
        self,
        context: RunContext,
        action: Literal[
            "observe",
            "find",
            "read",
            "click",
            "type",
            "replace_text",
            "select_text",
            "scroll",
            "press_keys",
            "activate",
            "wait",
            "list_windows",
            "look",
            "click_point",
        ],
        step_number: int,
        app: str = "",
        element: str = "",
        query: str = "",
        role: str = "",
        text: str = "",
        text_origin: Literal["dictated", "generated"] = "dictated",
        keys: str = "",
        direction: Literal["none", "up", "down", "left", "right"] = "none",
        last_step: bool = True,
        confirmed: bool = False,
        point: str = "",
        label: str = "",
        mouse: Literal["click", "right_click", "hover"] = "click",
        unverified: bool = False,
    ) -> dict[str, object] | ToolResult:
        """Do one step inside an application window; decide the next from the result.

        action: observe (list the window's controls with refs), find (search
        controls by query and optional role), read (full text of element),
        click (element), type (insert text at the cursor or into element),
        replace_text (replace element's whole content with text), select_text
        (select text inside element), scroll (element, direction), press_keys
        (one editing/navigation chord such as CTRL+A, BACKSPACE, DOWN; never
        Enter), activate (bring the window forward), wait (until text appears),
        list_windows (what is open), look (a picture of the window, only when
        observe/find do not show what is needed), click_point (click a spot in
        the latest picture: point "y,x" in 0-1000 of the picture and label =
        what you are clicking; mouse=right_click opens its context menu,
        mouse=hover only moves the pointer there to reveal hover buttons;
        JARVIS checks what is really at the point, and unverified=true, for a
        spot nothing identifies, asks the user first).
        step_number: 1, 2, 3... in order within one user request.
        app: only when the user names the application, else empty.
        element: a ref such as "r12" returned by observe or find in this app.
        text_origin: dictated when the user said the exact words, generated
        when you composed them at the user's request.
        last_step: false while further steps of this request will follow.
        confirmed: true only to repeat a step that returned
        confirmation_required after the user said yes.

        Results are authoritative. execution_outcome no_effect or not_started:
        nothing changed. unknown: the step may have happened; observe before
        anything else and never repeat it blindly. verification state: the new
        state was read back; delivered: input sent, result not independently
        read. already_handled: this exact step already ran; do not call again.
        """
        invocation = bind_invocation(context, self._conversation)
        if invocation is None:
            return unbound_invocation_result(self._conversation)
        if self._desktop is None:
            raise ToolError("desktop control is not enabled")
        result = await self._desktop.run(
            invocation=invocation,
            action=str(action),
            step_number=int(step_number),
            app=app,
            element=element,
            query=query,
            role=role,
            text=text,
            text_origin=str(text_origin),
            keys=keys,
            direction=str(direction),
            confirmed=bool(confirmed),
            point=str(point),
            label=str(label),
            mouse=str(mouse),
            unverified="true"
            if unverified is True or str(unverified).casefold() == "true"
            else "",
        )
        if result.get("image"):
            from jarvis.voice.desktop_vision import show_picture

            image = str(result.pop("image", "") or "")
            shown = bool(image) and await show_picture(
                context,
                image,
                f"Picture of the {result.get('app') or 'application'} window "
                "(operate_app look).",
            )
            if not shown and action == "click_point" and result.get("ok") is True:
                result = {
                    **result,
                    "next": (
                        "The click was sent but its check picture could not be "
                        "shown. Look again before saying it is done."
                    ),
                }
            elif not shown:
                result = {
                    **result,
                    "ok": False,
                    "status": "failed",
                    "execution_outcome": "no_effect",
                    "reason": "the picture could not be shown",
                    "guidance": "Use observe, find, the search box or scroll instead.",
                }
        result.pop("image", None)
        from jarvis.voice.desktop_tool import (
            QUIET_AFTER_REPEATS,
            silent_success_eligible,
        )

        if (
            result.get("status") == "already_handled"
            and int(result.get("repeats") or 0) > QUIET_AFTER_REPEATS
        ):
            return quiet_repeat_result(context, result)
        return desktop_tool_result(
            context,
            result,
            eligible=silent_success_eligible(result, last_step=bool(last_step)),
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
    ) -> dict[str, object] | ToolResult:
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

        When the opt-in interactive UI instructions are present, their single-action
        actions_json marker is the only exception to the app-content planner rule.
        Otherwise never use that marker.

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
            result = await self.execute_goal(
                operation_hint="" if mode == "planner" else mode,
                parameters_json=parameters_json,
                invocation=invocation,
                evidence=evidence,
                reference=str(reference or "none"),
                actions_json=actions_json,
            )
            return interactive_tool_result(
                context, result, _compact_voice_result(result)
            )
        except (
            HandsOrchestrationError,
            HandsPlanningError,
            TypeError,
            ValueError,
        ) as exc:
            raise ToolError(str(exc)) from exc
