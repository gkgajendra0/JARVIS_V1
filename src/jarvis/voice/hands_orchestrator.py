"""Voice-specific grounding and latency policy for natural JARVIS Hands requests.

The core Hands orchestrator remains deliberately strict for programmatic callers. Voice
transcripts add two production concerns: speech providers may transliterate values across
scripts, and interactive computer control must avoid unnecessary cloud round trips. This
module therefore keeps the same canonical grounding/Authority path while adding risk-aware
speech normalization, deterministic completion for verified single-step goals, per-stage
latency telemetry, and earlier escalation when structured UIA repeatedly fails to verify.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from dataclasses import replace
from typing import Any

from jarvis.authority.types import ActionOrigin
from jarvis.capabilities.models import CapabilityStatus
from jarvis.hands.contracts import PlannedAction, PlannerTurn
from jarvis.hands.entities import EntityResolutionError
from jarvis.hands.orchestrator import (
    GroundingContext,
    HandsOrchestrationError,
    HandsOrchestrator,
    TargetClarificationNeeded,
    UngroundedUIEvidence,
    observed_selectors,
)
from jarvis.hands.planner import HandsRouteGroup
from jarvis.voice import goal_completion
from jarvis.voice.atomic_worker import run_atomic_worker

LOGGER = logging.getLogger(__name__)

_VOICE_MAX_ACTIONS = 8
_TARGET_QUESTION = "Which app or item do you mean?"
_MAX_OBSERVED_UI_CHARS = 24_000


# What a bare level ("set it to fifty") refers to must be named - in the latest
# turn, or in a recent turn the latest one explicitly refers back to. Generic
# quantity words (not application vocabulary).
_LEVEL_SUBJECTS = {
    "set_master_volume": re.compile(
        r"volume|valium|sound|audio|loud|quiet|mute|awaaz|aawaz|awaz|avaz|आवाज|आवाज़|"
        r"वॉल्यूम|वॉल्युम|والیم|آواز",
        re.IGNORECASE,
    ),
    "set_display_brightness": re.compile(
        r"bright|dim|dark|screen|display|monitor|ब्राइटनेस|स्क्रीन|रोशनी",
        re.IGNORECASE,
    ),
}
_LEVEL_QUESTION = "Do you mean the volume or the screen brightness, and to what level?"


def _require_level_subject(operation: str, context: GroundingContext) -> None:
    from jarvis.hands.multilingual import has_contextual_reference, romanize

    pattern = _LEVEL_SUBJECTS.get(operation)
    if pattern is None:
        return
    latest = context.latest_user_text
    if pattern.search(latest) or pattern.search(romanize(latest)):
        return
    if has_contextual_reference(context.latest_user_text) and any(
        pattern.search(text) for text in context.recent_user_texts[-2:]
    ):
        return
    raise TargetClarificationNeeded(
        _LEVEL_QUESTION,
        "the level's target (volume or brightness) is not named by the user",
    )


def _observed_ui_text(observations: list[dict[str, Any]]) -> str:
    """Live UI evidence of this goal for selector/accelerator grounding."""

    import json

    parts = [
        json.dumps(item.get("data"), ensure_ascii=False, default=str)
        for item in observations
        if item.get("operation") in {"execute_windows_plan", "list_windows"}
    ]
    return " ".join(parts)[-_MAX_OBSERVED_UI_CHARS:]


_UIA_UNVERIFIED_BEFORE_VISUAL = 2
_MAX_NO_EFFECT_RECOVERIES = 1


def _pending_ui_requirement(ledger, assessment, app) -> bool:
    """An unmet UI requirement that may act inside ``app`` (target-less or same)."""

    if not ledger:
        return False
    unmet = set(assessment.unsatisfied_parts)
    name = str(app or "").casefold().strip()
    for requirement in ledger:
        if (
            requirement.span not in unmet
            or requirement.operation != "execute_windows_plan"
        ):
            continue
        targets = {str(requirement.target or "").casefold()} | {
            str(item).casefold() for item in requirement.app_names
        }
        if requirement.target is None or name in targets:
            return True
    return False


def _bounded_log_reason(reason: object, *, max_chars: int = 240) -> str:
    text = " ".join(str(reason or "-").split())
    return text[:max_chars] or "-"


_SEMANTIC_EVIDENCE_OPERATIONS = frozenset(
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
        "list_windows",
        "focus_window",
        "maximize_window",
        "minimize_window",
        "restore_window",
        "move_window_to_next_monitor",
        "open_app",
        "close_app",
        "execute_windows_plan",
        "execute_visual_desktop_task",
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

_SEMANTIC_NUMERIC_FIELDS = {
    "set_master_volume": "percent",
    "set_display_brightness": "percent",
}

# Speech providers sometimes render English number words phonetically in the detected
# script. These values are derived from the canonical transcript itself; they are never
# supplied by the planner. The core number-parser path remains first choice for ordinary
# English/digits. This is only a deterministic fallback for common Hinglish/Urdu speech
# transliterations and common Hindi tens.
_PHONETIC_NUMBER_WORDS: dict[str, int] = {
    # Devanagari phonetic English and common Hindi forms.
    "जीरो": 0,
    "ज़ीरो": 0,
    "वन": 1,
    "टू": 2,
    "थ्री": 3,
    "फोर": 4,
    "फ़ोर": 4,
    "फाइव": 5,
    "सिक्स": 6,
    "सेवन": 7,
    "एट": 8,
    "नाइन": 9,
    "टेन": 10,
    "इलेवन": 11,
    "ट्वेल्व": 12,
    "थर्टीन": 13,
    "फोर्टीन": 14,
    "फिफ्टीन": 15,
    "सिक्सटीन": 16,
    "सेवेंटीन": 17,
    "एटीन": 18,
    "नाइन्टीन": 19,
    "ट्वेंटी": 20,
    "ट्वेन्टी": 20,
    "थर्टी": 30,
    "फोर्टी": 40,
    "फॉर्टी": 40,
    "फिफ्टी": 50,
    "सिक्सटी": 60,
    "सेवेंटी": 70,
    "सेवंटी": 70,
    "एटी": 80,
    "एइटी": 80,
    "नाइन्टी": 90,
    "हंड्रेड": 100,
    "सौ": 100,
    "दस": 10,
    "बीस": 20,
    "तीस": 30,
    "चालीस": 40,
    "पचास": 50,
    "साठ": 60,
    "सत्तर": 70,
    "अस्सी": 80,
    "नब्बे": 90,
    "पच्चीस": 25,
    "पैंतीस": 35,
    "पैंतालीस": 45,
    "पचपन": 55,
    "पैंसठ": 65,
    "पचहत्तर": 75,
    "पचासी": 85,
    "पंचानवे": 95,
    # Perso-Arabic phonetic English commonly emitted for Urdu/Hinglish speech.
    "زیرو": 0,
    "زيرو": 0,
    "ون": 1,
    "ٹو": 2,
    "تو": 2,
    "تھری": 3,
    "فور": 4,
    "فائیو": 5,
    "فایو": 5,
    "سکس": 6,
    "سیون": 7,
    "ایٹ": 8,
    "نائن": 9,
    "ٹین": 10,
    "الیون": 11,
    "ٹویلو": 12,
    "تھرٹین": 13,
    "فورٹین": 14,
    "ففٹین": 15,
    "سکسٹین": 16,
    "سیونٹین": 17,
    "ایٹین": 18,
    "نائنٹین": 19,
    "ٹوئنٹی": 20,
    "ٹونٹی": 20,
    "تھرٹی": 30,
    "فورٹی": 40,
    "ففٹی": 50,
    "سکسٹی": 60,
    "سیونٹی": 70,
    "ایٹی": 80,
    "نائنٹی": 90,
    "ہنڈرڈ": 100,
}


def _unicode_word_char(value: str) -> bool:
    if not value:
        return False
    return value.isalpha() or unicodedata.category(value).startswith("M")


def _phonetic_number_matches(text: str) -> tuple[tuple[int, int, int], ...]:
    """Return boundary-safe transcript matches as (start, end, numeric value)."""

    source = str(text).casefold()
    matches: list[tuple[int, int, int]] = []
    for word, numeric in _PHONETIC_NUMBER_WORDS.items():
        offset = 0
        while True:
            start = source.find(word, offset)
            if start < 0:
                break
            end = start + len(word)
            before = source[start - 1] if start > 0 else ""
            after = source[end] if end < len(source) else ""
            if not _unicode_word_char(before) and not _unicode_word_char(after):
                matches.append((start, end, numeric))
            offset = start + 1

    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    deduplicated: list[tuple[int, int, int]] = []
    occupied_until = -1
    for match in matches:
        if match[0] < occupied_until:
            continue
        deduplicated.append(match)
        occupied_until = match[1]
    return tuple(deduplicated)


def _compose_number_run(values: list[int]) -> float:
    current = 0
    for number in values:
        if number == 100:
            current = max(current, 1) * 100
        else:
            current += number
    return float(current)


def _phonetic_numeric_values(text: str) -> tuple[float, ...]:
    source = str(text).casefold()
    matches = _phonetic_number_matches(source)
    if not matches:
        return ()

    values: list[float] = []
    run: list[int] = []
    last_end: int | None = None
    for start, end, numeric in matches:
        if last_end is not None:
            separator = source[last_end:start]
            if run and any(_unicode_word_char(char) for char in separator):
                values.append(_compose_number_run(run))
                run = []
        run.append(numeric)
        last_end = end
    if run:
        values.append(_compose_number_run(run))
    return tuple(values)


def _phonetic_number_grounded(value: object, text: str) -> bool:
    try:
        expected = float(value)
    except (TypeError, ValueError):
        return False
    return any(
        abs(expected - candidate) < 0.001
        for candidate in _phonetic_numeric_values(text)
    )


class VoiceHandsOrchestrator(HandsOrchestrator):
    """Hands orchestrator optimized for realtime speech while preserving Authority."""

    def _normalize_action(
        self,
        action: PlannedAction,
        context: GroundingContext,
    ):
        normalized_action = action
        if action.operation in _SEMANTIC_EVIDENCE_OPERATIONS:
            normalized_action = replace(action, evidence=context.latest_user_text)

        try:
            return super()._normalize_action(normalized_action, context)
        except HandsOrchestrationError as exc:
            field = _SEMANTIC_NUMERIC_FIELDS.get(action.operation)
            if field is None or "percentage is not grounded" not in str(exc):
                raise
            value = action.parameters.get(field)
            if value is None or not _phonetic_number_grounded(
                value, context.latest_user_text
            ):
                raise
            semantic_context = GroundingContext(
                latest_user_text=f"{context.latest_user_text} {float(value):g}",
                recent_user_texts=context.recent_user_texts,
            )
            return super()._normalize_action(normalized_action, semantic_context)

    @staticmethod
    def _with_visual_candidate(candidates, route_groups):
        if any(item.operation == "execute_visual_desktop_task" for item in candidates):
            return candidates
        visual = next(
            (group for group in route_groups if group.key == "visual_fallback"),
            None,
        )
        return (*candidates, *visual.operations) if visual is not None else candidates

    def _success_payload(
        self,
        *,
        goal: str,
        selected: tuple[str, ...],
        results,
        entity_trace: list[dict[str, str]],
        observations: list[dict[str, Any]],
        completion_mode: str,
    ) -> dict[str, object]:
        return {
            "ok": True,
            "status": "succeeded",
            "goal": goal,
            "completed_steps": len(results),
            "route_groups": list(selected),
            "results": [self._result_payload(item) for item in results],
            "entity_trace": entity_trace,
            "observations": observations,
            "completion_mode": completion_mode,
            "step_outcomes": [
                {"operation": item.operation, "status": item.status.value}
                for item in results
            ],
        }

    @staticmethod
    def _hinted_route_group(
        route_hint: str, route_groups: tuple[HandsRouteGroup, ...]
    ) -> str | None:
        hint = str(route_hint or "").strip()
        if not hint or hint == "planner":
            return None
        owners = [
            group.key
            for group in route_groups
            if any(item.operation == hint for item in group.operations)
        ]
        return owners[0] if len(owners) == 1 else None

    async def execute_goal(
        self,
        *,
        session_id: str,
        goal: str,
        recent_user_turns: tuple[str, ...] = (),
        route_hint: str = "",
    ) -> dict[str, object]:
        """Execute one voice goal with fewer serial planner calls on verified fast cases.

        ``route_hint`` is the realtime model's operation hint for a goal the caller
        has established is ONE request (no conjunction, no extra clause). It only
        selects which route group's typed candidates the planner sees, replacing the
        separate routing call; the planner still plans from the whole canonical goal
        and every grounding/Authority/postcondition check is unchanged. If the planner
        asks for clarification under that narrowed set, routing runs once in full.
        """

        total_started = time.perf_counter()
        latest = str(goal).strip()
        if not latest:
            raise HandsOrchestrationError(
                "Hands requires a non-empty accepted USER goal"
            )
        context = GroundingContext(latest, recent_user_turns)
        available = self._available_operations()
        route_groups = self._route_groups(available)
        if not route_groups:
            raise HandsOrchestrationError(
                "no executable Hands capabilities are available"
            )

        route_started = time.perf_counter()
        hinted_group = self._hinted_route_group(route_hint, route_groups)
        route_source = "hint" if hinted_group is not None else "semantic"
        if hinted_group is not None:
            selected = (hinted_group,)
        else:
            selected = await self._planner.route(
                goal=latest,
                recent_user_turns=recent_user_turns,
                route_groups=route_groups,
            )
        route_ms = (time.perf_counter() - route_started) * 1000
        candidates = self._candidate_operations(selected, route_groups)
        if not candidates:
            raise HandsOrchestrationError(
                "Hands routing produced no executable operations"
            )

        LOGGER.info(
            "Hands semantic route | provider=%s | model=%s | groups=%s | candidates=%s | "
            "route_ms=%.1f | route_source=%s",
            self._planner.provider_name,
            self._planner.model_name,
            ",".join(selected),
            ",".join(item.operation for item in candidates),
            route_ms,
            route_source,
        )

        observations: list[dict[str, Any]] = []
        results = []
        executed: list[goal_completion.ExecutedStep] = []
        entity_trace: list[dict[str, str]] = []
        attempted: dict[str, bool] = {}
        unverified_uia = 0
        structured_stagnation_escalated = False
        ungrounded_ui = 0
        completion_rejected = False
        resolver = getattr(self, "_app_resolver", None)
        # Requirement ledger: deterministic when every clause is derivable, else
        # the planner's first-turn decomposition (validated against the
        # transcript). Without one, success is never reported.
        ledger = goal_completion.transcript_ledger(latest, resolver)
        refused_actions = 0
        ledger_rejections: set[str] = set()
        # JARVIS-initiated read-only UI observation, run instead of a planner
        # call (it saves a round trip and gives the planner real selectors).
        forced: PlannedAction | None = None
        observed_apps: set[str] = set()
        no_effect_recoveries = 0

        def observe(app: object, evidence: str, why: str) -> PlannedAction | None:
            key = str(app or "").casefold().strip()
            if not key or not any(
                item.operation == "execute_windows_plan" for item in candidates
            ):
                return None
            LOGGER.info("Hands UI observation scheduled | reason=%s", why)
            return PlannedAction(
                operation="execute_windows_plan",
                parameters={"app": str(app), "plan": [{"action": "inspect"}]},
                evidence=evidence,
            )

        def stopped(status: str, reason: str, *, failed_operation: str | None = None):
            return self._stopped_payload(
                status=status,
                goal=latest,
                selected=selected,
                executed=executed,
                results=results,
                entity_trace=entity_trace,
                observations=observations,
                targets=ledger,
                reason=reason,
                failed_operation=failed_operation,
            )

        def finished(assessment, mode: str):
            if assessment.verified:
                payload = self._success_payload(
                    goal=latest,
                    selected=selected,
                    results=results,
                    entity_trace=entity_trace,
                    observations=observations,
                    completion_mode=mode,
                )
                LOGGER.info(
                    "Hands goal latency | completion=%s | requirements=%s | steps=%s | "
                    "total_ms=%.1f",
                    mode,
                    assessment.requirement_count,
                    len(results),
                    (time.perf_counter() - total_started) * 1000,
                )
                return payload
            LOGGER.info(
                "Hands goal performed but not independently verified | "
                "unverified_parts=%s | steps=%s",
                len(assessment.unverified_parts),
                len(results),
            )
            return stopped(
                "unverified",
                "every requested part was performed, but the result of: "
                + "; ".join(assessment.unverified_parts)
                + " could not be independently confirmed",
            )

        for step_number in range(1, _VOICE_MAX_ACTIONS + 1):
            forced_step = forced is not None
            if forced is not None:
                decision = PlannerTurn(action=forced)
                forced = None
            else:
                plan_started = time.perf_counter()
                decision = await self._planner.next_action(
                    goal=latest,
                    recent_user_turns=recent_user_turns,
                    candidate_operations=candidates,
                    observations=tuple(observations),
                )
                plan_ms = (time.perf_counter() - plan_started) * 1000
                LOGGER.info(
                    "Hands planning latency | step=%s | elapsed_ms=%.1f",
                    step_number,
                    plan_ms,
                )

            if (
                decision.clarification_question is not None
                and route_source == "hint"
                and not results
            ):
                # The narrowed candidate set may be why the planner is unsure: run
                # full semantic routing once instead of asking the user.
                route_source = "semantic_after_hint"
                selected = await self._planner.route(
                    goal=latest,
                    recent_user_turns=recent_user_turns,
                    route_groups=route_groups,
                )
                candidates = self._candidate_operations(selected, route_groups)
                if not candidates:
                    raise HandsOrchestrationError(
                        "Hands routing produced no executable operations"
                    )
                LOGGER.info(
                    "Hands route widened after hint clarification | groups=%s",
                    ",".join(selected),
                )
                continue
            if decision.clarification_question is not None:
                payload = {
                    "ok": False,
                    "status": "clarification_required",
                    "goal": latest,
                    "clarification_question": decision.clarification_question,
                    "completed_steps": len(results),
                    "route_groups": list(selected),
                    "observations": observations,
                }
                if results:
                    payload.update(self._step_report(executed, ledger, latest))
                return payload
            if decision.requirements:
                ledger, rejection = self._accept_ledger(
                    ledger,
                    decision.requirements,
                    latest=latest,
                    candidates=candidates,
                    resolver=resolver,
                )
                if rejection == "ambiguous_target":
                    payload = {
                        "ok": False,
                        "status": "clarification_required",
                        "goal": latest,
                        "clarification_question": _TARGET_QUESTION,
                        "completed_steps": len(results),
                        "route_groups": list(selected),
                    }
                    if results:
                        payload.update(self._step_report(executed, ledger, latest))
                    return payload
                if rejection and rejection not in ledger_rejections:
                    ledger_rejections.add(rejection)
                    observations.append(
                        {
                            "step": step_number,
                            "operation": "requirement_check",
                            "status": "rejected",
                            "ok": False,
                            "verified": False,
                            "reason": f"goal_requirements rejected: {rejection}",
                            "data": {},
                        }
                    )
            if decision.goal_complete:
                if not results:
                    raise HandsOrchestrationError(
                        "planner claimed goal completion without any verified execution"
                    )
                assessment = goal_completion.assess(ledger, executed)
                if assessment.complete and assessment.has_ledger:
                    return finished(assessment, "planner_confirmed")
                LOGGER.info(
                    "Hands completion claim checked | accepted=False | ledger=%s | "
                    "unsatisfied_parts=%s | unaddressed_targets=%s | "
                    "already_rejected=%s",
                    assessment.has_ledger,
                    len(assessment.unsatisfied_parts),
                    len(assessment.unaddressed_targets),
                    completion_rejected,
                )
                if not completion_rejected:
                    completion_rejected = True
                    observations.append(assessment.observation(step_number))
                    continue
                # Any unresolved requirement - or no requirement set at all -
                # prevents success, however often completion is claimed.
                if not assessment.has_ledger:
                    return stopped(
                        "unverified",
                        "the requested parts of the goal could not be established, "
                        "so completion could not be independently verified",
                    )
                return stopped(
                    "incomplete",
                    "Not every requested part was verified: "
                    + "; ".join(
                        (
                            *assessment.unsatisfied_parts,
                            *assessment.unaddressed_targets,
                        )
                    ),
                )

            action = decision.action
            if action is None:
                raise HandsOrchestrationError(
                    "planner returned neither an action, clarification, nor completion"
                )

            step_context = GroundingContext(
                context.latest_user_text,
                context.recent_user_texts,
                observed_ui_text=_observed_ui_text(observations),
                observed_selectors=observed_selectors(observations),
            )
            try:
                # Planner path only: transcript-derived and verified-context paths
                # carry their own subject; a planner may guess one.
                _require_level_subject(action.operation, step_context)
                normalized = await asyncio.to_thread(
                    self._normalize_action,
                    action,
                    step_context,
                )
            except UngroundedUIEvidence as exc:
                ungrounded_ui += 1
                LOGGER.info(
                    "Hands UI evidence missing; planner must observe first | "
                    "operation=%s | count=%s",
                    action.operation,
                    ungrounded_ui,
                )
                app_key = str(action.parameters.get("app") or "").casefold().strip()
                if (
                    ungrounded_ui < 2
                    and action.operation == "execute_windows_plan"
                    and app_key not in observed_apps
                ):
                    # Observe the app now instead of asking the planner to.
                    forced = observe(
                        action.parameters.get("app"),
                        action.evidence,
                        "ungrounded_ui_target",
                    )
                if ungrounded_ui >= 2:
                    return stopped(
                        "failed",
                        "the planner kept proposing UI targets that were never "
                        "observed; nothing unverified was executed",
                        failed_operation=action.operation,
                    )
                observations.append(
                    {
                        "step": step_number,
                        "operation": action.operation,
                        "status": "invalid",
                        "ok": False,
                        "verified": False,
                        "reason": str(exc),
                        "data": {},
                    }
                )
                continue
            except TargetClarificationNeeded as exc:
                payload = {
                    "ok": False,
                    "status": "clarification_required",
                    "goal": latest,
                    "clarification_question": exc.question,
                    "reason": str(exc),
                    "completed_steps": len(results),
                    "route_groups": list(selected),
                }
                if results:
                    payload.update(self._step_report(executed, ledger, latest))
                return payload
            except EntityResolutionError as exc:
                # Ambiguous or conflicting target: ask, never guess.
                LOGGER.info("Hands target not uniquely grounded; clarifying | %s", exc)
                payload = {
                    "ok": False,
                    "status": "clarification_required",
                    "goal": latest,
                    "clarification_question": (
                        f"Do you mean {exc.suggestion}? Please say the app's name."
                        if exc.suggestion
                        else _TARGET_QUESTION
                    ),
                    "reason": str(exc),
                    "completed_steps": len(results),
                    "route_groups": list(selected),
                }
                if results:
                    payload.update(self._step_report(executed, ledger, latest))
                return payload
            except HandsOrchestrationError as exc:
                # A planner action the governance layer refused (e.g. typed text or
                # a verification value the user never said). Nothing ran for it.
                refused_actions += 1
                LOGGER.info(
                    "Hands planned action refused by grounding | operation=%s | "
                    "count=%s",
                    action.operation,
                    refused_actions,
                )
                if refused_actions >= 2 or not results:
                    if not results:
                        raise
                    # Work already done must be reported truthfully, not lost
                    # behind an exception.
                    return stopped(
                        "failed",
                        f"a later step was refused ({exc}); it was not executed",
                        failed_operation=action.operation,
                    )
                observations.append(
                    {
                        "step": step_number,
                        "operation": action.operation,
                        "status": "invalid",
                        "ok": False,
                        "verified": False,
                        "reason": str(exc),
                        "data": {},
                    }
                )
                continue
            action_fingerprint = self._action_fingerprint(
                normalized.operation, normalized.parameters
            )
            if action_fingerprint in attempted and not forced_step:
                if (
                    normalized.operation == "execute_windows_plan"
                    and not structured_stagnation_escalated
                ):
                    escalated_candidates = self._with_visual_candidate(
                        candidates, route_groups
                    )
                    visual_available = any(
                        item.operation == "execute_visual_desktop_task"
                        for item in escalated_candidates
                    )
                    if visual_available:
                        candidates = tuple(
                            item
                            for item in escalated_candidates
                            if item.operation != "execute_windows_plan"
                        )
                        structured_stagnation_escalated = True
                        LOGGER.info(
                            "Hands structured UI stagnation | repeated_action=True | "
                            "structured_ui_removed=True | visual_fallback=True"
                        )
                        continue
                previously_ok = attempted[action_fingerprint]
                LOGGER.info(
                    "Hands repeated action refused | operation=%s | previous_ok=%s",
                    normalized.operation,
                    previously_ok,
                )
                return stopped(
                    "failed",
                    "the same action was proposed again after it "
                    + ("already ran" if previously_ok else "failed")
                    + "; it was not repeated",
                    failed_operation=normalized.operation,
                )
            entity_trace.extend(normalized.entity_trace)
            LOGGER.info(
                "Hands planned action | step=%s | operation=%s | parameter_keys=%s | "
                "entity_refs=%s | ledger_requirements=%s",
                step_number,
                normalized.operation,
                ",".join(sorted(normalized.parameters)),
                len(normalized.entity_trace),
                len(ledger or ()),
            )

            execute_started = time.perf_counter()
            result = await run_atomic_worker(
                self._runtime.execute_operation,
                session_id=session_id,
                operation=normalized.operation,
                parameters=normalized.parameters,
                origin=ActionOrigin.DIRECT_USER,
            )
            execute_ms = (time.perf_counter() - execute_started) * 1000
            results.append(result)
            # Only an executor that reports no explicit verification needs its
            # side-effect profile (validation-only prepare) to classify a read.
            read_only = (
                "verification_passed" not in result.data
                and result.ok
                and await asyncio.to_thread(self._read_only, session_id, normalized)
            )
            executed.append(
                goal_completion.ExecutedStep(
                    normalized, result, action.evidence, read_only=bool(read_only)
                )
            )
            if not forced_step:
                # JARVIS's own read-only observations never count as a repeated
                # planner action (a later planner inspect stays allowed).
                attempted[action_fingerprint] = bool(result.ok)
            observation = self._observation(
                normalized,
                result,
                step_number=step_number,
            )
            observations.append(observation)
            verified = bool(observation["verified"])
            LOGGER.info(
                "Hands execution observation | step=%s | operation=%s | status=%s | "
                "ok=%s | verified=%s | reason=%s | execution_ms=%.1f",
                step_number,
                normalized.operation,
                result.status.value,
                result.ok,
                verified,
                _bounded_log_reason(result.reason),
                execute_ms,
            )

            if normalized.operation == "execute_windows_plan" and observation.get(
                "ui_elements"
            ):
                observed_apps.add(
                    str(normalized.parameters.get("app") or "").casefold()
                )
            if result.ok:
                assessment = goal_completion.assess(ledger, executed)
                if self._planner_free_completion(latest, executed[-1], assessment):
                    # Every requirement is matched by an executed effect: no
                    # further inference (verified -> success, else unverified).
                    return finished(assessment, "deterministic_verified_terminal")
                app = normalized.parameters.get("app")
                if (
                    normalized.operation in {"open_app", "focus_window"}
                    and verified
                    and str(app or "").casefold() not in observed_apps
                    and _pending_ui_requirement(ledger, assessment, app)
                ):
                    # The next part acts inside this app: observe it now (read
                    # only) so the planner's next turn has executable selectors.
                    forced = observe(app, action.evidence, "pending_ui_requirement")

            if normalized.operation == "execute_windows_plan":
                if verified:
                    unverified_uia = 0
                else:
                    unverified_uia += 1
                    if unverified_uia >= _UIA_UNVERIFIED_BEFORE_VISUAL:
                        candidates = self._with_visual_candidate(
                            candidates, route_groups
                        )
                        visual_available = any(
                            item.operation == "execute_visual_desktop_task"
                            for item in candidates
                        )
                        if visual_available:
                            candidates = tuple(
                                item
                                for item in candidates
                                if item.operation != "execute_windows_plan"
                            )
                            LOGGER.info(
                                "Hands UIA escalation | unverified_attempts=%s | "
                                "structured_ui_removed=True | visual_fallback=True",
                                unverified_uia,
                            )

            if result.ok:
                continue
            if result.status in {
                CapabilityStatus.INVALID,
                CapabilityStatus.UNAVAILABLE,
            }:
                if "app_ui" in selected:
                    candidates = self._with_visual_candidate(candidates, route_groups)
                continue
            if (
                normalized.operation == "execute_windows_plan"
                and result.data.get("effect") == "none"
                and no_effect_recoveries < _MAX_NO_EFFECT_RECOVERIES
            ):
                # winapp failed BEFORE acting (e.g. element_not_found) and no
                # earlier step of that plan changed anything: nothing to undo or
                # replay. Re-observe once and let the planner choose a current
                # selector. An unknown effect is never retried.
                no_effect_recoveries += 1
                failed = result.data.get("failed_step") or {}
                LOGGER.info(
                    "Hands UI step failed without effect; bounded recovery | "
                    "error_code=%s | action=%s | recovery=%s",
                    failed.get("error_code"),
                    failed.get("action"),
                    no_effect_recoveries,
                )
                forced = observe(
                    normalized.parameters.get("app"),
                    action.evidence,
                    "no_effect_failure",
                )
                if forced is not None:
                    continue
            return stopped(
                "failed",
                result.reason or result.status.value,
                failed_operation=normalized.operation,
            )

        return stopped(
            "max_steps_exceeded",
            f"Hands exceeded the bounded {_VOICE_MAX_ACTIONS}-action goal loop",
        )

    def _planner_free_completion(self, goal, step, assessment) -> bool:
        return assessment.has_ledger and assessment.complete

    def _read_only(self, session_id: str, normalized) -> bool:
        """The governed executor's own side-effect profile (no execution)."""

        from jarvis.voice.hands_scheduler import is_read_only

        profile_for = getattr(self._runtime, "side_effect_profile", None)
        if profile_for is None:
            return False
        try:
            profile = profile_for(
                session_id=session_id,
                operation=normalized.operation,
                parameters=normalized.parameters,
            )
        except Exception:  # noqa: BLE001 - unknown means "not read-only"
            return False
        return profile is not None and is_read_only(profile)

    @staticmethod
    def _accept_ledger(current, raw, *, latest, candidates, resolver):
        """Validate a planner ledger. A valid one replaces a transcript-derived
        ledger only if it is at least as complete (the cross-check already
        guarantees agreement with every deterministic part)."""

        try:
            ledger = goal_completion.build_ledger(
                latest,
                list(raw),
                candidate_operations={item.operation for item in candidates},
                resolver=resolver,
            )
        except goal_completion.LedgerError as exc:
            LOGGER.info(
                "Hands requirement ledger rejected | code=%s | part=%s | requirements=%s",
                exc.code,
                "-" if exc.index is None else exc.index + 1,
                len(raw),
            )
            return current, exc.code
        if current and (
            len(current) > len(ledger)
            # A deterministic transcript ledger is never traded for a planner one
            # of the same size (which could, e.g., relax the spoken order).
            or (
                len(current) == len(ledger)
                and all(item.source == "transcript" for item in current)
            )
        ):
            return current, None
        LOGGER.info(
            "Hands requirement ledger accepted | requirements=%s | summary=%s",
            len(ledger),
            goal_completion.ledger_summary(ledger),
        )
        return ledger, None

    @staticmethod
    def _step_report(executed, ledger, goal) -> dict[str, object]:
        assessment = goal_completion.assess(ledger, executed)
        return {
            "step_outcomes": [
                {
                    "operation": step.action.operation,
                    "status": step.result.status.value,
                    # Same effect level as the ledger: only an executor's own
                    # verification (or a read-only step) counts as verified.
                    "verified": bool(
                        step.result.ok
                        and (
                            step.result.data.get("verification_passed") is True
                            or (
                                "verification_passed" not in step.result.data
                                and step.read_only
                            )
                        )
                    ),
                }
                for step in executed
            ],
            "unsatisfied_parts": list(assessment.unsatisfied_parts),
            "unverified_parts": list(assessment.unverified_parts),
            "unaddressed_targets": list(assessment.unaddressed_targets),
            "execution_outcome": "partial"
            if any(step.result.ok for step in executed)
            else "not_completed",
        }

    def _stopped_payload(
        self,
        *,
        status,
        goal,
        selected,
        executed,
        results,
        entity_trace,
        observations,
        targets,
        reason,
        failed_operation=None,
    ) -> dict[str, object]:
        payload = {
            "ok": False,
            "status": status,
            "goal": goal,
            "completed_steps": sum(item.ok for item in results),
            "failed_operation": failed_operation,
            "reason": reason,
            "route_groups": list(selected),
            "results": [self._result_payload(item) for item in results],
            "entity_trace": entity_trace,
            "observations": observations,
        }
        payload.update(self._step_report(executed, targets, goal))
        return payload

    @staticmethod
    def _action_fingerprint(operation: str, parameters: dict[str, Any]) -> str:
        from jarvis.hands.orchestrator import _fingerprint

        return _fingerprint(operation, parameters)
