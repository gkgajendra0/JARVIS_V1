"""When a quick app command could not find its app or window, the operator
takes over.

Only when nothing ran and nobody refused: a denied, unknown or already
delivered action is never tried again another way.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from jarvis.capabilities.models import CapabilityStatus
from jarvis.operator.lessons import name_in, usable_name

APP_OPERATIONS = {
    "open_app": "open",
    "close_app": "close",
    "focus_window": "bring forward",
    "maximize_window": "maximise",
    "minimize_window": "minimise",
    "restore_window": "restore",
}
UNGROUNDED = "application target could not be grounded"
STARTED = "was started but its window has not"  # launched: never start it again


@dataclass(frozen=True, slots=True)
class Handoff:
    operation: str
    said: str  # the owner's own words
    name: str = ""  # the app name in those words ("" when unclear)


def handoff_for(
    result: dict[str, Any],
    ledger: Iterable[Any],
    *,
    operation: str,
    app: object,
    said: str,
) -> Handoff | None:
    """The operator's job after this quick result, or None to report it as is.

    ``ledger`` holds the actions that ran (never "unavailable" ones); the
    result's own ``results`` say how each attempt ended.
    """

    if operation not in APP_OPERATIONS or result.get("ok") or not said.strip():
        return None
    if result.get("superseded_by_newer_request"):
        return None
    if list(ledger):
        return None  # something ran, or may have
    tried = [item for item in result.get("results") or () if isinstance(item, dict)]
    if any(
        item.get("status") != CapabilityStatus.UNAVAILABLE.value
        or STARTED in str(item.get("reason") or "")
        for item in tried
    ):
        return None
    status = str(result.get("status") or "")
    if status == "clarification_required":
        if tried or not str(result.get("reason") or "").startswith(UNGROUNDED):
            return None
    elif status not in {"failed", "unavailable", "incomplete"}:
        return None
    elif not tried and not result.get("planning_failure"):
        # Nothing was even tried: only a planner that was down or too slow is
        # a reason for the operator, which plans with another model.
        return None
    name = str(app or "")
    return Handoff(
        operation, said, name if usable_name(name) and name_in(name, said) else ""
    )
