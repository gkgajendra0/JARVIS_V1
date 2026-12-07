"""Application-owned, immutable calendar context for one answer request."""

import json
from dataclasses import dataclass
from datetime import datetime

from .personal_time import present


@dataclass(frozen=True)
class RequestClock:
    at: datetime

    def __post_init__(self):
        if self.at.tzinfo is None or self.at.utcoffset() is None:
            raise ValueError("request clock must be timezone-aware")

    @classmethod
    def from_datetime(cls, at):
        return cls(at)

    @classmethod
    def now(cls):
        # The configured Windows local timezone, including its current offset.
        return cls(datetime.now().astimezone())

    def as_dict(self):
        return {
            "request_at": self.at.isoformat(),
            "local_date": self.at.date().isoformat(),
        }

    def instructions(self):
        return (
            "\nApplication clock_context for this request: "
            + json.dumps(self.as_dict())
            + ". Resolve current/relative calendar language against this local date. "
            "Stored event dates are already anchored: never reinterpret their original relative expressions against today. "
            "Use canonical calendar text with its absolute year and precision; an inferred year must be described as inferred. "
            "Do not invent days, times or outcomes. Keep event dates separate from dates the owner told you. "
            "When asked when a particular saved event occurred, give its date "
            "and separately when the owner told you (told.date), or say the "
            "telling date is unknown. When asked about the original telling, "
            "use first_told if present. A passed plan window is not an outcome. "
            "If the plan is still planned or considering and its window passed, "
            "say it was planned for that time and explicitly say whether it "
            "happened is unknown. Do not imply that it occurred. Preserve "
            "explicit cancellation or completion. A later tool clock_context "
            "supersedes the initial session clock."
        )


def clock_calendar_key(context):
    """Calendar/offset of a well-formed application-generated clock packet.

    Missing or malformed context never qualifies for fast-path reuse. This
    does not authenticate the packet; existing request/authority checks do.
    """
    if not isinstance(context, dict):
        return None
    try:
        clock = RequestClock.from_datetime(
            datetime.fromisoformat(context["request_at"])
        )
    except (KeyError, TypeError, ValueError):
        return None
    if context.get("local_date") != clock.at.date().isoformat():
        return None
    return clock.at.date(), clock.at.utcoffset()


def calendar_evidence(value):
    """Presentation of canonical bounds, without adding temporal precision."""
    return {
        "text": present(value),
        "precision": value.get("precision", "unresolved"),
        "basis": value.get("basis", "stated"),
        "resolved": bool(
            value.get("earliest")
            and value.get("latest")
            and value.get("precision") != "unresolved"
        ),
    }


def personal_calendar_guidance(facts):
    """Answer obligations derived only from the already released evidence."""
    guidance = []
    if any(fact.get("calendar") and not fact.get("omitted") for fact in facts):
        guidance.append(
            "For a question asking when a particular saved event occurred, "
            "report its canonical date and separately the owner's told.date "
            "(or say the telling date is unknown). Do not use recorded_at "
            "as either date."
        )
    elapsed = []
    for fact in facts:
        temporal = fact.get("temporal")
        if (
            not fact.get("omitted")
            and fact.get("plan_status") in ("planned", "considering")
            and isinstance(temporal, dict)
            and temporal.get("date_status") == "passed_outcome_unknown"
        ):
            elapsed.append(fact["evidence_ref"])
    if elapsed:
        guidance.append(
            f"Evidence refs {elapsed}: planned dates have passed, but the "
            "outcome is unknown. If mentioned, explicitly say planned for "
            "that date and whether it happened is unknown. Do not count "
            "these as upcoming, completed or cancelled. Do not speak "
            "internal evidence identifiers."
        )
    return guidance
