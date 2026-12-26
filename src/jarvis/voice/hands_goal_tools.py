"""Single voice-facing handoff to the mature JARVIS Hands orchestrator."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import weakref
from collections import OrderedDict, deque
from dataclasses import dataclass, replace

from livekit.agents import RunContext, function_tool
from livekit.agents.llm import StopResponse, ToolError

from jarvis.authority.spoken_confirmation import mentions_negation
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
from jarvis.operator.handoff import UNGROUNDED
from jarvis.operator.lessons import name_in
from jarvis.performance import stages as perf_timing
from jarvis.voice.execution_context import (
    ExecutedAction,
    ExecutionContext,
    entity_field,
    is_pronoun,
)
from jarvis.voice.generic_grounded_hands import GenericGroundedVoiceHandsOrchestrator
from jarvis.voice.hands_canonical_commands import (
    CanonicalCommand,
    incomplete_request_question,
    is_single_request,
    parse_canonical_command,
)
from jarvis.voice.hands_fast_path import (
    LIVE_PROPOSABLE_OPERATIONS,
    execute_fast_hint,
    normalize_fast_action,
)
from jarvis.voice.hands_orchestrator import _TARGET_QUESTION, VoiceHandsOrchestrator
from jarvis.voice.hands_proposals import (
    admit,
    bind,
    canonical_parameters,
    corroborate,
    evidence_category,
    expected_keys,
    parse_proposals,
    target_text_for,
)
from jarvis.voice.hands_scheduler import PlanStep, is_read_only, run_plan
from jarvis.voice.hands_transaction import (
    HandsGoalSuperseded,
    LeaseAwareCapabilityRuntime,
    LeaseAwareHandsPlanner,
)
from jarvis.voice.interactive_ui import (
    InteractiveDesktopContext,
    direct_proposal,
    execute_interactive_ui,
)
from jarvis.voice.interactive_ui import (
    enabled as interactive_ui_enabled,
)
from jarvis.voice.request_binding import (
    VoiceInvocation,
    bind_invocation,
    unbound_invocation_result,
)

LOGGER = logging.getLogger(__name__)

_TRANSCRIPT_WAIT_SECONDS = 4.0
# Admission of a transcript that the provider finalized while local VAD still
# hears the owner speaking (one physical utterance split into provider turns):
# wait for the utterance to end, then for one provider endpointing window, so a
# continuation transcript can arrive before anything runs. Bounded.
_UTTERANCE_SPEECH_MAX_SECONDS = 3.0
_UTTERANCE_POLL_SECONDS = 0.05
_ENDPOINT_MARGIN_SECONDS = 0.4
# Fragments of one local speech activity are joined only within this window.
_CONTINUATION_WINDOW_SECONDS = 12.0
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
        "The planning service refused the request. Nothing was started. Do not "
        "retry automatically."
    ),
    "rate_limited": (
        "The separate cloud planning service is rate limited by the provider right "
        "now{wait}. Nothing was started. Tell the user plainly; do not retry "
        "automatically. Simple direct commands still work."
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


HANDS_DIAGNOSTICS_ENV = "JARVIS_HANDS_DIAGNOSTICS"


def _proposal_diagnostic(
    stage: str,
    category: str,
    *,
    index: int | None = None,
    operation: str = "",
    received_keys: tuple[str, ...] = (),
    proposals=(),
    clauses: tuple[str, ...] = (),
    transcript: str = "",
    derived_operation: str = "",
    derived_keys: tuple[str, ...] = (),
) -> None:
    """Lab-only, content-free explanation of a Live proposal rejection.

    Enabled by ``JARVIS_HANDS_DIAGNOSTICS=1`` (the acceptance launcher sets it).
    Records operation names, parameter NAMES, counts and categories - never the
    user's words or parameter values.
    """

    if os.environ.get(HANDS_DIAGNOSTICS_ENV, "").strip() != "1":
        return
    actions = []
    for proposal in proposals:
        actions.append(
            f"{proposal.index}:{proposal.operation}"
            f"[received={'+'.join(proposal.received_keys) or '-'}"
            f";expected={'+'.join(expected_keys(proposal.operation)) or '-'}"
            f";reference={proposal.reference}"
            f";evidence={evidence_category(proposal.evidence, transcript, clauses)}]"
        )
    if operation and not proposals:
        actions.append(
            f"{operation}[received={'+'.join(received_keys) or '-'}"
            f";expected={'+'.join(expected_keys(operation)) or '-'}]"
        )
    LOGGER.info(
        "Hands proposal diagnostic | stage=%s | category=%s | index=%s | "
        "clauses=%s | clause_words=%s | actions=%s | derived=%s[%s]",
        stage,
        category,
        "-" if index is None else index,
        len(clauses),
        ",".join(str(len(clause.split())) for clause in clauses) or "-",
        " ".join(actions) or "-",
        derived_operation or "-",
        "+".join(derived_keys) or "-",
    )


def _safe_keys(parameters_json: str) -> list[str]:
    try:
        value = json.loads(parameters_json or "{}")
    except (json.JSONDecodeError, TypeError):
        return ["<invalid>"]
    return [str(key) for key in value] if isinstance(value, dict) else ["<invalid>"]


def _planning_reason(failure_kind: str, exc: BaseException) -> str:
    template = _PLANNING_FAILURE_REASONS.get(
        failure_kind, _PLANNING_FAILURE_REASONS["failed"]
    )
    wait = ""
    current: BaseException | None = exc
    for _ in range(6):
        if current is None:
            break
        retry_after = getattr(current, "retry_after_s", None)
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            wait = (
                f" (about {round(retry_after)} seconds)"
                if retry_after < 3600
                else " (until the daily quota resets)"
            )
            break
        current = current.__cause__ or current.__context__
    return template.replace("{wait}", wait)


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
        # Per-part truth for multi-step goals: which parts ran, failed or never
        # started, and which named targets were not handled. Without these the
        # model only saw the LAST step and over-reported partial work.
        "step_outcomes",
        "unsatisfied_parts",
        "unverified_parts",
        "unaddressed_targets",
        "interactive_ui",
    ):
        if key in result and result[key] is not None:
            compact[key] = result[key]
    if compact.get("status") == "incomplete" and "guidance" not in compact:
        compact["guidance"] = (
            "Only part of the request was verified. Say exactly which parts in "
            "step_outcomes succeeded and that the unsatisfied parts and unaddressed "
            "targets were NOT handled. Do not retry automatically."
        )
    if compact.get("status") == "unverified" and "guidance" not in compact:
        compact["guidance"] = (
            "The actions ran, but JARVIS could not independently confirm the result "
            "of the parts in unverified_parts (and of any part not proven). Say "
            "plainly that it was attempted but not confirmed, and invite the user to "
            "check. Never say it succeeded. Do not retry automatically."
        )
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


# Open/close verbs in both scripts, for the remark-plus-command case only: the
# deterministic grammar does not read Devanagari loanwords ("क्लोज Chrome").
_APP_VERBS = {
    "close_app": frozenset({"close", "band", "quit", "exit", "क्लोज", "बंद"}),
    "open_app": frozenset({"open", "kholo", "khol", "launch", "ओपन", "खोलो", "खोल"}),
}


def _clause_words(text: str) -> list[str]:
    return [w.strip(".,!?;:\"'()[]।॥…-") for w in str(text or "").casefold().split()]


def _app_verb_words(text: str) -> bool:
    words = set(_clause_words(text))
    return any(words & verbs for verbs in _APP_VERBS.values())


def _names_this_action(proposal, clause: str) -> bool:
    if corroborate(proposal.operation, proposal.parameters, clause):
        return True
    verbs = _APP_VERBS.get(proposal.operation)
    target = proposal.parameters.get("app")
    if not verbs or not isinstance(target, str) or not target.strip():
        return False
    words = _clause_words(clause)
    wanted = _clause_words(target)
    return bool(set(words) & verbs) and all(w in words for w in wanted)


_LIVE_TOOLS: weakref.WeakValueDictionary[str, HandsGoalAgentTools] = (
    weakref.WeakValueDictionary()
)


def plain_command_for(session_id: str):
    """Runs a plain spoken command for this conversation without the model."""

    tools = _LIVE_TOOLS.get(str(session_id or ""))
    return tools.run_plain_command if tools is not None else None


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
        # Verified follow-up context for this conversation (any capability).
        self._context = ExecutionContext()
        self._interactive_desktop = InteractiveDesktopContext()
        self._unavailable_activity_epoch: int | None = None
        self._execution_lock = asyncio.Lock()
        self._desktop = self._build_desktop_session()
        _LIVE_TOOLS[conversation.session_id] = self

    def _build_desktop_session(self):
        """Typed desktop steps for Live, only when a desktop engine executes them."""

        if self._runtime.capability_for_operation("desktop_interact") is None:
            return None
        from jarvis.hands.app_catalog import WindowsAppsFolderCatalog
        from jarvis.hands.entities import AppEntityResolver
        from jarvis.voice.desktop_tool import DesktopSession

        return DesktopSession(
            runtime=self._runtime,
            conversation=self._conversation,
            execution_lock=self._execution_lock,
            turn_for_activity=self._turn_for_activity,
            app_resolver_factory=lambda: AppEntityResolver(WindowsAppsFolderCatalog()),
            transcript_wait_seconds=self._transcript_wait_seconds,
        )

    async def run_plain_command(self, turn: ConversationTurn) -> str | None:
        """Carry out the owner's newest words if they are one plain command.

        Read from the canonical transcript by fixed rules, never from a model
        response; grounding, Authority, permit and verification still apply.
        Returns what to tell the owner, or None if it was not such a command.
        """

        command = parse_canonical_command(str(getattr(turn, "text", "") or ""))
        users = [t for t in self._conversation.turns if t.role is ConversationRole.USER]
        if (
            command is None
            or command.kind != "action"
            or not users
            or users[-1].turn_id != getattr(turn, "turn_id", None)
        ):
            return None
        result = await self.execute_goal()
        if result.get("ok") is True:
            return "Done."
        if result.get("status") == "handed_to_operator":
            return "Let me try another way."
        if result.get("status") in {"already_handled", "already_in_progress"}:
            return None
        question = result.get("clarification_question")
        if question:
            return str(question)
        reason = str(result.get("reason") or "it did not work").rstrip(".")
        return f"I couldn't do that: {reason}."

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

    def _recent_user_turns(
        self, latest: ConversationTurn, *, exclude: frozenset[str] = frozenset()
    ) -> tuple[str, ...]:
        users = [
            turn.text
            for turn in self._conversation.turns
            if turn.role is ConversationRole.USER
            and turn.turn_id != latest.turn_id
            and turn.turn_id not in exclude
        ]
        return tuple(users[-6:])

    def _join_unexecuted_fragments(
        self, turn: ConversationTurn
    ) -> tuple[ConversationTurn, frozenset[str]]:
        """Join earlier transcripts of the SAME local speech activity that never ran.

        The activity epoch advances only when local VAD hears a new speech onset,
        so earlier USER transcripts with this turn's epoch were finalized by the
        provider out of one continuous utterance (physical 7bcfc770: "open note" +
        "pad and then type hello world.", both epoch 3). A fragment joins only if
        its own request never started anything (superseded and not_started,
        still awaiting execution, or never claimed), and only within a bounded
        window. Must be called while holding ``_execution_lock``. Anything that executed,
        was a stop/clarification, or belongs to another activity ends the join.
        """

        epoch = turn.user_activity_epoch
        if not epoch:
            return turn, frozenset()
        users = [t for t in self._conversation.turns if t.role is ConversationRole.USER]
        try:
            position = next(i for i, t in enumerate(users) if t.turn_id == turn.turn_id)
        except StopIteration:
            return turn, frozenset()
        fragments: list[ConversationTurn] = []
        for prior in reversed(users[:position]):
            if prior.user_activity_epoch != epoch:
                break
            gap = (turn.accepted_at - prior.accepted_at).total_seconds()
            if gap > _CONTINUATION_WINDOW_SECONDS:
                break
            generation = prior.user_utterance_generation
            if generation in self._claimed_user_generations:
                outcome = self._generation_outcomes.get(generation)
                # None: claimed but not yet executing. Every execution path runs
                # under _execution_lock (held by the caller now) and records its
                # outcome synchronously after releasing it, so a pending fragment
                # has run nothing; it is no longer current and can only supersede.
                if outcome is not None and not (
                    outcome.get("status") == "superseded"
                    and outcome.get("execution_outcome") == "not_started"
                ):
                    break
            fragments.insert(0, prior)
        if not fragments:
            return turn, frozenset()
        joined = " ".join(part.text for part in (*fragments, turn))
        LOGGER.info(
            "Hands continuation joined | fragments=%s | activity_epoch=%s | "
            "generation=%s",
            len(fragments) + 1,
            epoch,
            turn.user_utterance_generation,
        )
        return replace(turn, text=joined), frozenset(f.turn_id for f in fragments)

    async def _await_complete_utterance(self, is_current) -> str:
        """Hold a transcript finalized while the owner is still speaking.

        Returns ``"complete"`` (speech ended and one endpointing window passed),
        ``"superseded"`` (a newer transcript arrived meanwhile) or ``"bounded"``
        (the owner kept talking past the bound; proceed as before).
        """

        from jarvis.voice.livekit_session import realtime_silence_duration_ms

        settle = realtime_silence_duration_ms() / 1000 + _ENDPOINT_MARGIN_SECONDS
        loop = asyncio.get_running_loop()
        speech_deadline = loop.time() + _UTTERANCE_SPEECH_MAX_SECONDS
        while True:
            if not is_current():
                return "superseded"
            if self._conversation.user_speaking:
                if loop.time() >= speech_deadline:
                    return "bounded"
            else:
                ended = self._conversation.user_activity_ended_at
                if ended is None or time.monotonic() - ended >= settle:
                    return "complete"
            await asyncio.sleep(_UTTERANCE_POLL_SECONDS)

    def _build_orchestrator(
        self,
        is_current,
        *,
        ledger: list[CapabilityResult] | None = None,
        action_log: list | None = None,
    ) -> HandsOrchestrator:
        if self._orchestrator is not None:
            return self._orchestrator
        planner = self._runtime.hands_planner
        if planner is None:
            raise HandsOrchestrationError(
                "JARVIS Hands semantic planner is not configured"
            )
        return GenericGroundedVoiceHandsOrchestrator(
            LeaseAwareCapabilityRuntime(
                self._runtime, is_current, ledger=ledger, action_log=action_log
            ),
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

    def _note_desktop_lifecycle(self, action_log) -> None:
        """Tell desktop context which app was verifiably opened or closed."""

        if self._desktop is None:
            return
        for operation, _parameters, result in action_log or ():
            if operation not in {"open_app", "close_app"} or not result.ok:
                continue
            data = result.data if isinstance(result.data, dict) else {}
            if data.get("verification_passed") is not True:
                continue
            app = data.get("app")
            if not isinstance(app, dict):
                continue
            name, app_id = app.get("display_name"), app.get("app_id")
            if not (isinstance(name, str) and isinstance(app_id, str) and app_id):
                continue
            if operation == "open_app":
                self._desktop.context.note_opened(name, app_id)
            else:
                self._desktop.context.note_closed(app_id)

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
    def _clarification(question: str, reason: str, turn) -> dict[str, object]:
        return {
            "ok": False,
            "status": "clarification_required",
            "execution_outcome": "not_started",
            "reason": reason,
            "clarification_question": question,
            "canonical_user_turn_id": turn.turn_id,
            "completion_mode": "context_clarification",
        }

    async def _execute_live_proposals(
        self,
        *,
        orchestrator: VoiceHandsOrchestrator,
        turn: ConversationTurn,
        generation: int,
        recent_user_turns: tuple[str, ...],
        is_current,
        ledger: list[CapabilityResult],
        governed_ledger,
        operation_hint: str,
        parameters_json: str,
        evidence: str,
        reference: str,
        actions_json: str,
        clauses_text: str | None = None,
    ) -> dict[str, object] | None:
        """Admit the realtime model's structured proposal(s) without cloud planning.

        Returns ``None`` (before any execution) when the proposal is absent or not
        admissible, so the caller falls back to the planner. See
        :mod:`jarvis.voice.hands_proposals` for the admission rules.
        """

        parsed = parse_proposals(
            operation_hint=operation_hint,
            parameters_json=parameters_json,
            evidence=evidence,
            reference=reference,
            actions_json=actions_json,
        )
        if isinstance(parsed, str):
            LOGGER.info("Hands live proposal not used | reason=%s", parsed)
            return None
        admission = await asyncio.to_thread(
            admit,
            parsed,
            clauses_text if clauses_text is not None else turn.text,
            proposable=LIVE_PROPOSABLE_OPERATIONS,
        )
        if not admission.ok:
            handoff = None
            if clauses_text is None:
                handoff = await self._in_app_handoff(
                    admission=admission,
                    parsed=parsed,
                    orchestrator=orchestrator,
                    turn=turn,
                    generation=generation,
                    recent_user_turns=recent_user_turns,
                    is_current=is_current,
                    ledger=ledger,
                    governed_ledger=governed_ledger,
                    operation_hint=operation_hint,
                    parameters_json=parameters_json,
                    evidence=evidence,
                    reference=reference,
                    actions_json=actions_json,
                )
            if handoff is None and clauses_text is None:
                handoff = await self._remark_then_command(
                    admission=admission,
                    parsed=parsed,
                    orchestrator=orchestrator,
                    turn=turn,
                    generation=generation,
                    recent_user_turns=recent_user_turns,
                    is_current=is_current,
                    ledger=ledger,
                    governed_ledger=governed_ledger,
                    operation_hint=operation_hint,
                    parameters_json=parameters_json,
                    evidence=evidence,
                    reference=reference,
                    actions_json=actions_json,
                )
            if handoff is not None:
                return handoff
            LOGGER.info(
                "Hands live proposal not admitted | reason=%s", admission.reason
            )
            _proposal_diagnostic(
                "admission",
                admission.category,
                index=admission.index,
                proposals=parsed,
                clauses=admission.clauses,
                transcript=turn.text,
            )
            return None
        if len(admission.admitted) > 1 and any(
            proposal.reference != "none"
            or any(is_pronoun(value) for value in proposal.parameters.values())
            for proposal in admission.admitted
        ):
            # "Open Calculator and close it": the reference points at an EARLIER
            # STEP of the same request, which the execution context cannot know
            # before it runs. Planned, never resolved from older history.
            LOGGER.info(
                "Hands live proposal not used | reason=reference inside a "
                "multi-action request"
            )
            _proposal_diagnostic("dependency", "intra_request_reference")
            return None
        candidates = []
        resolutions = []
        for proposal in admission.admitted:
            try:
                proposed = canonical_parameters(proposal.operation, proposal.parameters)
            except (ValueError, TypeError, KeyError) as exc:
                LOGGER.info(
                    "Hands live proposal not used | reason=parameters do not fit "
                    "the operation contract | step=%s",
                    proposal.index,
                )
                _proposal_diagnostic(
                    "normalization",
                    type(exc).__name__,
                    index=proposal.index,
                    operation=proposal.operation,
                    received_keys=proposal.received_keys,
                )
                return None
            field_name = entity_field(proposal.operation)
            model_target = proposed.get(field_name) if field_name else None
            if (
                proposal.reference == "previous_target"
                and isinstance(model_target, str)
                and not is_pronoun(model_target)
                and not any(
                    corroborate(proposal.operation, proposed, clause)
                    for clause in admission.clauses
                )
            ):
                # The user did not name the target ("आप क्लोज कर दो"); the model
                # filled it in. Provenance: it must come from VERIFIED context,
                # and the model's guess must agree with it.
                proposed = {**proposed, field_name: "it"}
            else:
                model_target = None
            resolution = self._context.resolve(
                generation=generation,
                operation=proposal.operation,
                parameters=proposed,
                reference=proposal.reference,  # type: ignore[arg-type]
                domain_of=self._domain_of,
            )
            if (
                model_target is not None
                and resolution.kind == "resolved"
                and str(resolution.parameters.get(field_name, "")).casefold().strip()
                != model_target.casefold().strip()
            ):
                LOGGER.info(
                    "Hands live proposal not used | reason=the proposed target is "
                    "not the verified previous target | step=%s",
                    proposal.index,
                )
                _proposal_diagnostic(
                    "context",
                    "target_disagrees_with_verified_context",
                    index=proposal.index,
                    operation=proposal.operation,
                )
                return None
            if resolution.kind == "clarify":
                LOGGER.info(
                    "Hands live proposal needs clarification | reason=%s",
                    resolution.reason,
                )
                return self._clarification(resolution.question, resolution.reason, turn)
            if resolution.kind == "unsupported":
                LOGGER.info(
                    "Hands live proposal reference unsupported | reason=%s",
                    resolution.reason,
                )
                _proposal_diagnostic(
                    "context",
                    "reference_unsupported",
                    index=proposal.index,
                    operation=proposal.operation,
                )
                return None
            parameters = (
                resolution.parameters if resolution.kind == "resolved" else proposed
            )
            candidates.append(
                (
                    proposal.operation,
                    parameters,
                    target_text_for(proposal.operation, parameters, proposal.reference),
                )
            )
            resolutions.append((proposal, resolution, parameters))
        order, explanations = bind(candidates, admission.clauses)
        if order is None:
            failed = len(explanations) - 1
            explanation = explanations[-1]
            LOGGER.info(
                "Hands live proposal not corroborated; planner decides | "
                "clause=%s | category=%s",
                failed,
                explanation.category,
            )
            _proposal_diagnostic(
                "corroboration",
                explanation.category,
                index=failed,
                proposals=admission.admitted,
                clauses=admission.clauses,
                transcript=turn.text,
                derived_operation=explanation.derived_operation,
                derived_keys=explanation.derived_keys,
            )
            return None
        if admission.question:
            # A question may only be answered by reads ("What is the volume and
            # what is the brightness?"), never acted upon.
            for operation, parameters, _ in candidates:
                profile = await asyncio.to_thread(
                    orchestrator._runtime.side_effect_profile,
                    session_id=self._conversation.session_id,
                    operation=operation,
                    parameters=parameters,
                )
                if not is_read_only(profile):
                    LOGGER.info(
                        "Hands live proposal not used | reason=a question is not "
                        "an instruction to change anything"
                    )
                    _proposal_diagnostic(
                        "admission", "question_with_mutation", operation=operation
                    )
                    return None
        resolved = []
        for clause_index, proposal_index in enumerate(order):
            proposal, resolution, parameters = resolutions[proposal_index]
            resolved.append(
                (
                    proposal,
                    replace(resolution, parameters=dict(parameters)),
                    admission.clauses[clause_index],
                )
            )
        if order != sorted(order):
            LOGGER.info(
                "Hands live proposal reordered to the spoken order | model_order=%s",
                ",".join(str(index) for index in order),
            )
        contextual = any(item.kind == "resolved" for _, item, _ in resolved)
        mode = "live_proposal_context" if contextual else "live_proposal"
        LOGGER.info(
            "Hands live proposal admitted | actions=%s | contextual=%s",
            ",".join(proposal.operation for proposal, _, _ in resolved),
            contextual,
        )
        if len(resolved) == 1:
            proposal, resolution, clause = resolved[0]
            try:
                result = await execute_fast_hint(
                    orchestrator,
                    session_id=self._conversation.session_id,
                    # Values are grounded in the bound clause only.
                    goal=clause,
                    recent_user_turns=recent_user_turns,
                    operation_hint=proposal.operation,
                    parameters=_decode_fast_parameters(
                        json.dumps(resolution.parameters)
                    ),
                    transcript_admitted=True,
                    completion_mode=mode,
                    verified_identity=resolution.identity or None,
                    context_grounding_text=resolution.grounding_text,
                )
            except HandsGoalSuperseded as exc:
                return self._superseded_result(str(exc), ledger)
            except CapabilityOutcomeUnknown as exc:
                return self._outcome_unknown_result(exc)
            if result is not None and not is_current():
                result = _superseded_execution(result, governed_ledger)
            if result is not None:
                result["goal"] = turn.text
            return result
        return await self._execute_live_plan(
            orchestrator=orchestrator,
            turn=turn,
            recent_user_turns=recent_user_turns,
            is_current=is_current,
            resolved=resolved,
            mode="live_plan_context" if contextual else "live_plan",
        )

    async def _in_app_redirect(
        self,
        *,
        turn,
        operation_hint: str,
        parameters_json: str,
        actions_json: str,
    ) -> dict[str, object] | None:
        """Send work INSIDE an app back to the realtime model at once.

        With the desktop engine on, the realtime model operates applications
        itself (``operate_app``); the cloud planner only adds a slow second plan
        for the same thing. Nothing runs here: the result only tells the model
        to continue step by step. ``None`` keeps the planner route.
        """

        if self._desktop is None:
            return None
        reason = ""
        try:
            raw = json.loads(actions_json) if actions_json else []
        except (json.JSONDecodeError, TypeError):
            raw = []
        items = raw if isinstance(raw, list) else []
        invented = sorted(
            {
                str(item["operation"])
                for item in items
                if isinstance(item, dict)
                and item.get("operation")
                and item["operation"] not in LIVE_PROPOSABLE_OPERATIONS
            }
        )
        if invented:
            reason = "operations that are steps inside an app: " + ", ".join(invented)
        elif operation_hint in {"open_app", "focus_window"}:
            try:
                target = json.loads(parameters_json or "{}").get("app")
            except (json.JSONDecodeError, TypeError, AttributeError):
                target = None
            if (
                isinstance(target, str)
                and target.strip()
                and not await self._desktop.names_installed_app(target)
                and not await self._desktop.names_installed_app(
                    target.removeprefix("the ").strip()
                )
            ):
                reason = f"{target!r} is not an installed app"
        elif not operation_hint and (
            self._desktop.context.current() is not None
            or self._desktop.context.recently_opened() is not None
        ):
            reason = "an application is in use and no app-level action was named"
        if not reason:
            return None
        LOGGER.info("Hands in-app request returned to the realtime model | %s", reason)
        return {
            "ok": False,
            "status": "use_operate_app",
            "execution_outcome": "not_started",
            "completion_mode": "in_app_redirect",
            "canonical_user_turn_id": turn.turn_id,
            "reason": "This is a step inside an application.",
            "guidance": (
                "Nothing ran. Do this now with operate_app, one step at a time: "
                "observe the app, then act on its refs (search box first to find "
                "a chat, file or item; scroll if there is no search). Do not "
                "call use_computer again for this request."
            ),
        }

    async def _remark_then_command(
        self, *, admission, parsed, turn, **kwargs: object
    ) -> dict[str, object] | None:
        """ "Wrong profile was selected. Close Chrome.": a remark plus one command.

        Owner run 20 Dec: the one proposed action matched only the last
        sentence, so the count rule sent it to the (timing-out) planner. Here
        exactly one sentence must corroborate the single proposal on its own,
        no other sentence may parse as a command, and none may contain a
        negation ("no", "wait", "mat", "ruko", "नहीं"). Only that one action
        runs; the rest is reported back, never guessed at.
        """

        if len(parsed) != 1 or not admission.category.startswith("count_mismatch"):
            return None
        clauses = admission.clauses
        if len(clauses) < 2 or any(mentions_negation(c) for c in clauses):
            return None
        proposal = parsed[0]
        matching = [c for c in clauses if _names_this_action(proposal, c)]
        if len(matching) != 1:
            return None
        others = [c for c in clauses if c != matching[0]]
        if any(
            parse_canonical_command(c) is not None or _app_verb_words(c) for c in others
        ):
            return None
        result = await self._execute_live_proposals(
            turn=turn, clauses_text=matching[0], **kwargs
        )
        if result is None:
            return None
        LOGGER.info(
            "Hands remark with one command | other_sentences=%s | ok=%s",
            len(others),
            result.get("ok"),
        )
        if result.get("ok") is not True:
            return result
        return {
            **result,
            "completion_mode": "remark_then_command",
            "request_complete": False,
            "not_acted_on": others,
            "guidance": (
                "Done: "
                + matching[0]
                + ". Nothing was done for: "
                + " | ".join(others)
                + ". If that was a request, carry it out with operate_app or "
                "ask; if it was only a remark, acknowledge it briefly."
            ),
        }

    async def _in_app_handoff(
        self, *, admission, parsed, turn, **kwargs: object
    ) -> dict[str, object] | None:
        """Requests like "open WhatsApp, then search Akash and open his chat".

        The leading clauses are app actions the realtime model proposed and the
        grammar corroborates; the rest are steps INSIDE an app, which the
        realtime model carries out itself with ``operate_app``, one governed
        step at a time. Nothing waits on the cloud planner. Returns ``None``
        (nothing ran) whenever the request does not have exactly that shape.
        """

        if self._desktop is None or not admission.category.startswith("count_mismatch"):
            return None
        clauses = admission.clauses
        lead, rest = clauses[: len(parsed)], clauses[len(parsed) :]
        if not lead or not rest:
            return None
        for clause in rest:
            command = parse_canonical_command(clause)
            if command is None or command.kind == "stop":
                continue
            target = command.parameters.get("app")
            # "open the chat" parses as opening an app called "the chat"; it is
            # an app-level action only if that app is installed.
            if (
                command.kind == "action"
                and isinstance(target, str)
                and not await self._desktop.names_installed_app(target)
                and not await self._desktop.names_installed_app(
                    target.removeprefix("the ").strip()
                )
            ):
                continue
            # Another app-level action ("... and mute"): not an in-app step.
            return None
        result = await self._execute_live_proposals(
            turn=turn,
            clauses_text=". ".join(lead),
            **kwargs,
        )
        if result is None:
            return None
        LOGGER.info(
            "Hands in-app handoff | leading_actions=%s | remaining_steps=%s | ok=%s",
            len(lead),
            len(rest),
            result.get("ok"),
        )
        if result.get("ok") is not True or result.get("status") != "succeeded":
            return result
        return {
            **result,
            # Not a direct completion: the request continues, so it is never
            # answered silently.
            "completion_mode": "in_app_handoff",
            "request_complete": False,
            "remaining_steps": list(rest),
            "guidance": (
                "Done: "
                + "; ".join(lead)
                + ". The request is NOT finished. Carry out the remaining steps "
                "now with operate_app, one step at a time and in this order: "
                + " | ".join(rest)
                + ". Do not call execute_goal again for this request, and do "
                "not speak until the last step is done or a step fails."
            ),
        }

    async def _execute_live_plan(
        self,
        *,
        orchestrator: VoiceHandsOrchestrator,
        turn: ConversationTurn,
        recent_user_turns: tuple[str, ...],
        is_current,
        resolved,
        mode: str,
    ) -> dict[str, object] | None:
        # Ground and normalise EVERY step before the first one runs.
        steps: list[PlanStep] = []
        normalized_actions = []
        for index, (proposal, resolution, clause) in enumerate(resolved):
            normalized = await normalize_fast_action(
                orchestrator,
                # Values are grounded in the action's own clause only.
                goal=clause,
                recent_user_turns=recent_user_turns,
                operation=proposal.operation,
                parameters=_decode_fast_parameters(json.dumps(resolution.parameters)),
                transcript_admitted=True,
                verified_identity=resolution.identity or None,
                context_grounding_text=resolution.grounding_text,
            )
            if normalized is None:
                LOGGER.info(
                    "Hands live plan step not grounded; planner decides | step=%s",
                    index,
                )
                return None
            profile = await asyncio.to_thread(
                orchestrator._runtime.side_effect_profile,
                session_id=self._conversation.session_id,
                operation=normalized.operation,
                parameters=normalized.parameters,
            )
            normalized_actions.append(normalized)
            steps.append(
                PlanStep(
                    index=index,
                    operation=normalized.operation,
                    parameters=dict(normalized.parameters),
                    domain=self._domain_of(normalized.operation),
                    read_only=is_read_only(profile),
                )
            )
        outcome = await run_plan(
            steps,
            execute=orchestrator._runtime.execute_operation,
            session_id=self._conversation.session_id,
            is_current=is_current,
            verified=lambda result: bool(
                result.data.get("verification_passed", result.ok)
            ),
        )
        results = [
            orchestrator._result_payload(step.result)
            for step in outcome.steps
            if step.result is not None
        ]
        failed = next(
            (step for step in outcome.steps if step.status != "succeeded"), None
        )
        if outcome.superseded:
            status = "superseded"
            LOGGER.info(
                "Hands live plan superseded | completed=%s | total=%s",
                sum(step.status == "succeeded" for step in outcome.steps),
                len(outcome.steps),
            )
        else:
            status = "succeeded" if outcome.ok else "failed"
            if (
                failed is not None
                and failed.result is not None
                and failed.result.ok
                and failed.result.data.get("verification_passed") is not True
            ):
                # The executor accepted the command but could not observe its
                # effect: performed, not confirmed. Never reported as success, and
                # never as a definite failure either.
                status = "unverified"
        return {
            "ok": outcome.ok,
            "status": status,
            "goal": turn.text,
            "completed_steps": sum(
                step.status == "succeeded" for step in outcome.steps
            ),
            "failed_operation": None if failed is None else failed.operation,
            "reason": (
                "A newer request replaced this one; report only the completed steps."
                if outcome.superseded
                else None
                if failed is None
                else (failed.reason or failed.status)
            ),
            "results": results,
            "step_outcomes": [
                {"operation": step.operation, "status": step.status}
                for step in outcome.steps
            ],
            "execution_outcome": (
                "outcome_unknown"
                if any(step.status == "outcome_unknown" for step in outcome.steps)
                else None
            ),
            "entity_trace": [
                dict(item)
                for action in normalized_actions
                for item in action.entity_trace
            ],
            "completion_mode": mode,
        }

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
        evidence: str = "",
        reference: str = "none",
        actions_json: str = "",
    ) -> dict[str, object]:
        timer = perf_timing.StageTimer("hands_goal")
        result: dict[str, object] | None = None
        try:
            with perf_timing.bound(timer):
                result = await self._execute_goal(
                    operation_hint=operation_hint,
                    parameters_json=parameters_json,
                    invocation=invocation,
                    evidence=evidence,
                    reference=reference,
                    actions_json=actions_json,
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
            from jarvis.improvement.signals import improvement_signals

            signals = improvement_signals()
            if signals is not None:
                # A handed-over request still counts as a quick command that failed.
                signals.observe_hands_result(
                    {**result, "status": result["quick_status"]}
                    if result and result.get("quick_status")
                    else result
                )

    async def _execute_goal(
        self,
        *,
        operation_hint: str = "",
        parameters_json: str = "{}",
        invocation: VoiceInvocation | None = None,
        evidence: str = "",
        reference: str = "none",
        actions_json: str = "",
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
        action_log: list = []
        LOGGER.info(
            "Hands proposal | hint=%s | parameter_keys=%s | evidence=%s | "
            "reference=%s | actions=%s",
            operation_hint or "-",
            ",".join(sorted(_safe_keys(parameters_json))) or "-",
            "yes" if evidence.strip() else "no",
            reference or "none",
            "yes" if actions_json.strip() not in {"", "[]"} else "no",
        )
        if self._conversation.user_speaking:
            # The provider finalized this transcript while local VAD still hears
            # the owner: it may be one part of a longer utterance. Nothing runs,
            # and no human verification is requested, until the utterance ends.
            held_started = time.perf_counter()
            admission = await self._await_complete_utterance(is_current)
            LOGGER.info(
                "Hands admission held for an unfinished utterance | outcome=%s | "
                "waited_ms=%.0f | generation=%s | activity_epoch=%s",
                admission,
                (time.perf_counter() - held_started) * 1000,
                generation,
                activity_epoch,
            )
            if admission == "superseded":
                result = self._superseded_result(
                    "a continuation of this utterance replaced this computer goal"
                )
                result["goal"] = turn.text
                result["canonical_user_turn_id"] = turn.turn_id
                self._remember_outcome(generation, result)
                return result
        result = await self._execute_claimed(
            turn=turn,
            generation=generation,
            activity_epoch=activity_epoch,
            is_current=is_current,
            ledger=ledger,
            action_log=action_log,
            operation_hint=operation_hint,
            parameters_json=parameters_json,
            evidence=evidence,
            reference=reference,
            actions_json=actions_json,
            total_started=total_started,
            claim_ms=claim_ms,
        )
        if self._orchestrator is None and is_current():
            result = self._hand_to_operator(
                result, ledger, turn.text, operation_hint, parameters_json
            )
        self._record_app_outcomes(
            generation, None if self._orchestrator is not None else ledger
        )
        self._note_desktop_lifecycle(action_log)
        self._record_context(generation, turn.text, action_log)
        if interactive_ui_enabled():
            # A refusal that ran nothing leaves the verified desktop unchanged;
            # every later action revalidates window, process and selector anyway.
            ran_nothing = result.get("execution_outcome") in {
                "not_started",
                "no_effect",
            }
            if not is_current() or (not result.get("ok") and not ran_nothing):
                self._interactive_desktop.clear()
            elif result.get("completion_mode") != "interactive_ui":
                self._interactive_desktop.remember_open(
                    generation, turn.text, action_log
                )
        self._remember_outcome(generation, result)
        return result

    @staticmethod
    def _operator_free() -> bool:
        from jarvis.operator.service import operator_service

        service = operator_service()
        return service is not None and not service.busy()

    def _hand_to_operator(
        self,
        result: dict[str, object],
        ledger: list[CapabilityResult],
        said: str,
        operation_hint: str,
        parameters_json: str,
    ) -> dict[str, object]:
        """Let the operator try when a quick app command found no app or window."""

        from jarvis.operator.handoff import handoff_for
        from jarvis.operator.service import operator_service

        service = operator_service()
        if service is None or service.busy() or not is_single_request(said):
            return result
        command = parse_canonical_command(said)
        if command is not None and command.kind == "action":
            operation, app = command.operation, command.parameters.get("app")
        elif command is None:
            operation = operation_hint
            try:
                app = _decode_fast_parameters(parameters_json).get("app")
            except (TypeError, ValueError):
                app = None
            if not name_in(str(app or ""), said):
                # The model's guess, not the owner's words: "kar rahe ho kya?"
                # must never become "close an app" (owner PC, 26 Dec 2026).
                return result
        else:
            return result
        handoff = handoff_for(
            result, ledger, operation=str(operation or ""), app=app, said=said
        )
        if handoff is None or not service.start(said, handoff=handoff).get("ok"):
            return result
        LOGGER.info("Hands handed to the operator | operation=%s", operation)
        return {
            "ok": False,
            "status": "handed_to_operator",
            "quick_status": result.get("status"),
            "execution_outcome": "not_started",
            "completion_mode": result.get("completion_mode") or "planner",
            "canonical_user_turn_id": result.get("canonical_user_turn_id"),
            "guidance": (
                "The quick way did not find the app, so the operator is now trying "
                "another way. Say only, in the user's language, that you will try "
                "another way. It is NOT done yet: never claim it is, and do not call "
                "a tool again. The operator speaks its question or the result itself."
            ),
        }

    def _domain_of(self, operation: str) -> str:
        registry = getattr(self._runtime, "hands_registry", None)
        item = registry.operation(operation) if registry is not None else None
        return item.domain.value if item is not None else ""

    def _record_context(self, generation: int, source_text: str, action_log) -> None:
        actions: list[ExecutedAction] = []
        for operation, parameters, result in action_log:
            app = result.data.get("app") if isinstance(result.data, dict) else None
            identity = (
                {
                    key: str(app[key])
                    for key in ("display_name", "app_id")
                    if isinstance(app, dict) and app.get(key)
                }
                if isinstance(app, dict)
                else {}
            )
            actions.append(
                ExecutedAction(
                    operation=str(operation),
                    parameters=dict(parameters),
                    ok=bool(result.ok),
                    verified=bool(result.data.get("verification_passed", result.ok)),
                    identity=identity,
                )
            )
        self._context.record(
            generation=generation,
            source_text=source_text,
            actions=actions,
            domain_of=self._domain_of,
        )

    async def _execute_claimed(
        self,
        *,
        turn: ConversationTurn,
        generation: int,
        activity_epoch: int,
        is_current,
        ledger: list[CapabilityResult],
        action_log: list,
        operation_hint: str,
        parameters_json: str,
        evidence: str,
        reference: str,
        actions_json: str,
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

            turn, joined_fragments = self._join_unexecuted_fragments(turn)
            orchestrator = self._build_orchestrator(
                is_current, ledger=ledger, action_log=action_log
            )
            # An injected orchestrator does not execute through this ledger.
            governed_ledger = None if self._orchestrator is not None else ledger
            recent_user_turns = self._recent_user_turns(turn, exclude=joined_fragments)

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
            context_grounding_text = ""
            if command is not None and command.kind == "contextual_close":
                resolution = self._context.resolve(
                    generation=generation,
                    operation="close_app",
                    parameters={"app": "it"},
                    reference="previous_target",
                    domain_of=self._domain_of,
                )
                if resolution.kind != "resolved":
                    LOGGER.info(
                        "Hands contextual target not resolved; clarifying | reason=%s",
                        resolution.reason,
                    )
                    result = self._clarification(
                        resolution.question or _CLOSE_TARGET_QUESTION,
                        "the app to close is not unambiguous",
                        turn,
                    )
                    self._log_goal_latency(
                        "canonical_clarification", total_started, claim_ms
                    )
                    return result
                operation_hint = "close_app"
                parameters_json = json.dumps(resolution.parameters)
                transcript_admitted = True
                completion_mode = "canonical_context"
                context_grounding_text = resolution.grounding_text
                if resolution.identity.get("app_id"):
                    verified_identity = dict(resolution.identity)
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

            if command is None and isinstance(orchestrator, VoiceHandsOrchestrator):
                try:
                    direct = direct_proposal(actions_json)
                except ValueError as exc:
                    return self._clarification(str(exc), str(exc), turn)
                if direct is not None:
                    if operation_hint:
                        return self._clarification(
                            "Please give one direct UI instruction.",
                            "conflicting direct UI operation hints",
                            turn,
                        )
                    try:
                        direct_result = await execute_interactive_ui(
                            orchestrator,
                            self._interactive_desktop,
                            session_id=self._conversation.session_id,
                            generation=generation,
                            transcript=turn.text,
                            proposal=direct,
                            is_current=is_current,
                        )
                    except HandsGoalSuperseded as exc:
                        direct_result = self._superseded_result(str(exc), ledger)
                    except CapabilityOutcomeUnknown as exc:
                        direct_result = self._outcome_unknown_result(exc)
                    if not is_current():
                        direct_result = _superseded_execution(
                            direct_result, governed_ledger
                        )
                    direct_result["canonical_user_turn_id"] = turn.turn_id
                    self._log_goal_latency("interactive_ui", total_started, claim_ms)
                    return direct_result

            if (
                command is None
                and not is_chrome_tab_goal(turn.text)
                and isinstance(orchestrator, VoiceHandsOrchestrator)
            ):
                proposal_result = await self._execute_live_proposals(
                    orchestrator=orchestrator,
                    turn=turn,
                    generation=generation,
                    recent_user_turns=recent_user_turns,
                    is_current=is_current,
                    ledger=ledger,
                    governed_ledger=governed_ledger,
                    operation_hint=operation_hint,
                    parameters_json=parameters_json,
                    evidence=evidence,
                    reference=reference,
                    actions_json=actions_json,
                )
                if proposal_result is not None:
                    proposal_result["canonical_user_turn_id"] = turn.turn_id
                    self._log_goal_latency(
                        str(proposal_result.get("completion_mode") or "live_proposal"),
                        total_started,
                        claim_ms,
                    )
                    return proposal_result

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
                            context_grounding_text=context_grounding_text,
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

            redirect = await self._in_app_redirect(
                turn=turn,
                operation_hint=operation_hint,
                parameters_json=parameters_json,
                actions_json=actions_json,
            )
            if redirect is not None:
                self._log_goal_latency("in_app_redirect", total_started, claim_ms)
                return redirect

            unknown_app = str(getattr(orchestrator, "fast_target_error", ""))
            if (
                command is not None
                and command.kind == "action"
                and unknown_app.startswith(UNGROUNDED)
                and self._operator_free()
            ):
                # A plain app command with a name JARVIS does not know. The Hands
                # planner can only ask back, after two cloud calls (owner PC,
                # 26 Dec 2026: 12 s, then a timeout); the operator can find out.
                self._log_goal_latency("unknown_app_name", total_started, claim_ms)
                return self._clarification(_TARGET_QUESTION, unknown_app, turn)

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
                        _planning_reason(failure_kind, exc)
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
