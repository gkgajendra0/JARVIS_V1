"""Failure signals: what JARVIS records about its own failures.

Three kinds, each content-light (no transcript text is stored):

- ``hands`` task outcomes that failed, had an unknown effect, did nothing,
  or could not be planned;
- owner corrections: the owner says the last result was wrong shortly after
  JARVIS spoke ("गलत चैट ओपन करी है", "that's wrong");
- speech without a transcript: the owner spoke but no words arrived, so the
  request was silently lost (owner PC test 24 Dec 2026);
- operator goals that failed or could not be confirmed on screen;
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


# "No" followed by "still" or by blaming what JARVIS did is a correction too:
# "नहीं, मुझे अभी भी हिंदी में दिख रहा है", "नहीं, लेकिन तुमने चैट बदल दी".
_STARTS_WITH_NO = re.compile(
    r"^[\s\W]*(?:नहीं|नही|nahi|nahin|no|nope)(?=[\s,.!?\u0964]|$)", re.IGNORECASE
)
_STILL_OR_BLAME = re.compile(
    r"(अभी भी|अब भी|तुमने|आपने|\babhi bhi\b|\bab bhi\b|\btumne\b|\baapne\b"
    r"|\bstill\b|\byou (?:changed|opened|closed|sent|deleted|typed|did)\b)",
    re.IGNORECASE,
)


def correction_cue(text: str) -> str | None:
    """The words that make ``text`` a correction, or None."""

    value = str(text or "")
    match = _CORRECTION.search(value)
    if match:
        return match.group(0).casefold()
    if _STARTS_WITH_NO.search(value):
        blame = _STILL_OR_BLAME.search(value)
        if blame:
            return f"no + {blame.group(0).casefold()}"
    return None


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

    def observe_unheard_speech(self, seconds: float) -> None:
        """The owner spoke for ``seconds`` and no transcript followed."""

        self.record(
            component="conversation",
            kind="speech without transcript",
            summary=(
                f"Owner speech of about {seconds:.1f} s produced no transcript; "
                "the request was lost"
            ),
        )

    def observe_operator_report(self, state: str, steps: int) -> None:
        """An operator goal that did not end done (content-light)."""

        if state not in {"failed", "unconfirmed"}:
            return
        self.record(
            component="operator",
            kind=f"goal {state}",
            summary=f"Operator goal {state} after {steps} steps",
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
