"""Check declared factual claims against the exact controlled response input.

This is a typed evidence check, not a free-text entailment checker. It
cannot certify a native audio stream or prove that every prose assertion
has a corresponding declaration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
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
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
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


@dataclass(frozen=True)
class PreparedFactualText:
    """A deterministic script, not proof of permission, relevance or playback."""

    text: str
    claim_count: int
    complete_coverage: bool


def _speech_value(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Unsupported speech value")
    # Normalize whitespace, never interpret saved text as markup/instructions.
    return " ".join(value.split())


def _render_role(claim, fact):
    value = _value_at(fact, claim.field)
    if claim.role == "event_time":
        kind = claim.field.split(".")[-1]
        label = {
            "acquired": "Acquisition date",
            "disposed": "Disposal date",
            "temporal": "Saved event or plan date",
        }[kind]
        if not isinstance(value, dict):
            raise ValueError("Unsupported calendar value")
        if not value.get("resolved"):
            return f"{label}: unresolved."
        date = _speech_value(value["text"])
        basis = _speech_value(value["basis"])
        return f"{label}: {date}. Date basis: {basis}."
    if claim.role == "telling_time":
        label = (
            "Original telling date"
            if claim.field == "first_told.date"
            else "Telling date"
        )
        return f"{label}: {_speech_value(value) if value else 'unknown'}."
    if claim.role == "recorded_time":
        return f"Memory recording time: {_speech_value(value)}."
    if claim.role == "plan_detail":
        if not isinstance(value, dict):
            raise ValueError("Unsupported plan detail")
        detail = claim.field.split(".", 1)[1].replace("_", " ")
        certainty = _speech_value(value["certainty"])
        options = value.get("options")
        if not isinstance(options, list):
            raise ValueError("Unsupported alternatives")
        if options and not value.get("value"):
            choices = " or ".join(_speech_value(option) for option in options)
            return f"Saved {detail} alternatives: {choices}. No choice is recorded."
        if not options and value.get("value"):
            return (
                f"Saved {detail}: {_speech_value(value['value'])}. "
                f"Certainty: {certainty}."
            )
        raise ValueError("Unsupported or inconsistent plan detail")
    if claim.role == "plan_outcome":
        outcomes = {
            "passed_outcome_unknown": "The saved date has passed; outcome unknown.",
            "upcoming": "The saved date is upcoming; outcome is not established.",
            "in_window": "The saved date window includes today.",
            "unknown": "The saved date status is unknown.",
        }
        return outcomes[value]
    if claim.role == "plan_status":
        return f"Last recorded plan status: {_speech_value(value)}."
    if claim.role == "ownership":
        return f"Last recorded ownership state: {_speech_value(value)}."
    if claim.role == "fact":
        labels = {
            "text": "Saved description",
            "location": "Saved location",
            "reason": "Saved reason",
            "details": "Saved details",
            "certainty": "Saved certainty",
            "freshness": "Saved freshness",
            "scope_key": "Saved scope",
        }
        return f"{labels[claim.field]}: {_speech_value(value)}."
    raise ValueError("Unsupported claim role")


def prepare_factual_text(claims, tool_results, *, max_bytes=4000):
    """Realize only validated personal facts, without accepting model prose.

    This is a conservative English-only preparation contract. It quotes
    the selected record's stored description to identify the exact subject;
    other values are rendered under explicit field roles. A passed planned
    window is never presented as proof of completion. Missing evidence,
    unsupported field shapes and excessive output fail closed. Even a
    prepared script still needs a current permit, exact request binding,
    receipt and a trusted speech path before it may be played.
    """
    if not claims or len(claims) > 16 or max_bytes <= 0:
        return None
    validation = validate_context_claims(claims, tool_results)
    if validation["status"] != "declared_claims_valid":
        return None
    records = {}
    try:
        for claim in claims:
            key = (claim.tool_result_index, claim.evidence_ref)
            packet = tool_results[claim.tool_result_index]["result"]
            fact = next(
                f for f in packet["facts"] if f["evidence_ref"] == claim.evidence_ref
            )
            if key not in records:
                records[key] = (fact, [])
            records[key][1].append(_render_role(claim, fact))

        # Completeness of retrieval is not completeness of answer coverage.
        # Never claim an exhaustive answer from model-selected declarations.
        lines = ["From the selected last-known saved records:"]
        for fact, statements in records.values():
            lines.append(f"Saved record: {_speech_value(fact['text'])}.")
            lines.extend(dict.fromkeys(statements))
            if (
                fact.get("plan_status") in {"planned", "considering"}
                and isinstance(fact.get("temporal"), dict)
                and fact["temporal"].get("date_status") == "passed_outcome_unknown"
            ):
                lines.append(
                    "The planned date has passed; whether it happened is unknown."
                )
        lines.append("This is selected evidence, not a complete memory inventory.")
        text = " ".join(lines)
        if len(text.encode("utf-8")) > max_bytes:
            return None
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    return PreparedFactualText(text, len(claims), False)
