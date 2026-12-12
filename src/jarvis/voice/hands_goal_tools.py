"""Single voice-facing handoff to the mature JARVIS Hands orchestrator."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict, deque
from dataclasses import dataclass

from livekit.agents import RunContext, function_tool
from livekit.agents.llm import StopResponse, ToolError

from jarvis.capabilities.browser_chrome_tab import is_chrome_tab_goal
from jarvis.capabilities.models import (
    CapabilityOutcomeUnknown,
    CapabilityResult,
    CapabilityStatus,
)
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.conversation import (
    ConversationRole,
    ConversationSession,
    ConversationStatus,
    ConversationTurn,
)
from jarvis.hands.orchestrator import HandsOrchestrationError, HandsOrchestrator
from jarvis.hands.planner import HandsPlanningError, planning_failure_kind
from jarvis.performance import stages as perf_timing
from jarvis.voice.generic_grounded_hands import GenericGroundedVoiceHandsOrchestrator
from jarvis.voice.hands_canonical_commands import (
    CanonicalCommand,
    incomplete_request_question,
    is_single_request,
    parse_canonical_command,
)
from jarvis.voice.hands_fast_path import execute_fast_hint
from jarvis.voice.hands_orchestrator import VoiceHandsOrchestrator
from jarvis.voice.hands_transaction import (
    HandsGoalSuperseded,
    LeaseAwareCapabilityRuntime,
    LeaseAwareHandsPlanner,
)
from jarvis.voice.request_binding import (
    VoiceInvocation,
    bind_invocation,
    unbound_invocation_result,
)

LOGGER = logging.getLogger(__name__)

_TRANSCRIPT_WAIT_SECONDS = 4.0
_TRANSCRIPT_POLL_SECONDS = 0.02
_VOICE_RESULT_DATA_CHARACTERS = 4_000
# Contextual "close it" may only refer to an app this conversation verifiably opened
# within the last few USER utterances and minutes.
_CONTEXT_MAX_UTTERANCES = 4
_CONTEXT_MAX_SECONDS = 600.0
_MAX_REMEMBERED_GENERATIONS = 32
_CLOSE_TARGET_QUESTION = "Which app would you like me to close?"
_PLANNING_FAILURE_REASONS = {
    "timeout": (
        "Computer planning did not finish within its time limit. Nothing was "
        "started. Do not assume the requested action completed."
    ),
    "unavailable": (
        "The planning service was temporarily unavailable. Nothing was started. "
        "Tell the user and let them ask again; do not retry automatically."
    ),
    "rejected": (
        "The planning service refused the request (for example a rate or quota "
        "limit). Nothing was started. Do not retry automatically."
    ),
    "invalid_response": (
        "Computer planning returned an unusable answer. Nothing was started. "
        "Do not assume the requested action completed."
    ),
    "failed": (
        "Computer planning was unavailable or timed out. "
        "Do not assume the requested action completed."
    ),
}

HINT_ROUTING_ENV = "JARVIS_HANDS_HINT_ROUTING"


def hint_routing_enabled() -> bool:
    """Opt-in until the planner benchmark shows accuracy parity.

    A wrong realtime hint narrows the planner's candidates (e.g. a "minimize
    Notepad" request hinted as close_app would only see open/close), so replacing
    the routing call is off by default and qualified with
    tools/windows/planner_benchmark.py (routing mode "hint").
    """

    return os.environ.get(HINT_ROUTING_ENV, "0") == "1"


_TERMINAL_SUCCESS_GUIDANCE = (
    "Completed and verified. Tell the user the result in one short sentence. "
    "Do not call use_computer again for this request."
)
_TERMINAL_FAILURE_GUIDANCE = (
    "This request is finished and did not succeed. Tell the user what happened. "
    "Do not call use_computer again for this request unless the user asks again."
)
_CONVERSATIONAL_STOP_GUIDANCE = {
    "speech": (
        "The user asked you to stop. Nothing was executed on the computer. Stop "
        "talking; reply with at most one word such as 'Okay', and do not call any tool."
    ),
    "cancel": (
        "The user cancelled. Nothing new was executed on the computer. Do not start, "
        "resume or retry any action; acknowledge with at most one short sentence."
    ),
}


@dataclass(frozen=True, slots=True)
class _AppOutcome:
    generation: int
    operation: str
    display_name: str
    app_id: str
    at: float


# Compatibility alias for older imports/tests while the implementation is no longer a
# phrase/keyword grounding parser.
HandsGoalGroundingError = HandsOrchestrationError


class _HandsTranscriptUnavailable(HandsOrchestrationError):
    """The current activity did not produce a canonical command in time."""


class _DuplicateHandsCall(HandsGoalSuperseded):
    """A second tool call for a USER utterance whose goal is already claimed."""

    def __init__(self, generation: int) -> None:
        super().__init__(
            "duplicate Hands tool call for this USER utterance was ignored"
        )
        self.generation = generation


def _bounded_voice_data(value: object) -> object:
    """Keep useful final evidence without injecting the full Hands trace into Realtime."""

    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    if len(encoded) <= _VOICE_RESULT_DATA_CHARACTERS:
        return value
    return {
        "truncated": True,
        "preview": encoded[:_VOICE_RESULT_DATA_CHARACTERS],
    }


def _compact_voice_result(result: dict[str, object]) -> dict[str, object]:
    """Return only decision-relevant Hands evidence to the conversational model.

    The full orchestration trace remains available to JARVIS logs/tests. Sending every
    UIA observation and intermediate result back into a Realtime session needlessly
    consumes token bandwidth and can trigger provider token-rate limits. The voice model
    needs status, clarification/failure context and the final observed machine state.
    """

    compact: dict[str, object] = {}
    for key in (
        "ok",
        "status",
        "execution_outcome",
        "superseded_by_newer_request",
        "guidance",
        "completed_steps",
        "failed_operation",
        "reason",
        "clarification_question",
        "canonical_user_turn_id",
        "completion_mode",
        "stop_kind",
        "earlier_result",
        "planning_failure",
    ):
        if key in result and result[key] is not None:
            compact[key] = result[key]
    if "guidance" not in compact and compact.get("status") in {"succeeded", "failed"}:
        # An unambiguous terminal outcome keeps the realtime model from re-invoking
        # the tool for the same request (duplicate calls are still rejected).
        compact["guidance"] = (
            _TERMINAL_SUCCESS_GUIDANCE
            if compact.get("ok") is True
            else _TERMINAL_FAILURE_GUIDANCE
        )

    results = result.get("results")
    if isinstance(results, list) and results:
        final = results[-1]
        if isinstance(final, dict):
            compact["final_result"] = {
                key: _bounded_voice_data(value) if key == "data" else value
                for key, value in final.items()
                if key in {"ok", "status", "operation", "capability", "data", "reason"}
                and value is not None
            }

    observations = result.get("observations")
    if isinstance(observations, list) and observations:
        final_observation = observations[-1]
        if isinstance(final_observation, dict):
            compact["final_observation"] = {
                key: _bounded_voice_data(value) if key == "data" else value
                for key, value in final_observation.items()
                if key in {"operation", "status", "ok", "verified", "reason", "data"}
                and value is not None
            }
    return compact


_STATUS_OUTCOMES = {
    CapabilityStatus.SUCCEEDED: "succeeded",
    CapabilityStatus.PARTIAL: "partial",
    CapabilityStatus.FAILED: "failed",
    CapabilityStatus.OUTCOME_UNKNOWN: "unknown",
}
_SUPERSEDED_GUIDANCE = (
    "A newer user request replaced this one after it was handled. The outcome "
    "above is what actually happened; do not announce it unless the user asks, "
    "and never repeat the action because of this status."
)


def _executed_summary(executed) -> dict[str, object]:
    """Truthful outcome of actions that already ran (newest last)."""
    final = executed[-1]
    outcome = _STATUS_OUTCOMES.get(final.status, "unknown")
    return {
        "ok": final.ok and all(item.ok for item in executed),
        "status": final.status.value,
        "execution_outcome": outcome,
        "completed_steps": sum(1 for item in executed if item.ok),
        "results": [
            {
                "ok": item.ok,
                "status": item.status.value,
                "operation": item.operation,
                "capability": item.capability_key,
                "reason": item.reason,
            }
            for item in executed
        ],
    }


def _superseded_execution(
    result: dict[str, object], ledger: list[CapabilityResult] | None = None
) -> dict[str, object]:
    """Mark a result whose request was superseded, keeping its real outcome.

    ``ledger`` (the governed path) records exactly which actions ran; without
    one (an injected orchestrator) the outcome is derived from the result.
    """
    annotated = dict(result)
    if "execution_outcome" not in annotated and ledger is not None:
        annotated["execution_outcome"] = (
            _executed_summary(ledger)["execution_outcome"] if ledger else "not_started"
        )
    if "execution_outcome" not in annotated:
        if annotated.get("status") == "superseded":
            annotated["execution_outcome"] = "not_started"
        elif annotated.get("ok") is True:
            annotated["execution_outcome"] = "succeeded"
        elif annotated.get("status") == "outcome_unknown":
            annotated["execution_outcome"] = "unknown"
        else:
            annotated["execution_outcome"] = "failed"
    if annotated["execution_outcome"] != "not_started":
        annotated["superseded_by_newer_request"] = True
        annotated["guidance"] = _SUPERSEDED_GUIDANCE
    return annotated


def _decode_fast_parameters(value: str) -> dict[str, object]:
    text = str(value or "").strip()
    if not text:
        return {}
    decoded = json.loads(text)
    if not isinstance(decoded, dict):
        raise TypeError("Hands fast-path parameters must be a JSON object")
    return decoded


class HandsGoalAgentTools:
    """Hand one canonical USER goal at a time to the governed Hands orchestrator."""

    def __init__(
        self,
        runtime: CapabilityRuntime,
        conversation: ConversationSession,
        *,
        orchestrator: HandsOrchestrator | None = None,
        transcript_wait_seconds: float = _TRANSCRIPT_WAIT_SECONDS,
    ) -> None:
        if not isinstance(runtime, CapabilityRuntime):
            raise TypeError("runtime must be a CapabilityRuntime")
        if not isinstance(conversation, ConversationSession):
            raise TypeError("conversation must be a ConversationSession")
        if transcript_wait_seconds <= 0:
            raise ValueError("transcript_wait_seconds must be positive")
        self._runtime = runtime
        self._conversation = conversation
        self._orchestrator = orchestrator
        self._transcript_wait_seconds = float(transcript_wait_seconds)
        self._claimed_user_generations: set[int] = set()
        # First outcome per claimed generation (None while still running), so a
        # duplicate call gets an unambiguous terminal answer instead of "superseded".
        self._generation_outcomes: OrderedDict[int, dict[str, object] | None] = (
            OrderedDict()
        )
        # Verified app lifecycle outcomes from the governed execution ledger; the
        # only source a contextual "close it" may resolve against.
        self._app_outcomes: deque[_AppOutcome] = deque(maxlen=16)
        self._unavailable_activity_epoch: int | None = None
        self._execution_lock = asyncio.Lock()

    @property
    def tools(self) -> list:
        return [self.use_computer]

    def _turn_for_activity(self, activity_epoch: int) -> ConversationTurn | None:
        return next(
            (
                candidate
                for candidate in reversed(self._conversation.turns)
                if candidate.role is ConversationRole.USER
                and (
                    activity_epoch <= 0
                    or candidate.user_activity_epoch == activity_epoch
                )
            ),
            None,
        )

    async def _claim_current_user_turn(
        self, invocation: VoiceInvocation | None = None
    ) -> tuple[ConversationTurn, int]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._transcript_wait_seconds
        activity_epoch = (
            invocation.activity_epoch
            if invocation is not None
            else self._conversation.user_activity_epoch
        )

        while True:
            if self._conversation.user_activity_epoch != activity_epoch or (
                invocation is not None and not invocation.is_current()
            ):
                raise HandsGoalSuperseded(
                    "Hands tool call was superseded before its canonical transcript arrived"
                )

            if self._unavailable_activity_epoch == activity_epoch:
                # The first timeout already requested new speech. A tool continuation
                # must not start another wait/error/reply cycle for the same activity.
                raise StopResponse()

            turn = self._turn_for_activity(activity_epoch)
            if turn is not None:
                generation = turn.user_utterance_generation
                if generation is None:
                    raise HandsOrchestrationError(
                        "canonical USER turn is missing its generation"
                    )
                if generation in self._claimed_user_generations:
                    raise _DuplicateHandsCall(generation)
                self._claimed_user_generations.add(generation)
                self._generation_outcomes[generation] = None
                while len(self._generation_outcomes) > _MAX_REMEMBERED_GENERATIONS:
                    self._generation_outcomes.popitem(last=False)
                LOGGER.info(
                    "Hands voice lease claimed | generation=%s | activity_epoch=%s | "
                    "turn_id=%s",
                    generation,
                    activity_epoch,
                    turn.turn_id,
                )
                return turn, generation

            if loop.time() >= deadline:
                self._unavailable_activity_epoch = activity_epoch
                raise _HandsTranscriptUnavailable(
                    "JARVIS Hands timed out waiting for the canonical USER transcript"
                )
            await asyncio.sleep(_TRANSCRIPT_POLL_SECONDS)

    def _recent_user_turns(self, latest: ConversationTurn) -> tuple[str, ...]:
        users = [
            turn.text
            for turn in self._conversation.turns
            if turn.role is ConversationRole.USER and turn.turn_id != latest.turn_id
        ]
        return tuple(users[-6:])

    def _build_orchestrator(
        self, is_current, *, ledger: list[CapabilityResult] | None = None
    ) -> HandsOrchestrator:
        if self._orchestrator is not None:
            return self._orchestrator
        planner = self._runtime.hands_planner
        if planner is None:
            raise HandsOrchestrationError(
                "JARVIS Hands semantic planner is not configured"
            )
        return GenericGroundedVoiceHandsOrchestrator(
            LeaseAwareCapabilityRuntime(self._runtime, is_current, ledger=ledger),
            LeaseAwareHandsPlanner(planner, is_current),
        )

    @staticmethod
    def _superseded_result(
        reason: str, executed: list[CapabilityResult] | tuple = ()
    ) -> dict[str, object]:
        if executed:
            # Actions already ran: report what happened, never "superseded".
            return _superseded_execution(_executed_summary(executed))
        return {
            "ok": False,
            "status": "superseded",
            "execution_outcome": "not_started",
            "reason": reason,
        }

    @staticmethod
    def _outcome_unknown_result(exc: CapabilityOutcomeUnknown) -> dict[str, object]:
        return {
            "ok": False,
            "status": "outcome_unknown",
            "execution_outcome": "unknown",
            "failed_operation": exc.result.operation,
            "reason": (
                "The computer action was started but its result could not be "
                "confirmed. It may or may not have happened. Do not retry it; tell "
                "the user and let them check or ask again."
            ),
        }

    def _duplicate_result(self, generation: int) -> dict[str, object]:
        earlier = self._generation_outcomes.get(generation)
        if earlier is None:
            return {
                "ok": False,
                "status": "already_in_progress",
                "execution_outcome": "not_started",
                "guidance": (
                    "An earlier use_computer call is already handling this exact "
                    "request. Nothing new was started. Do not call use_computer "
                    "again; wait for and report that earlier result."
                ),
            }
        return {
            "ok": False,
            "status": "already_handled",
            "execution_outcome": "not_started",
            "earlier_result": earlier,
            "guidance": (
                "This exact request was already handled by an earlier use_computer "
                "call (see earlier_result). Nothing new was executed. Do not call "
                "use_computer again for it. If you have not reported that result yet, "
                "report it once; otherwise say nothing more about it."
            ),
        }

    def _remember_outcome(self, generation: int, result: dict[str, object]) -> None:
        if generation in self._generation_outcomes:
            self._generation_outcomes[generation] = {
                key: result[key]
                for key in ("ok", "status", "execution_outcome", "reason")
                if result.get(key) is not None
            }

    def _record_app_outcomes(
        self, generation: int, ledger: list[CapabilityResult] | None
    ) -> None:
        for item in ledger or ():
            if item.operation not in {"open_app", "close_app"} or not item.ok:
                continue
            if not item.data.get("verification_passed", False):
                continue
            app = item.data.get("app")
            name = app.get("display_name") if isinstance(app, dict) else None
            app_id = app.get("app_id") if isinstance(app, dict) else None
            if isinstance(name, str) and name.strip():
                self._app_outcomes.append(
                    _AppOutcome(
                        generation,
                        item.operation,
                        name,
                        app_id if isinstance(app_id, str) else "",
                        time.monotonic(),
                    )
                )

    def _contextual_close_target(self, generation: int) -> _AppOutcome | None:
        """The app a contextual close refers to, or ``None`` when ambiguous.

        Only the most recent verified lifecycle outcome counts, and only if it was an
        open in one of the last few utterances. The foreground window never decides.
        """

        if not self._app_outcomes:
            return None
        last = self._app_outcomes[-1]
        if last.operation != "open_app":
            return None
        if not 0 < generation - last.generation <= _CONTEXT_MAX_UTTERANCES:
            return None
        if time.monotonic() - last.at > _CONTEXT_MAX_SECONDS:
            return None
        return last

    @staticmethod
    def _stop_result(command: CanonicalCommand) -> dict[str, object]:
        kind = command.stop_kind or "speech"
        return {
            "ok": True,
            "status": "conversational_stop",
            "stop_kind": kind,
            "execution_outcome": "not_started",
            "completion_mode": "canonical_stop",
            "guidance": _CONVERSATIONAL_STOP_GUIDANCE[kind],
        }

    async def execute_goal(
        self,
        *,
        operation_hint: str = "",
        parameters_json: str = "{}",
        invocation: VoiceInvocation | None = None,
    ) -> dict[str, object]:
        timer = perf_timing.StageTimer("hands_goal")
        result: dict[str, object] | None = None
        try:
            with perf_timing.bound(timer):
                result = await self._execute_goal(
                    operation_hint=operation_hint,
                    parameters_json=parameters_json,
                    invocation=invocation,
                )
            return result
        finally:
            if result is None:
                outcome = "cancelled_or_error"
            else:
                outcome = str(result.get("status") or "unknown")
                timer.label(
                    path=str(result.get("completion_mode") or "planner"),
                    execution_outcome=str(result.get("execution_outcome") or "-"),
                )
            timer.emit(outcome)

    async def _execute_goal(
        self,
        *,
        operation_hint: str = "",
        parameters_json: str = "{}",
        invocation: VoiceInvocation | None = None,
    ) -> dict[str, object]:
        total_started = time.perf_counter()
        try:
            turn, generation = await self._claim_current_user_turn(invocation)
        except _HandsTranscriptUnavailable:
            LOGGER.info(
                "Hands awaiting a repeated USER instruction after transcript timeout"
            )
            return {
                "ok": False,
                "status": "clarification_required",
                "reason": "canonical_user_transcript_unavailable",
                "clarification_question": "Please repeat the computer request; I could not confirm the spoken instruction.",
            }
        except _DuplicateHandsCall as exc:
            LOGGER.info("Hands voice lease ignored before claim: %s", exc)
            return self._duplicate_result(exc.generation)
        except HandsGoalSuperseded as exc:
            LOGGER.info("Hands voice lease ignored before claim: %s", exc)
            return self._superseded_result(str(exc))
        claim_ms = (time.perf_counter() - total_started) * 1000
        perf_timing.record("claim_transcript", claim_ms)

        activity_epoch = turn.user_activity_epoch or 0

        def is_current() -> bool:
            if (
                self._conversation.status is not ConversationStatus.ACTIVE
                or self._conversation.user_utterance_generation != generation
                or (invocation is not None and not invocation.is_current())
            ):
                return False
            return self._conversation.user_activity_epoch == activity_epoch

        ledger: list[CapabilityResult] = []
        result = await self._execute_claimed(
            turn=turn,
            generation=generation,
            activity_epoch=activity_epoch,
            is_current=is_current,
            ledger=ledger,
            operation_hint=operation_hint,
            parameters_json=parameters_json,
            total_started=total_started,
            claim_ms=claim_ms,
        )
        self._record_app_outcomes(
            generation, None if self._orchestrator is not None else ledger
        )
        self._remember_outcome(generation, result)
        return result

    async def _execute_claimed(
        self,
        *,
        turn: ConversationTurn,
        generation: int,
        activity_epoch: int,
        is_current,
        ledger: list[CapabilityResult],
        operation_hint: str,
        parameters_json: str,
        total_started: float,
        claim_ms: float,
    ) -> dict[str, object]:
        async with self._execution_lock:
            if not is_current():
                LOGGER.info(
                    "Hands voice lease superseded before execution | generation=%s | "
                    "activity_epoch=%s | turn_id=%s",
                    generation,
                    activity_epoch,
                    turn.turn_id,
                )
                result = self._superseded_result(
                    "a newer USER utterance replaced this computer goal"
                )
                result["goal"] = turn.text
                result["canonical_user_turn_id"] = turn.turn_id
                return result

            orchestrator = self._build_orchestrator(is_current, ledger=ledger)
            # An injected orchestrator does not execute through this ledger.
            governed_ledger = None if self._orchestrator is not None else ledger
            recent_user_turns = self._recent_user_turns(turn)

            # The canonical transcript, not the provider hint, decides obvious
            # single-action commands, conversational stops and clarifications.
            model_hint = operation_hint
            command = parse_canonical_command(turn.text)
            transcript_admitted = False
            completion_mode = "voice_fast_hint"
            verified_identity: dict[str, str] | None = None
            if command is not None:
                LOGGER.info(
                    "Hands canonical command | kind=%s | operation=%s | "
                    "preceded_by_stop=%s | hint=%s",
                    command.kind,
                    command.operation or "-",
                    command.preceded_by_stop,
                    operation_hint or "-",
                )
            if command is not None and command.kind == "stop":
                result = self._stop_result(command)
                result["canonical_user_turn_id"] = turn.turn_id
                self._log_goal_latency("canonical_stop", total_started, claim_ms)
                return result
            if command is not None and command.kind == "clarify":
                result = {
                    "ok": False,
                    "status": "clarification_required",
                    "execution_outcome": "not_started",
                    "reason": "requested value is outside the supported range"
                    if command.operation
                    else "requested value is unclear",
                    "clarification_question": command.question,
                    "canonical_user_turn_id": turn.turn_id,
                }
                self._log_goal_latency(
                    "canonical_clarification", total_started, claim_ms
                )
                return result
            if command is not None and command.kind == "contextual_close":
                target = self._contextual_close_target(generation)
                if target is None:
                    LOGGER.info("Hands contextual close target ambiguous; clarifying")
                    result = {
                        "ok": False,
                        "status": "clarification_required",
                        "execution_outcome": "not_started",
                        "reason": "the app to close is not unambiguous",
                        "clarification_question": _CLOSE_TARGET_QUESTION,
                        "canonical_user_turn_id": turn.turn_id,
                    }
                    self._log_goal_latency(
                        "canonical_clarification", total_started, claim_ms
                    )
                    return result
                operation_hint = "close_app"
                parameters_json = json.dumps({"app": target.display_name})
                transcript_admitted = True
                completion_mode = "canonical_context"
                if target.app_id:
                    verified_identity = {
                        "display_name": target.display_name,
                        "app_id": target.app_id,
                    }
            elif command is not None and command.kind == "action":
                if operation_hint and operation_hint != command.operation:
                    LOGGER.info(
                        "Hands provider hint disagrees with the canonical transcript; "
                        "transcript wins | hint=%s | canonical=%s",
                        operation_hint,
                        command.operation,
                    )
                operation_hint = command.operation
                parameters_json = json.dumps(command.parameters)
                transcript_admitted = True
                completion_mode = "canonical_transcript"

            if command is None:
                question = incomplete_request_question(turn.text)
                if question is not None:
                    # A bare name/filler or a verb without its object cannot be
                    # planned into a safe action: ask instead of calling the planner.
                    self._log_goal_latency(
                        "canonical_clarification", total_started, claim_ms
                    )
                    return {
                        "ok": False,
                        "status": "clarification_required",
                        "execution_outcome": "not_started",
                        "reason": "the request is incomplete",
                        "clarification_question": question,
                        "canonical_user_turn_id": turn.turn_id,
                        "completion_mode": "canonical_clarification",
                    }

            if is_chrome_tab_goal(turn.text):
                chrome = self._runtime.catalog.by_key("browser:chrome_tab")
                if chrome is None or not chrome.execution_enabled:
                    return {
                        "ok": False,
                        "status": "unavailable",
                        "reason": "Native Chrome tab execution is not qualified",
                        "canonical_user_turn_id": turn.turn_id,
                    }
                operation_hint = "open_chrome_tab"
                parameters_json = "{}"
                transcript_admitted = False
                completion_mode = "voice_fast_hint"

            if operation_hint and isinstance(orchestrator, VoiceHandsOrchestrator):
                try:
                    fast_parameters = _decode_fast_parameters(parameters_json)
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    LOGGER.info(
                        "Hands fast hint parameters rejected; falling back to planner | reason=%s",
                        exc,
                    )
                else:
                    try:
                        fast_result = await execute_fast_hint(
                            orchestrator,
                            session_id=self._conversation.session_id,
                            goal=turn.text,
                            recent_user_turns=recent_user_turns,
                            operation_hint=operation_hint,
                            parameters=fast_parameters,
                            transcript_admitted=transcript_admitted,
                            completion_mode=completion_mode,
                            verified_identity=verified_identity,
                        )
                    except HandsGoalSuperseded as exc:
                        fast_result = self._superseded_result(str(exc), ledger)
                    except CapabilityOutcomeUnknown as exc:
                        fast_result = self._outcome_unknown_result(exc)
                    if fast_result is not None:
                        if not is_current():
                            fast_result = _superseded_execution(
                                fast_result, governed_ledger
                            )
                        fast_result["canonical_user_turn_id"] = turn.turn_id
                        self._log_goal_latency(
                            "fast_hint"
                            if completion_mode == "voice_fast_hint"
                            else completion_mode,
                            total_started,
                            claim_ms,
                        )
                        return fast_result

            planner_kwargs: dict[str, object] = {}
            if (
                hint_routing_enabled()
                and isinstance(orchestrator, VoiceHandsOrchestrator)
                and model_hint
                and model_hint != "planner"
                and is_single_request(turn.text)
            ):
                # One request whose operation the realtime model already named: its
                # route group replaces the separate routing call (see
                # VoiceHandsOrchestrator.execute_goal for the widening fallback).
                planner_kwargs["route_hint"] = model_hint
            try:
                result = await orchestrator.execute_goal(
                    session_id=self._conversation.session_id,
                    goal=turn.text,
                    recent_user_turns=recent_user_turns,
                    **planner_kwargs,
                )
            except HandsGoalSuperseded as exc:
                LOGGER.info(
                    "Hands voice lease superseded during orchestration | generation=%s | "
                    "activity_epoch=%s | turn_id=%s",
                    generation,
                    activity_epoch,
                    turn.turn_id,
                )
                result = self._superseded_result(str(exc), ledger)
                result["goal"] = turn.text
                result["canonical_user_turn_id"] = turn.turn_id
                return result
            except CapabilityOutcomeUnknown as exc:
                LOGGER.warning(
                    "Hands action outcome unknown; not retried | operation=%s",
                    exc.result.operation,
                )
                result = self._outcome_unknown_result(exc)
            except HandsPlanningError as exc:
                failure_kind = planning_failure_kind(exc)
                LOGGER.warning(
                    "Hands planning failed or exceeded its deadline | failure_kind=%s",
                    failure_kind,
                )
                result = {
                    "ok": False,
                    "status": "failed",
                    "planning_failure": failure_kind,
                    "reason": (
                        _PLANNING_FAILURE_REASONS.get(
                            failure_kind, _PLANNING_FAILURE_REASONS["failed"]
                        )
                        if not ledger
                        else "Computer planning stopped after some steps had "
                        "already run (see the results). Do not retry automatically."
                    ),
                }
                if not ledger:
                    result["execution_outcome"] = "not_started"
                if ledger:
                    result.update(_executed_summary(ledger))
                    result["ok"] = False
                    result["status"] = "failed"

        if not is_current():
            # Newer activity may suppress the spoken report; it never rewrites
            # what already ran.
            result = _superseded_execution(result, governed_ledger)
        result["canonical_user_turn_id"] = turn.turn_id
        self._log_goal_latency("planner", total_started, claim_ms)
        return result

    @staticmethod
    def _log_goal_latency(path: str, total_started: float, claim_ms: float) -> None:
        LOGGER.info(
            "Hands voice goal latency | path=%s | total_ms=%.1f | claim_ms=%.1f",
            path,
            (time.perf_counter() - total_started) * 1000,
            claim_ms,
        )

    @function_tool()
    async def use_computer(
        self,
        context: RunContext,
        operation_hint: str = "",
        parameters_json: str = "{}",
    ) -> dict[str, object]:
        """Hand the current accepted USER computer goal to JARVIS Hands.

        Call this whenever the USER asks JARVIS to operate OR inspect the local computer.
        Questions about what is visible, open, written, selected, listed or displayed
        inside a desktop app/window/screen belong here. Do not refuse those questions
        because the Pocket3 camera cannot read the monitor; physical-camera vision and
        desktop UI inspection are separate capabilities.

        For an obvious request whose ENTIRE goal is one simple local read or reversible
        action, you MAY provide ``operation_hint`` and ``parameters_json`` to reduce voice
        latency. Examples include master-volume read/set/mute, generic media play/pause/
        next/previous, app open/close, basic window focus/maximize/minimize, display
        brightness, clipboard text, local read-only status, software lookup and Git status.
        For set_master_volume, use the typed field `percent` (not `volume`).
        ``parameters_json`` must contain only values explicitly grounded in the current
        USER utterance. This is merely a performance hint: JARVIS independently validates
        the typed contract, canonical transcript, entity resolution, Authority and result.

        Leave ``operation_hint`` empty for multi-step requests, requests inside an app UI,
        browser workflows, file/document writes, visual Computer Use, installs/uninstalls,
        power/session operations, Bluetooth pairing, Git mutations, or whenever you are
        uncertain that one hinted operation completely satisfies the USER's whole request.
        Never split a multi-step goal into repeated calls for the same USER utterance.

        A realtime provider may call this before its final transcript is emitted. JARVIS
        binds the call to its originating response's USER activity epoch, waits for the
        canonical accepted USER turn for that activity, and then leases execution to
        that canonical turn. Raw VAD activity never becomes command identity. A newer USER activity or
        canonical USER turn supersedes stale planning before another action may start. An
        atomic local action that already started is allowed to finish safely. If status is
        ``superseded``, do not report the older goal as a failure; continue with the newer
        USER request. If ``superseded_by_newer_request`` is true, the action already ran
        with the reported ``execution_outcome``: do not announce it unless asked and never
        repeat it. If status is ``outcome_unknown``, the action may or may not have
        happened: never retry it; tell the user. If status is ``request_unverified``,
        nothing ran: follow its guidance.

        Do NOT call this tool when the USER only says "stop", "cancel", "ruko", "bas"
        or similar: just stop talking. "Stop the music" is a media request. If such a
        call happens anyway, status ``conversational_stop`` means nothing ran: follow
        its guidance. ``already_handled``/``already_in_progress`` mean an earlier call
        for this same request owns it: never call again; ``earlier_result`` is the
        outcome. ``planning_failure`` tells whether planning timed out, was
        unavailable or was rejected; nothing was started and nothing is retried.

        If status is ``clarification_required``, ask the returned clarification question.
        For ``canonical_user_transcript_unavailable``, wait for new USER speech and
        never retry this tool automatically.
        Otherwise treat the tool result as authoritative and never claim success for denied,
        failed, unavailable, or unverified work.
        """
        invocation = bind_invocation(context, self._conversation)
        if invocation is None:
            return unbound_invocation_result(self._conversation)
        try:
            return _compact_voice_result(
                await self.execute_goal(
                    operation_hint=operation_hint,
                    parameters_json=parameters_json,
                    invocation=invocation,
                )
            )
        except (
            HandsOrchestrationError,
            HandsPlanningError,
            TypeError,
            ValueError,
        ) as exc:
            raise ToolError(str(exc)) from exc
