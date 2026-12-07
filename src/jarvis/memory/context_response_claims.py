"""Check declared factual claims against the exact controlled response input.

This is a typed evidence check, not a free-text entailment checker. It
cannot certify a native audio stream or prove that every prose assertion
has a corresponding declaration.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ClaimRole = Literal[
    "fact",
    "event_time",
    "telling_time",
    "recorded_time",
    "ownership",
    "plan_status",
    "plan_outcome",
    "plan_detail",
]


class ContextResponseClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tool_result_index: int = Field(ge=0, strict=True)
    evidence_ref: int = Field(ge=1, strict=True)
    role: ClaimRole
    field: str = Field(min_length=1, max_length=128)
    value_json: str = Field(min_length=1, max_length=3000)


_ROLE_FIELDS = {
    "fact": {
        "text",
        "location",
        "reason",
        "details",
        "certainty",
        "freshness",
        "scope_key",
    },
    "event_time": {"calendar.acquired", "calendar.disposed", "calendar.temporal"},
    "telling_time": {"told.date", "first_told.date"},
    "recorded_time": {"recorded_at"},
    "ownership": {"state"},
    "plan_status": {"plan_status"},
    "plan_outcome": {"temporal.date_status"},
}


def _field_allowed(role, field):
    if role == "plan_detail":
        # An entire slot preserves its value/options and certainty together.
        parts = field.split(".")
        return len(parts) == 2 and parts[0] == "slots" and bool(parts[1])
    return field in _ROLE_FIELDS.get(role, ())


def _value_at(fact, field):
    value = fact
    for name in field.split("."):
        if not isinstance(value, dict) or name not in value:
            raise KeyError(name)
        value = value[name]
    return value


def _typed_json(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def validate_context_claims(claims, tool_results):
    """Return deterministic issues without copying the owner's facts.

    Match a specific response packet AND its unique evidence_ref. A missing,
    denied, omitted, duplicate or non-context fact cannot support a claim.
    Date roles cannot be substituted for one another. Full calendar and slot
    objects preserve their declared precision, basis and certainty.
    """
    issues = []
    for index, claim in enumerate(claims):
        reason = None
        if not _field_allowed(claim.role, claim.field):
            reason = "role_field_mismatch"
        elif claim.tool_result_index >= len(tool_results):
            reason = "result_not_in_request"
        else:
            entry = tool_results[claim.tool_result_index]
            packet = entry.get("result")
            if (
                entry.get("tool") != "read_personal_context_for_question"
                or not isinstance(packet, dict)
                or packet.get("status") != "selected"
            ):
                reason = "not_selected_context"
            else:
                matches = [
                    fact
                    for fact in packet.get("facts", ())
                    if fact.get("evidence_ref") == claim.evidence_ref
                ]
                if len(matches) != 1 or matches[0].get("omitted"):
                    reason = "evidence_missing_or_omitted"
                else:
                    try:
                        actual = _value_at(matches[0], claim.field)
                        claimed = json.loads(claim.value_json)
                        if _typed_json(actual) != _typed_json(claimed):
                            reason = "value_mismatch"
                    except (KeyError, TypeError, ValueError, RecursionError):
                        reason = "invalid_or_missing_value"
        if reason:
            issues.append({"claim_index": index, "reason": reason})
    selected = any(
        entry.get("tool") == "read_personal_context_for_question"
        and isinstance(entry.get("result"), dict)
        and entry["result"].get("status") == "selected"
        and entry["result"].get("facts")
        for entry in tool_results
    )
    return {
        "status": (
            "invalid"
            if issues
            else "declared_claims_valid"
            if claims
            else "not_declared"
            if selected
            else "no_selected_evidence"
        ),
        "claim_count": len(claims),
        "issues": issues,
        "prose_coverage": "unverified",
    }
