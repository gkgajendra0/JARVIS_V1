"""Shared structural slot contract, independent of topic and wording."""

import pytest

from jarvis.memory.learning_contracts import PlanSlots, SlotValue
from jarvis.memory.learning_values import (
    SLOT_NAMES,
    normalized_slots,
    slot_disposition,
)


@pytest.mark.parametrize("detail", SLOT_NAMES)
@pytest.mark.parametrize("certainty", ["confirmed", "tentative", "uncertain"])
def test_pending_options_require_owner_confirmation_across_every_detail(
    detail, certainty
):
    slot = SlotValue(options=["A", "B"], certainty=certainty)
    slots = PlanSlots.model_validate({detail: slot})
    assert slot_disposition(slot) == "pending_alternatives"
    assert normalized_slots(slots) == {}
    assert normalized_slots(slots, (detail,)) == {
        detail: {"value": None, "options": ["A", "B"], "certainty": "tentative"}
    }


@pytest.mark.parametrize(
    ("slot", "disposition"),
    [
        (SlotValue(options=["A", "A"]), "unclear"),
        (SlotValue(value="A", certainty="uncertain"), "unclear"),
        (SlotValue(options=["A", "no A"], certainty="uncertain"), "unclear"),
        (
            SlotValue(options=["North Bay", "Bay"], certainty="uncertain"),
            "unclear",
        ),
        (SlotValue(options=["A", "Ａ"], certainty="uncertain"), "unclear"),
        (
            SlotValue(value="A", options=["A", "B"], certainty="uncertain"),
            "unclear",
        ),
        (SlotValue(value="A", certainty="tentative"), "stated"),
        (SlotValue(), "absent"),
    ],
)
def test_slot_states_are_distinct(slot, disposition):
    assert slot_disposition(slot) == disposition
    slots = PlanSlots(other=slot)
    if disposition != "stated":
        assert normalized_slots(slots) == {}
        assert normalized_slots(slots, ("other",)) == {}
    else:
        assert normalized_slots(slots) == {
            "other": {"value": "A", "options": [], "certainty": "tentative"}
        }
