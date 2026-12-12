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
import time
import unicodedata
from dataclasses import replace
from typing import Any

from jarvis.authority.types import ActionOrigin
from jarvis.capabilities.models import CapabilityStatus
from jarvis.hands.contracts import PlannedAction
from jarvis.hands.orchestrator import (
    GroundingContext,
    HandsOrchestrationError,
    HandsOrchestrator,
)
from jarvis.hands.planner import HandsRouteGroup
from jarvis.voice.atomic_worker import run_atomic_worker

LOGGER = logging.getLogger(__name__)

_VOICE_MAX_ACTIONS = 8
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
        entity_trace: list[dict[str, str]] = []
        attempted: set[str] = set()
        unverified_uia = 0
        structured_stagnation_escalated = False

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
                return {
                    "ok": False,
                    "status": "clarification_required",
                    "goal": latest,
                    "clarification_question": decision.clarification_question,
                    "completed_steps": len(results),
                    "route_groups": list(selected),
                    "observations": observations,
                }
            if decision.goal_complete:
                if not results:
                    raise HandsOrchestrationError(
                        "planner claimed goal completion without any verified execution"
                    )
                latest_result = results[-1]
                latest_observation = observations[-1]
                if not latest_result.ok or not bool(latest_observation.get("verified")):
                    raise HandsOrchestrationError(
                        "planner claimed goal completion without a successful latest execution"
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

            normalized = await asyncio.to_thread(
                self._normalize_action,
                action,
                context,
            )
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
                raise HandsOrchestrationError(
                    "planner repeated an identical action instead of making progress"
                )
            attempted.add(action_fingerprint)
            entity_trace.extend(normalized.entity_trace)
            LOGGER.info(
                "Hands planned action | step=%s | operation=%s | parameter_keys=%s | "
                "entity_refs=%s",
                step_number,
                normalized.operation,
                ",".join(sorted(normalized.parameters)),
                len(normalized.entity_trace),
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

            if (
                result.ok
                and verified
                and self._verified_terminal(normalized.operation, selected)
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
            return {
                "ok": False,
                "status": "failed",
                "goal": latest,
                "completed_steps": sum(item.ok for item in results),
                "failed_operation": normalized.operation,
                "reason": result.reason or result.status.value,
                "route_groups": list(selected),
                "results": [self._result_payload(item) for item in results],
                "entity_trace": entity_trace,
                "observations": observations,
            }

        return {
            "ok": False,
            "status": "max_steps_exceeded",
            "goal": latest,
            "completed_steps": sum(item.ok for item in results),
            "reason": f"Hands exceeded the bounded {_VOICE_MAX_ACTIONS}-action goal loop",
            "route_groups": list(selected),
            "results": [self._result_payload(item) for item in results],
            "entity_trace": entity_trace,
            "observations": observations,
        }

    @staticmethod
    def _action_fingerprint(operation: str, parameters: dict[str, Any]) -> str:
        from jarvis.hands.orchestrator import _fingerprint

        return _fingerprint(operation, parameters)
