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
            "A passed plan window does not establish that the plan happened. A later tool clock_context supersedes the initial session clock."
        )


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
