"""Lexical discovery is scoped evidence, never identity or exhaustive absence."""

from dataclasses import replace
from uuid import uuid4

import pytest
from context_query_helpers import context_session
from test_plan_attribute_retrieval import slot


def test_ephemeral_index_closes_and_does_not_rank_schema_field_names(monkeypatch):
    import sqlite3

    from test_plan_attribute_retrieval import plan

    from jarvis.memory.personal_search import rank_current_records

    real = sqlite3.connect
    opened = []

    class Tracked(sqlite3.Connection):
        def close(self):
            self.closed = True
            super().close()

    def connect(*args, **kwargs):
        connection = real(*args, factory=Tracked, **kwargs)
        connection.closed = False
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    assert rank_current_records([plan(destination="Kyoto")], "destination") == ()
    assert all(connection.closed for connection in opened)


async def seed(h, *, category="plan", label="arbitrary record", text="", slots=None):
    template = h.plan.mutations[0]
    value = {
        "schema": "personal-learning-v1",
        "category": category,
        "kind": "other",
        "label": label,
        "value": text or label,
        "certainty": "confirmed",
        "state": "planned" if category == "plan" else "active",
    }
    if slots is not None:
        value["slots"] = slots
    draft = replace(
        template.draft,
        predicate=category + "_" + uuid4().hex,
        value=value,
        normalized_text=label,
    )
    source = replace(template.source, source_id=str(uuid4()), evidence_text=None)
    return await h.lifecycle.create(draft, source), draft, source


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question,text,category",
    [
        ("Which plans involve a quiet cabin?", "quiet cabin", "plan"),
        (
            "What did I say about turbines?",
            "engineer building turbines",
            "personal_fact",
        ),
        ("मेरे होटल की योजना?", "होटल", "plan"),
        ("meri trekking wali planning?", "trekking", "plan"),
    ],
)
async def test_descriptive_question_does_not_require_a_display_name(
    learning, question, text, category
):
    await seed(
        learning,
        category=category,
        text=text,
        slots={"stay": slot(text)} if category == "plan" else None,
    )
    async with context_session(learning, question) as (s, _, _):
        result = await s.query_for_question(
            [{"scope_key": category, "purpose": "relevant"}]
        )
        assert result["status"] == "selected", result
        assert len(result["facts"]) == 1
        assert result["selection"][category]["identity_resolved"] is False
        assert result["selection"][category]["exhaustive"] is False
        assert result["paging"]["complete"] is False
        assert result["relevance"]["method"] == "lexical_current_snapshot"
        assert result["relevance"]["dense"] is False


@pytest.mark.asyncio
async def test_relevance_ranks_before_page_cut_and_never_expands_scope(learning):
    for i in range(12):
        await seed(
            learning,
            label=f"record {i:02}",
            slots={"stay": slot("quiet cabin" if i == 11 else "busy city")},
        )
    await seed(learning, category="personal_fact", text="quiet cabin private canary")
    async with context_session(learning, "quiet cabin") as (s, _, _):
        result = await s.query_for_question(
            [{"scope_key": "plan", "purpose": "relevant"}]
        )
        assert len(result["facts"]) == 1
        assert "record 11" in result["facts"][0]["text"]
        assert "canary" not in str(result)


@pytest.mark.asyncio
async def test_no_lexical_hit_is_not_absence(learning):
    await seed(learning, slots={"destination": slot("Kyoto")})
    async with context_session(learning, "mountaineering") as (s, _, _):
        result = await s.query_for_question(
            [{"scope_key": "plan", "purpose": "relevant"}]
        )
        assert result["status"] == "no_match" and not result["facts"]
        assert "not absence" in result["absence_rule"]
        assert result["selection"]["plan"]["exhaustive"] is False


@pytest.mark.asyncio
async def test_shared_descriptor_returns_evidence_not_one_identified_entity(learning):
    await seed(learning, label="alpha", slots={"vehicle": slot("rental")})
    await seed(learning, label="beta", slots={"vehicle": slot("rental")})
    async with context_session(learning, "Which plans use rental transport?") as (
        s,
        _,
        _,
    ):
        result = await s.query_for_question(
            [{"scope_key": "plan", "purpose": "relevant"}]
        )
        assert len(result["facts"]) == 2
        assert not result["selection"]["plan"]["identity_resolved"]


@pytest.mark.asyncio
async def test_corrected_and_forgotten_descriptors_do_not_reappear(learning):
    saved, draft, source = await seed(learning, slots={"destination": slot("Kyoto")})
    requests = [{"scope_key": "plan", "purpose": "relevant"}]
    async with context_session(learning, "Kyoto") as (s, _, _):
        assert (await s.query_for_question(requests))["status"] == "selected"
        replacement = replace(
            draft, value={**draft.value, "slots": {"destination": slot("Osaka")}}
        )
        current = await learning.lifecycle.correct(
            saved.assertion_id, replacement, replace(source, source_id=str(uuid4()))
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Kyoto") as (s, _, _):
        assert not (await s.query_for_question(requests))["facts"]
    async with context_session(learning, "Osaka") as (s, _, _):
        assert (await s.query_for_question(requests))["status"] == "selected"
        await learning.lifecycle.forget(
            current.assertion_id, replace(source, source_id=str(uuid4()))
        )
        assert not await s.allow_audio()
    async with context_session(learning, "Osaka") as (s, _, _):
        assert not (await s.query_for_question(requests))["facts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "revoked", "sensitive"])
async def test_discovery_does_not_weaken_eligibility(learning, authority_parts, mode):
    saved, _, _ = await seed(learning, slots={"stay": slot("quiet cabin")})
    if mode == "sensitive":
        await learning.writer.run(
            lambda c: (
                c.execute(
                    "UPDATE semantic_assertion SET sensitivity='private' WHERE assertion_id=?",
                    (saved.assertion_id,),
                ),
                c.commit(),
            )
        )
    async with context_session(
        learning, "quiet cabin", delegated=mode != "missing"
    ) as (s, _, _):
        if mode == "revoked":
            authority_parts.windows.lock_unlock()
        assert not (
            await s.query_for_question([{"scope_key": "plan", "purpose": "relevant"}])
        ).get("facts")


@pytest.mark.asyncio
async def test_ranked_pages_are_bound_and_never_claim_exhaustiveness(learning):
    for i in range(11):
        await seed(
            learning, label=f"journey {i:02}", slots={"stay": slot("quiet cabin")}
        )
    requests = [{"scope_key": "plan", "purpose": "relevant"}]
    async with context_session(learning, "quiet cabin") as (s, _, _):
        result = await s.query_for_question(requests)
        assert not result["paging"]["complete"]
        token = result["paging"]["next_page"]
        assert (
            await s.query_for_question(
                [{"scope_key": "plan", "purpose": "list"}], token
            )
        )["status"] == "invalid_page_token"
        final = await s.query_for_question(requests, token)
        assert final["status"] == "selected" and not final["paging"]["complete"]
