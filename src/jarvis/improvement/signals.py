"""Failure signals: what JARVIS records about its own failures.

Three kinds, each content-light (no transcript text is stored):

- ``hands`` task outcomes that failed, had an unknown effect, did nothing,
  or could not be planned;
- owner corrections: the owner says the last result was wrong shortly after
  JARVIS spoke ("गलत चैट ओपन करी है", "that's wrong");
- the same failure again counts up on one incident (IncidentService).

Owner run 23 Dec 2026: Hands failures and corrections left no record, so
nothing could learn from them. A signal never changes behaviour by itself.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from jarvis.incidents import IncidentService

LOGGER = logging.getLogger(__name__)

# Hands result statuses that mean the owner did not get what they asked for.
FAILED_HANDS_STATUSES = frozenset(
    {"failed", "outcome_unknown", "no_effect", "unavailable", "invalid", "rejected"}
)

# A correction names the error itself; a bare "no" usually answers a question.
_CORRECTION = re.compile(
    r"(गलत|ग़लत|सही नहीं|काम नहीं|नहीं हुआ|\bgalat\b|\bsahi nahi\b|\bkaam nahi\b"
    r"|\bnahi hua\b|\bwrong\b|\bincorrect\b|\bnot right\b|\bnot correct\b"
    r"|\bdidn'?t work\b|\bnot working\b|\bthat'?s not what\b)",
    re.IGNORECASE,
)
_CORRECTION_WINDOW_SECONDS = 60.0


def correction_cue(text: str) -> str | None:
    """The words that make ``text`` a correction, or None."""

    match = _CORRECTION.search(str(text or ""))
    return match.group(0).casefold() if match else None


class ImprovementSignals:
    def __init__(
        self,
        incidents: IncidentService,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._incidents = incidents
        self._clock = clock
        self._lock = threading.Lock()
        self._last_assistant_at: float | None = None
        self._last_hands_status: str | None = None

    # -- recording ------------------------------------------------------------

    def record(self, *, component: str, kind: str, summary: str) -> None:
        try:
            incident = self._incidents.record_signal(
                title=f"{component}: {kind}",
                symptom=summary,
                component_id=component,
                evidence_kind=kind.replace(" ", "_"),
                evidence_summary=summary,
                now_epoch=self._clock(),
            )
        except Exception:
            LOGGER.exception("Improvement signal could not be recorded")
            return
        LOGGER.info(
            "Improvement signal | component=%s | kind=%s | incident=%s | count=%s",
            component,
            kind,
            incident.incident_id,
            len(incident.evidence),
        )

    # -- sources --------------------------------------------------------------

    def observe_hands_result(self, result: dict[str, Any] | None) -> None:
        status = "error" if result is None else str(result.get("status") or "")
        with self._lock:
            self._last_hands_status = status
        partial = (result or {}).get("execution_outcome") == "partial"
        if status not in FAILED_HANDS_STATUSES and status != "error" and not partial:
            return
        path = str((result or {}).get("completion_mode") or "planner")
        kind = "task partial" if partial and status == "succeeded" else f"task {status}"
        self.record(
            component="hands",
            kind=kind,
            summary=f"Hands {kind} via {path}",
        )

    def observe_turn(self, turn: Any) -> None:
        role = str(getattr(getattr(turn, "role", None), "value", "") or "")
        now = self._clock()
        if role == "assistant":
            with self._lock:
                self._last_assistant_at = now
            return
        if role != "user":
            return
        with self._lock:
            spoke_at = self._last_assistant_at
            last_hands = self._last_hands_status
        if spoke_at is None or now - spoke_at > _CORRECTION_WINDOW_SECONDS:
            return
        cue = correction_cue(getattr(turn, "text", ""))
        if cue is None:
            return
        after = (
            f"after a Hands result ({last_hands})" if last_hands else "after a reply"
        )
        self.record(
            component="conversation",
            kind="owner correction",
            summary=f"Owner said the last result was wrong {after}; cue={cue}",
        )


_ACTIVE: ImprovementSignals | None = None


def configure_improvement_signals(signals: ImprovementSignals | None) -> None:
    global _ACTIVE
    _ACTIVE = signals


def improvement_signals() -> ImprovementSignals | None:
    return _ACTIVE
