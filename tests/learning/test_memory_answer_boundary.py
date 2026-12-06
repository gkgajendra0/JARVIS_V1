"""Regressions for the model-to-memory and evidence-to-answer boundary."""

from datetime import datetime

import pytest
from test_runtime import conversation

from jarvis.conversation import ConversationRole
from jarvis.memory.request_clock import RequestClock, personal_calendar_guidance
from jarvis.voice.memory_tools import (
    MemoryAgentTools,
    MemoryToolGroundingError,
    _restore_item_list_quote,
)
from jarvis.voice.temporal_grading import temporal_claim_issues


@pytest.mark.parametrize(
    ("predicate", "utterance", "proposal", "expected"),
    [
        (
            "devices",
            "Remember my devices are a Dell XPS and an iPad Air.",
            "Dell XPS and iPad Air",
            "a Dell XPS and an iPad Air",
        ),
        (
            "vehicles",
            "Remember my vehicles are a Nimbus and an Orion.",
            "Nimbus and Orion",
            "a Nimbus and an Orion",
        ),
        (
            "devices",
            "Remember my devices are a Nimbus, an Orion.",
            "Nimbus, Orion",
            "a Nimbus, an Orion",
        ),
        (
            "devices",
            "Remember my devices are a Bang and Olufsen speaker and an iPad Air.",
            "Bang and Olufsen speaker and iPad Air",
            "a Bang and Olufsen speaker and an iPad Air",
        ),
    ],
)
def test_restores_only_a_unique_literal_list_span(
    predicate, utterance, proposal, expected
):
    assert _restore_item_list_quote(predicate, proposal, utterance) == expected


@pytest.mark.parametrize(
    ("predicate", "utterance", "proposal"),
    [
        ("devices", "a Nimbus and not an Orion", "Nimbus and Orion"),
        ("devices", "a Nimbus and an Orion X", "Nimbus and Vega"),
        ("devices", "a Nimbus and an OrionX", "Nimbus and Orion"),
        ("devices", "a Nimbus and an Orion Pro", "Nimbus and Orion"),
        ("devices", "a New Nimbus and an Orion", "Nimbus and Orion"),
        ("devices", "a Nimbus and an Orion or a Vega", "Nimbus and Orion"),
        ("devices", "a Nimbus and an Orion, a Vega", "Nimbus and Orion"),
        ("devices", "a Nimbus and an Orion; a Nimbus and an Orion", "Nimbus and Orion"),
        ("devices", "a Nimbus and Orion", "Nimbus and Orion"),
        ("home city", "a Nimbus and an Orion", "Nimbus and Orion"),
        ("devices", "a Nimbus or an Orion", "Nimbus and Orion"),
    ],
)
def test_does_not_recover_ambiguous_or_edited_content(predicate, utterance, proposal):
    assert _restore_item_list_quote(predicate, proposal, utterance) is None


@pytest.mark.asyncio
async def test_abbreviated_list_uses_existing_canonical_split_write(learning):
    c = conversation()
    c.accept_turn(
        ConversationRole.USER, "Remember my devices are a Dell XPS and an iPad Air."
    )
    result = await MemoryAgentTools(learning.service, c).remember(
        predicate="devices", value="Dell XPS and iPad Air"
    )
    assert result["ok"] is True
    assert result["saved"] == ["Dell XPS", "iPad Air"]
    snapshot = await learning.service.canonical_reader.learning_context_snapshot(
        ("owned_item.device",)
    )
    items = [
        row
        for row, _ in snapshot.entries
        if row.value.get("label") in {"Dell XPS", "iPad Air"}
    ]
    assert len(items) == 2
    assert len({row.source_id for row in items}) == 2


@pytest.mark.asyncio
async def test_recovery_does_not_extend_to_other_values_or_private_lists(learning):
    c = conversation()
    tools = MemoryAgentTools(learning.service, c)
    c.accept_turn(
        ConversationRole.USER, "Remember my devices are a Nimbus and an Orion."
    )
    with pytest.raises(MemoryToolGroundingError):
        await tools.remember(
            predicate="devices", value="Nimbus and Orion", sensitivity="private"
        )
    with pytest.raises(MemoryToolGroundingError):
        await tools.remember(predicate="devices", value="Nimbus and Vega")
    snapshot = await learning.service.canonical_reader.learning_context_snapshot(
        ("owned_item.device",)
    )
    assert not snapshot.entries


def _clock():
    return RequestClock.from_datetime(
        datetime.fromisoformat("2032-11-20T10:00:00+05:30")
    )


def _dated_item():
    return {
        "evidence_ref": 3,
        "text": "owned_item.vehicle: Nimbus; value=Nimbus; state=sold",
        "acquired": {
            "precision": "month",
            "earliest": "2017-03-01",
            "latest": "2017-03-31",
        },
        "disposed": {
            "precision": "week",
            "earliest": "2032-11-08",
            "latest": "2032-11-14",
        },
    }


def test_purchase_date_is_not_attributed_to_later_sale_clause():
    assert not temporal_claim_issues(
        "You owned a Nimbus from March 2017, but you sold it last week.",
        [_dated_item()],
        _clock(),
    )


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ("You bought Nimbus in March 2016, but later sold it.", "wrong_year"),
        ("You bought Nimbus in April 2017; it was later sold.", "wrong_month"),
        ("Nimbus was sold in March 2017.", "wrong_year"),
        ("You bought Nimbus on 12 March 2017.", "unsupported_precision"),
        (
            "You bought Nimbus in March 2017, but Nimbus was sold in March 2032.",
            "wrong_month",
        ),
    ],
)
def test_unambiguous_contradictions_remain_detectable(answer, code):
    assert code in {
        issue["code"]
        for issue in temporal_claim_issues(answer, [_dated_item()], _clock())
    }


def test_calendar_guidance_preserves_roles_and_unknown_outcome():
    dated = {
        "evidence_ref": 1,
        "calendar": {"disposed": {"text": "November 2032"}},
        "told": {"date": "2032-11-20"},
    }
    elapsed = {
        "evidence_ref": 2,
        "plan_status": "planned",
        "temporal": {"date_status": "passed_outcome_unknown"},
    }
    cancelled = {**elapsed, "evidence_ref": 3, "plan_status": "cancelled"}
    omitted = {**elapsed, "evidence_ref": 4, "omitted": True}
    guidance = personal_calendar_guidance([dated, elapsed, cancelled, omitted])
    assert len(guidance) == 2
    assert "told.date" in guidance[0] and "recorded_at" in guidance[0]
    assert "refs [2]" in guidance[1] and "outcome is unknown" in guidance[1]
    assert not personal_calendar_guidance([cancelled, omitted])
