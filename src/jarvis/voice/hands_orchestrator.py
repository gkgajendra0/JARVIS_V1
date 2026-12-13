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
from jarvis.hands.contracts import PlannedAction
from jarvis.hands.entities import EntityResolutionError
from jarvis.hands.orchestrator import (
    GroundingContext,
    HandsOrchestrationError,
    HandsOrchestrator,
    TargetClarificationNeeded,
    UngroundedUIEvidence,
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

_TERMINAL_OPERATIONS_BY_GROUP: dict[str, frozenset[str]] = {
    "system_status": frozenset({"system_status", "list_processes"}),
    "audio": frozenset(
        {
            "get_master_volume",
            "set_master_volume",
            "mute_master_volume",
            "unmute_master_volume",
        }
    ),
    "media": frozenset(
        {
            "get_current_media",
            "play_media",
            "pause_media",
            "toggle_media_playback",
            "next_media",
            "previous_media",
            "stop_media",
        }
    ),
    "clipboard": frozenset(
        {"get_clipboard_text", "set_clipboard_text", "clear_clipboard"}
    ),
    "app_lifecycle": frozenset({"open_app", "close_app"}),
    "browser": frozenset({"open_chrome_tab"}),
    "windows": frozenset(
        {
            "list_windows",
            "focus_window",
            "maximize_window",
            "minimize_window",
            "restore_window",
            "move_window_to_next_monitor",
        }
    ),
    "files_read": frozenset(
        {
            "file_info",
            "list_directory",
            "list_project_files",
            "read_file",
            "read_document",
            "search_project",
        }
    ),
    "display": frozenset(
        {"list_displays", "get_display_brightness", "set_display_brightness"}
    ),
    "bluetooth": frozenset(
        {"list_bluetooth_devices", "pair_bluetooth_device", "unpair_bluetooth_device"}
    ),
    "software_discovery": frozenset({"search_software", "list_installed_software"}),
    "development_read": frozenset({"git_status", "git_active_branch"}),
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
    def _verified_terminal(operation: str, selected: tuple[str, ...]) -> bool:
        if len(selected) != 1:
            return False
        allowed = _TERMINAL_OPERATIONS_BY_GROUP.get(selected[0])
        return allowed is not None and operation in allowed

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
        targets = getattr(self, "_app_resolver", None)  # completion resolver

        def stopped(status: str, reason: str, *, failed_operation: str | None = None):
            return self._stopped_payload(
                status=status,
                goal=latest,
                selected=selected,
                executed=executed,
                results=results,
                entity_trace=entity_trace,
                observations=observations,
                targets=targets,
                reason=reason,
                failed_operation=failed_operation,
            )

        for step_number in range(1, _VOICE_MAX_ACTIONS + 1):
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
                    payload.update(self._step_report(executed, targets, latest))
                return payload
            if decision.goal_complete:
                if not results:
                    raise HandsOrchestrationError(
                        "planner claimed goal completion without any verified execution"
                    )
                latest_result = results[-1]
                latest_observation = next(
                    (
                        item
                        for item in reversed(observations)
                        if item.get("operation") != "completion_check"
                    ),
                    observations[-1],
                )
                if not latest_result.ok or not bool(latest_observation.get("verified")):
                    raise HandsOrchestrationError(
                        "planner claimed goal completion without a successful latest execution"
                    )
                assessment = goal_completion.assess(latest, executed, targets)
                if not assessment.complete:
                    LOGGER.info(
                        "Hands completion claim checked | accepted=False | "
                        "unsatisfied_parts=%s | unaddressed_targets=%s | "
                        "already_rejected=%s",
                        len(assessment.unsatisfied_parts),
                        len(assessment.unaddressed_targets),
                        completion_rejected,
                    )
                    if not completion_rejected:
                        completion_rejected = True
                        observations.append(assessment.observation(step_number))
                        continue
                    # Any unresolved requirement - a missing part OR target -
                    # prevents success, however often completion is claimed.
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
                payload = self._success_payload(
                    goal=latest,
                    selected=selected,
                    results=results,
                    entity_trace=entity_trace,
                    observations=observations,
                    completion_mode="planner_confirmed",
                )
                LOGGER.info(
                    "Hands goal latency | completion=planner_confirmed | steps=%s | total_ms=%.1f",
                    len(results),
                    (time.perf_counter() - total_started) * 1000,
                )
                return payload

            action = decision.action
            if action is None:
                raise HandsOrchestrationError(
                    "planner returned neither an action, clarification, nor completion"
                )

            step_context = GroundingContext(
                context.latest_user_text,
                context.recent_user_texts,
                observed_ui_text=_observed_ui_text(observations),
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
                    payload.update(self._step_report(executed, targets, latest))
                return payload
            except EntityResolutionError as exc:
                # Ambiguous or conflicting target: ask, never guess.
                LOGGER.info("Hands target not uniquely grounded; clarifying | %s", exc)
                payload = {
                    "ok": False,
                    "status": "clarification_required",
                    "goal": latest,
                    "clarification_question": _TARGET_QUESTION,
                    "reason": str(exc),
                    "completed_steps": len(results),
                    "route_groups": list(selected),
                }
                if results:
                    payload.update(self._step_report(executed, targets, latest))
                return payload
            action_fingerprint = self._action_fingerprint(
                normalized.operation, normalized.parameters
            )
            if action_fingerprint in attempted:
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
                "entity_refs=%s | completes_goal=%s",
                step_number,
                normalized.operation,
                ",".join(sorted(normalized.parameters)),
                len(normalized.entity_trace),
                decision.completes_goal,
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
            executed.append(
                goal_completion.ExecutedStep(normalized, result, action.evidence)
            )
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

            if result.ok and verified:
                assessment = goal_completion.assess(latest, executed, targets)
                if self._planner_free_completion(
                    latest,
                    executed[-1],
                    decision=decision,
                    assessment=assessment,
                ):
                    payload = self._success_payload(
                        goal=latest,
                        selected=selected,
                        results=results,
                        entity_trace=entity_trace,
                        observations=observations,
                        completion_mode="deterministic_verified_terminal",
                    )
                    LOGGER.info(
                        "Hands goal latency | completion=deterministic_verified_terminal | "
                        "steps=%s | total_ms=%.1f",
                        len(results),
                        (time.perf_counter() - total_started) * 1000,
                    )
                    return payload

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
            return stopped(
                "failed",
                result.reason or result.status.value,
                failed_operation=normalized.operation,
            )

        return stopped(
            "max_steps_exceeded",
            f"Hands exceeded the bounded {_VOICE_MAX_ACTIONS}-action goal loop",
        )

    def _planner_free_completion(self, goal, step, *, decision, assessment) -> bool:
        return goal_completion.deterministic_terminal(
            goal,
            step,
            planner_completes_goal=bool(getattr(decision, "completes_goal", False)),
            assessment=assessment,
        )

    @staticmethod
    def _step_report(executed, targets, goal) -> dict[str, object]:
        assessment = goal_completion.assess(goal, executed, targets)
        return {
            "step_outcomes": [
                {
                    "operation": action.operation,
                    "status": result.status.value,
                    "verified": bool(result.data.get("verification_passed", result.ok)),
                }
                for action, result, _evidence in (
                    (step.action, step.result, step.evidence) for step in executed
                )
            ],
            "unsatisfied_parts": list(assessment.unsatisfied_parts),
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
