"""Category membership is enumeration, not descriptive lexical evidence."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from context_query_helpers import context_session, seed_item
from test_personal_relevance_discovery import seed
from test_plan_attribute_retrieval import plan, seed_plan, slot

from jarvis.memory.personal_context_projection import (
    ScopedContextSnapshot,
    parse_context_requests,
    project_personal_context,
)
from jarvis.memory.personal_search import rank_current_records
from jarvis.personal_learning_scope import POLICY_VERSION


@pytest.mark.parametrize(
    "destination,unrelated,question",
    [
        ("winter Spiti", "Goa", "Which of my vehicles is best for a snowy Spiti trip?"),
        ("coastal Akaroa", "Bergen", "Which of my cars would suit an Akaroa holiday?"),
        ("Kyoto", "Accra", "What should I pack for my Kyoto journey?"),
    ],
)
def test_category_word_does_not_admit_an_unrelated_cancelled_plan(
    destination, unrelated, question
):
    wanted = plan("trip", destination, ident="wanted")
    head = question.rstrip("?").split()[-1]
    other = plan(
        "cancelled " + head,
        unrelated,
        ident="unrelated",
        state="cancelled",
        plan_status="cancelled",
    )
    assert rank_current_records([wanted, other], question) == ("wanted",)


@pytest.mark.parametrize(
    "scope,word",
    [
        ("plan", "trip"),
        ("plan", "journey"),
        ("event", "events"),
        ("owned_item.vehicle", "vehicles"),
        ("owned_item.vehicle", "cars"),
        ("owned_item.vehicle", "gaadi"),
        ("owned_item.device", "laptops"),
    ],
)
def test_generic_category_words_alone_are_not_descriptive_relevance(scope, word):
    category, _, kind = scope.partition(".")
    row = SimpleNamespace(
        assertion_id="one",
        value={
            "schema": POLICY_VERSION,
            "category": category,
            "kind": kind or "other",
            "label": word,
            "value": word,
            "state": "active",
            "certainty": "confirmed",
        },
    )
    assert rank_current_records([row], f"Which of my {word}?") == ()


def test_specific_possession_descriptor_still_filters_without_category_false_hits():
    def vehicle(identity, detail):
        return SimpleNamespace(
            assertion_id=identity,
            value={
                "schema": POLICY_VERSION,
                "category": "owned_item",
                "kind": "vehicle",
                "label": "car",
                "value": identity,
                "details": detail,
            },
        )

    rows = [vehicle("Nimbus", "diesel"), vehicle("Orion", "petrol")]
    assert rank_current_records(rows, "Which of my cars is diesel?") == ("Nimbus",)
    assert rank_current_records(rows, "Which vehicles are electric?") == ()


def test_category_vocabulary_is_scope_specific_and_whole_word():
    row = plan("Tripoli purchase", destination="car museum", ident="one")
    assert rank_current_records([row], "Tripoli") == ("one",)
    assert rank_current_records([row], "car museum") == ("one",)
    assert rank_current_records([row], "trip") == ()


def test_registered_text_correction_uses_authorized_scope_for_category_filter():
    from test_context_projection import record

    from jarvis.memory.types import ValueType

    original = record("car", "one")
    text = replace(original, value="vehicles", value_type=ValueType.TEXT)
    snapshot = ScopedContextSnapshot(((text, "owned_item.vehicle"),), ())
    requests = parse_context_requests(
        [{"scope_key": "owned_item.vehicle", "purpose": "relevant"}],
        question="vehicles",
    )
    assert not project_personal_context(snapshot, requests, question="vehicles").facts


@pytest.mark.asyncio
async def test_recorded_d15_combines_descriptive_plan_with_possession_inventory(
    learning,
):
    await seed_plan(learning)
    saved, draft, source = await seed_plan(learning, "Goa trip", "Goa")
    await learning.lifecycle.correct(
        saved.assertion_id,
        replace(
            draft,
            value={**draft.value, "state": "cancelled", "plan_status": "cancelled"},
        ),
        replace(source, source_id=str(uuid4())),
    )
    await seed_item(learning, "Jimny")
    await seed_item(learning, "Classic 350")
    question = "Which of my vehicles is best for a snowy Spiti trip?"
    async with context_session(learning, question) as (s, _, _):
        result = await s.query_for_question(
            [
                {"scope_key": "plan", "purpose": "relevant"},
                {"scope_key": "owned_item.vehicle", "purpose": "list"},
            ]
        )
        plans = [fact for fact in result["facts"] if fact["scope_key"] == "plan"]
        vehicles = [
            fact
            for fact in result["facts"]
            if fact["scope_key"] == "owned_item.vehicle"
        ]
        assert (
            len(plans) == 1
            and plans[0]["slots"]["destination"]["value"] == "winter Spiti"
        )
        assert len(vehicles) == 2 and all(
            any(label in fact["text"] for fact in vehicles)
            for label in ("Jimny", "Classic 350")
        )
        assert not result["selection"]["plan"]["identity_resolved"]
        assert result["selection"]["owned_item.vehicle"]["purpose"] == "list"
        assert await s.allow_audio()


@pytest.mark.asyncio
async def test_inventory_does_not_need_category_words_in_item_descriptors(learning):
    for name in ("Nimbus", "Orion"):
        await seed_item(learning, name)
    async with context_session(learning, "How should I travel to the coast?") as (
        s,
        _,
        _,
    ):
        result = await s.query_for_question(
            [{"scope_key": "owned_item.vehicle", "purpose": "list"}]
        )
        assert len(result["facts"]) == 2
        assert result["selection"]["owned_item.vehicle"]["exhaustive"]


@pytest.mark.asyncio
async def test_relevance_miss_never_silently_enumerates_possessions(learning):
    await seed_item(learning, "Nimbus")
    async with context_session(learning, "Which of my vehicles is electric?") as (
        s,
        _,
        _,
    ):
        result = await s.query_for_question(
            [{"scope_key": "owned_item.vehicle", "purpose": "relevant"}]
        )
        assert (
            not result["facts"]
            and not result["selection"]["owned_item.vehicle"]["exhaustive"]
        )
        assert "not absence" in result["absence_rule"]


@pytest.mark.asyncio
async def test_descriptive_filters_still_honor_correction_and_forgetting(learning):
    saved, draft, source = await seed(
        learning, label="trip", slots={"destination": slot("Kyoto")}
    )
    replacement = replace(
        draft, value={**draft.value, "slots": {"destination": slot("Osaka")}}
    )
    current = await learning.lifecycle.correct(
        saved.assertion_id, replacement, replace(source, source_id=str(uuid4()))
    )
    requests = [{"scope_key": "plan", "purpose": "relevant"}]
    async with context_session(learning, "Kyoto trip") as (s, _, _):
        assert not (await s.query_for_question(requests))["facts"]
    async with context_session(learning, "Osaka trip") as (s, _, _):
        assert (await s.query_for_question(requests))["facts"]
        await learning.lifecycle.forget(
            current.assertion_id, replace(source, source_id=str(uuid4()))
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Osaka trip") as (s, _, _):
        assert not (await s.query_for_question(requests))["facts"]


def test_all_answer_paths_explicitly_use_list_for_advice_inventory():
    from jarvis.voice.agent import PERSONAL_LEARNING_QUERY_INSTRUCTIONS
    from jarvis.voice.personal_context import _QUESTION_QUERY_SCHEMA
    from jarvis.voice.personal_memory_acceptance import TextDriver
    from jarvis.voice.project_answer_provider import PROJECT_ANSWER_PROMPT

    purpose = _QUESTION_QUERY_SCHEMA["parameters"]["properties"]["requests"]["items"][
        "properties"
    ]["purpose"]["description"]
    prompts = [
        PERSONAL_LEARNING_QUERY_INSTRUCTIONS,
        PROJECT_ANSWER_PROMPT,
        TextDriver(None, None, model="fake").system_prompt(),
        purpose,
    ]
    for prompt in prompts:
        assert "list" in prompt and "inventory" in prompt


def test_category_filter_preserves_existing_fts_number_word_semantics():
    row = plan("arbitrary", ident="one", slots={"stay": slot("one room")})
    assert rank_current_records([row], "one") == ("one",)


def test_category_filter_normalizes_unicode_case_without_substring_removal():
    row = plan("ＴＲＩＰ", ident="one", slots={"destination": slot("Tripoli")})
    assert rank_current_records([row], "trip") == ()
    assert rank_current_records([row], "Tripoli") == ("one",)
