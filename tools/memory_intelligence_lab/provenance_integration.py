"""Named retrieval and linked-source representation probes, fictional SQLite."""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from conftest import authority, authority_parts, clock, learning  # noqa: F401
from context_query_helpers import context_session, seed_item
from provenance_packet import representations
from test_plan_attribute_retrieval import plan, slot

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.memory.lifecycle import MemoryLifecycleError, learning_quote_allowed
from jarvis.memory.request_clock import RequestClock

FIRST = datetime(2026, 11, 20, 12, tzinfo=UTC)
SECOND = datetime(2026, 11, 22, 12, tzinfo=UTC)
QUERY = RequestClock(datetime(2026, 12, 8, 12, tzinfo=UTC))


def fixture_source(h, quote, when):
    # Direct canonical fixture, not an automatic-learning admission test.
    conversation = ConversationSession()
    conversation.start()
    turn = conversation.accept_turn(
        ConversationRole.USER, quote or "Forget the fictional test record."
    )
    source = replace(
        h.plan.mutations[0].source,
        source_id=str(uuid4()),
        canonical_ref=f"conversation:{conversation.session_id}:turn:{turn.turn_id}",
        observed_at=when,
        created_at=when,
        evidence_text=quote,
        evidence_hash=None,
    )
    if quote is not None:
        assert learning_quote_allowed(source)
    return source


async def seed_named(h, row, quote, when=FIRST):
    draft = replace(
        h.plan.mutations[0].draft,
        predicate=row.predicate + "_" + uuid4().hex,
        value=row.value,
        normalized_text=row.normalized_text,
    )
    source = fixture_source(h, quote, when)
    saved = await h.lifecycle.create(draft, source)
    return saved, draft


def report(case, question, result):
    before = deepcopy(result)
    packets, metrics = representations(result)
    assert result == before
    assert packets["combined"]["facts"] == result["facts"]
    assert all(p["clock_context"] == QUERY.as_dict() for p in packets.values())
    print(
        json.dumps(
            {
                "case": case,
                "question": question,
                "metrics": metrics,
                "packets": packets,
            },
            ensure_ascii=False,
        )
    )
    return packets, metrics


@pytest.mark.asyncio
async def test_d15_named_plan_and_supporting_vehicle(learning):  # noqa: F811
    quote = "We will take the Jimny to winter Spiti."
    await seed_named(learning, plan(), quote)
    await seed_named(
        learning,
        plan("unrelated", "Goa", "Thar"),
        "We will take the Thar to Goa.",
    )
    await seed_item(learning, "Jimny")
    question = "Which of my vehicles is best for a snowy Spiti trip?"
    requests = [
        {"scope_key": "owned_item.vehicle", "purpose": "list"},
        {"scope_key": "plan", "target_quote": "Spiti trip"},
    ]
    async with context_session(learning, question) as (s, _, _):
        s.bind_request_clock(QUERY)
        result = await s.query_for_question(requests)
        assert result["status"] == "selected"
        assert await s.allow_audio()
        packets, metrics = report("D15", question, result)
    assert metrics["selected_facts"] == 2
    assert metrics["facts_with_excerpts"] == 1
    facts = packets["structured"]["facts"]
    assert facts[0]["slots"]["destination"]["value"] == "winter Spiti"
    assert facts[0]["slots"]["vehicle"]["value"] == "Jimny"
    assert packets["linked_sources"]["missing_source_refs"] == [2]
    assert quote in json.dumps(packets["linked_sources"])
    assert "Goa" not in json.dumps(packets)


