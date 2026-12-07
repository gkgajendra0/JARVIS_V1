"""Typed claims are not proof of the natural-language answer."""

import json

import pytest

from jarvis.memory.context_response_claims import (
    ContextResponseClaim,
    prepare_factual_text,
    validate_context_claims,
)


def _packet():
    return [
        {
            "tool": "read_personal_context_for_question",
            "result": {
                "status": "selected",
                "facts": [
                    {
                        "evidence_ref": 1,
                        "scope_key": "plan",
                        "recorded_at": "2026-12-01T00:00:00+00:00",
                        "told": {"date": "2026-11-20"},
                        "calendar": {
                            "temporal": {
                                "text": "January 2026",
                                "precision": "month",
                                "basis": "inferred_year",
                                "resolved": True,
                            }
                        },
                        "temporal": {"date_status": "passed_outcome_unknown"},
                        "plan_status": "planned",
                        "slots": {
                            "vehicle": {
                                "value": None,
                                "options": ["train", "bus"],
                                "certainty": "tentative",
                            }
                        },
                    },
                    {"evidence_ref": 2, "omitted": True, "scope_key": "plan"},
                ],
            },
        }
    ]


def _claim(role, field, value, *, result=0, evidence=1):
    return ContextResponseClaim(
        tool_result_index=result,
        evidence_ref=evidence,
        role=role,
        field=field,
        value_json=json.dumps(value),
    )


def test_correct_typed_claims_keep_time_roles_and_tentative_choices_distinct():
    packets = _packet()
    fact = packets[0]["result"]["facts"][0]
    claims = [
        _claim("event_time", "calendar.temporal", fact["calendar"]["temporal"]),
        _claim("telling_time", "told.date", fact["told"]["date"]),
        _claim("recorded_time", "recorded_at", fact["recorded_at"]),
        _claim("plan_status", "plan_status", "planned"),
        _claim("plan_outcome", "temporal.date_status", "passed_outcome_unknown"),
        _claim("plan_detail", "slots.vehicle", fact["slots"]["vehicle"]),
    ]
    assert validate_context_claims(claims, packets) == {
        "status": "declared_claims_valid",
        "claim_count": 6,
        "issues": [],
        "prose_coverage": "unverified",
    }


@pytest.mark.parametrize(
    ("claim", "reason"),
    [
        (
            _claim("event_time", "recorded_at", "2026-12-01T00:00:00+00:00"),
            "role_field_mismatch",
        ),
        (_claim("telling_time", "told.date", "2026-12-01"), "value_mismatch"),
        (
            _claim(
                "event_time",
                "calendar.temporal",
                {
                    "text": "January 1, 2026",
                    "precision": "day",
                    "basis": "stated",
                    "resolved": True,
                },
            ),
            "value_mismatch",
        ),
        (_claim("plan_status", "plan_status", "done"), "value_mismatch"),
        (
            _claim(
                "plan_detail",
                "slots.vehicle",
                {"value": "bus", "options": [], "certainty": "confirmed"},
            ),
            "value_mismatch",
        ),
        (
            _claim("fact", "scope_key", "plan", evidence=2),
            "evidence_missing_or_omitted",
        ),
        (
            _claim("fact", "scope_key", "plan", result=1),
            "result_not_in_request",
        ),
        (_claim("fact", "text", "invented"), "invalid_or_missing_value"),
    ],
)
def test_wrong_role_value_precision_or_missing_evidence_is_rejected(claim, reason):
    assert validate_context_claims([claim], _packet()) == {
        "status": "invalid",
        "claim_count": 1,
        "issues": [{"claim_index": 0, "reason": reason}],
        "prose_coverage": "unverified",
    }


def test_duplicate_ref_or_denial_cannot_supply_evidence():
    packet = _packet()
    claim = _claim("plan_status", "plan_status", "planned")
    facts = packet[0]["result"]["facts"]
    facts.append(dict(facts[0]))
    assert validate_context_claims([claim], packet)["status"] == "invalid"
    packet[0]["result"]["status"] = "denied"
    assert validate_context_claims([claim], packet)["status"] == "invalid"


def test_no_declarations_is_not_a_verified_answer():
    assert validate_context_claims([], _packet())["status"] == "not_declared"
    assert validate_context_claims([], [])["status"] == "no_selected_evidence"


def test_deterministic_preparation_preserves_roles_and_undecided_plan():
    packets = _packet()
    fact = packets[0]["result"]["facts"][0]
    fact["text"] = "Fictional January trip"
    claims = [
        _claim("event_time", "calendar.temporal", fact["calendar"]["temporal"]),
        _claim("telling_time", "told.date", fact["told"]["date"]),
        _claim("plan_detail", "slots.vehicle", fact["slots"]["vehicle"]),
    ]
    result = prepare_factual_text(claims, packets)
    assert result is not None
    assert result.claim_count == 3
    assert not result.complete_coverage
    assert "Saved record: Fictional January trip." in result.text
    assert "January 2026" in result.text
    assert "inferred_year" in result.text
    assert "Telling date: 2026-11-20." in result.text
    assert "train or bus" in result.text
    assert "No choice is recorded" in result.text
    assert "whether it happened is unknown" in result.text
    assert "not a complete memory inventory" in result.text
    assert "2026-12-01" not in result.text


@pytest.mark.parametrize("case", ["missing", "wrong_value", "too_large", "unsupported"])
def test_deterministic_preparation_fails_closed(case):
    packets = _packet()
    fact = packets[0]["result"]["facts"][0]
    fact["text"] = "Fictional January trip"
    claims = [_claim("plan_status", "plan_status", "planned")]
    max_bytes = 4000
    if case == "missing":
        claims = []
    elif case == "wrong_value":
        claims = [_claim("plan_status", "plan_status", "done")]
    elif case == "too_large":
        max_bytes = 10
    else:
        fact["details"] = {"unsupported": True}
        claims = [_claim("fact", "details", fact["details"])]
    assert prepare_factual_text(claims, packets, max_bytes=max_bytes) is None