@pytest.mark.asyncio
async def test_d16_correction_and_source_dates(learning):  # noqa: F811
    from test_context_projection import record

    base = record("Jimny", "fictional")
    october = {
        "expression": "October 2026",
        "precision": "month",
        "earliest": "2026-10-01",
        "latest": "2026-10-31",
        "basis": "stated",
    }
    old_quote = "I bought my Jimny in October 2026."
    new_quote = "Correction: I bought my Jimny in September 2026."
    row = replace(base, value={**base.value, "acquired": october})
    saved, draft = await seed_named(learning, row, old_quote)
    september = {
        **october,
        "expression": "September 2026",
        "earliest": "2026-09-01",
        "latest": "2026-09-30",
    }
    current = await learning.lifecycle.correct(
        saved.assertion_id,
        replace(draft, value={**draft.value, "acquired": september}),
        fixture_source(learning, new_quote, SECOND),
    )
    question = "When did I buy the Jimny and when did I tell you?"
    requests = [{"scope_key": "owned_item.vehicle", "target_quote": "Jimny"}]
    async with context_session(learning, question) as (s, _, _):
        s.bind_request_clock(QUERY)
        result = await s.query_for_question(requests)
        assert result["status"] == "selected"
        assert await s.allow_audio()
        packets, metrics = report("D16", question, result)
        (fact,) = packets["combined"]["facts"]
        assert fact["acquired"] == september
        assert fact["told"]["date"] == "2026-11-22"
        assert fact["first_told"]["date"] == "2026-11-20"
        assert fact["told"]["quote"] == new_quote
        assert fact["first_told"]["quote"] == old_quote
        assert metrics["source_excerpts"] == 2
        assert old_quote not in json.dumps(packets["structured"])
        assert new_quote not in json.dumps(packets["structured"])
        await learning.lifecycle.forget(
            current.assertion_id, fixture_source(learning, None, SECOND)
        )
        assert not await s.allow_audio()
    async with context_session(learning, question) as (s, _, _):
        s.bind_request_clock(QUERY)
        result = await s.query_for_question(requests)
        assert not result.get("facts")
        with pytest.raises(ValueError):
            representations(result)


@pytest.mark.asyncio
async def test_d13_elapsed_plan_preserves_unknown_outcome(learning):  # noqa: F811
    row = plan(
        "Pinecrest trip",
        "Pinecrest",
        slots={"destination": slot("Pinecrest")},
        temporal={
            "expression": "September 5–6, 2026",
            "precision": "range",
            "earliest": "2026-09-05",
            "latest": "2026-09-06",
            "basis": "stated",
            "recorded_at": "2026-08-20T12:00:00+00:00",
        },
    )
    await seed_named(
        learning,
        row,
        "We plan to visit Pinecrest on September 5–6, 2026.",
        datetime(2026, 8, 20, 12, tzinfo=UTC),
    )
    question = "What happened to my Pinecrest trip?"
    requests = [{"scope_key": "plan", "target_quote": "Pinecrest trip"}]
    async with context_session(learning, question) as (s, _, _):
        s.bind_request_clock(QUERY)
        result = await s.query_for_question(requests)
        assert result["status"] == "selected"
        assert await s.allow_audio()
        packets, _ = report("D13", question, result)
    (fact,) = packets["combined"]["facts"]
    assert fact["plan_status"] == "planned"
    assert fact["temporal"]["date_status"] == "passed_outcome_unknown"
    assert packets["structured"]["calendar_guidance"]


@pytest.mark.asyncio
async def test_ambiguous_and_superseded_plan_not_restored(learning):  # noqa: F811
    saved, draft = await seed_named(learning, plan(), "Jimny to Spiti.")
    question = "Spiti trip"
    requests = [{"scope_key": "plan", "target_quote": question}]
    async with context_session(learning, question) as (s, _, _):
        result = await s.query_for_question(requests)
        assert result["status"] == "selected"
        await learning.lifecycle.correct(
            saved.assertion_id,
            replace(
                draft,
                value={
                    **draft.value,
                    "slots": {**draft.value["slots"], "destination": slot("Goa")},
                },
            ),
            fixture_source(learning, "Correction: Goa, not Spiti.", SECOND),
        )
        assert not await s.allow_audio()
    async with context_session(learning, question) as (s, _, _):
        result = await s.query_for_question(requests)
        assert not result.get("facts")
        with pytest.raises(ValueError):
            representations(result)
    await seed_named(learning, plan("trip A"), "Spiti with Jimny.")
    await seed_named(learning, plan("trip B"), "Another Spiti trip with the Jimny.")
    async with context_session(learning, question) as (s, _, _):
        result = await s.query_for_question(requests)
        assert result["status"] == "clarification_required"
        assert not result.get("facts")
        with pytest.raises(ValueError):
            representations(result)

@pytest.mark.asyncio
async def test_invalid_quote_reference_still_refused(learning):  # noqa: F811
    source = fixture_source(learning, "We will take the Jimny.", FIRST)
    invalid = replace(source, canonical_ref="fictional-provenance:invalid")
    assert not learning_quote_allowed(invalid)
    with pytest.raises(MemoryLifecycleError, match="must not copy raw source"):
        await learning.lifecycle.create(learning.plan.mutations[0].draft, invalid)
    assert await learning.count("semantic_assertion") == 0
    assert await learning.count("memory_source") == 0
