"""Read-only packet experiment using the preserved fictional DB fixtures.

Run explicitly with pytest and the exact coordinator reference on PYTHONPATH.
Not discovered by the normal unittest lab suite.
"""

import json
from pathlib import Path
from time import perf_counter

import pytest
from conftest import authority, authority_parts, clock, learning  # noqa: F401
from context_query_helpers import context_session, seed_item
from list_packet import collect_list, compact_list
from test_slice1_pr_c import page_through, seed_plan, seed_vehicles

from jarvis.memory.personal_context_projection import PAGE_BYTES, PAGE_ITEMS
from jarvis.voice.personal_context_paging import MAX_EXTRA_PAGES

ROOT = Path(__file__).resolve().parent
CASES = json.loads((ROOT / "screening_cases.json").read_text(encoding="utf-8"))


def labels(facts):
    return [fact.get("text", fact.get("label", "")).split(";")[0] for fact in facts]


@pytest.mark.asyncio
@pytest.mark.parametrize("case_id", ["D19", "D25"])
async def test_actual_retrieval_and_compact_packet(learning, case_id):  # noqa: F811
    case = next(case for case in CASES["cases"] if case["id"] == case_id)
    corpus = case["source_corpus"]
    scope = corpus["records"][0]["scope"]
    for record in corpus["records"]:
        if scope == "plan":
            await seed_plan(learning, record["label"])
        else:
            await seed_item(learning, record["label"])
    for record in corpus["distractors"]:
        await seed_item(learning, record["label"], "device")
    requests = [{"scope_key": scope, "purpose": "list"}]
    async with context_session(learning, case["question"]) as (session, _, _):
        start = perf_counter()
        first = await session.query_for_question(requests)
        pages = await page_through(session, requests, first)
        separate_ms = (perf_counter() - start) * 1000
    async with context_session(learning, case["question"]) as (session, _, _):
        start = perf_counter()
        packet, audit = await collect_list(session, scope)
        batch_ms = (perf_counter() - start) * 1000
    assert packet["status"] == "selected"
    coverage = packet["coverage"]
    expected = [record["label"] for record in corpus["records"]]
    found = labels(packet["facts"])
    baseline = labels([fact for page in pages for fact in page["facts"]])
    assert found == baseline == expected[: len(found)]
    assert len(found) == len(set(found))
    assert coverage["total"] == len(expected)
    assert coverage["released"] == len(found)
    assert coverage["omitted"] == 0
    assert coverage["complete"] is False
    assert coverage["more_remaining"] is True
    assert 1 <= len(audit["prepared_pages"]) <= 1 + MAX_EXTRA_PAGES
    assert max(audit["page_fact_bytes"]) <= PAGE_BYTES
    assert len(found) <= PAGE_ITEMS * (1 + MAX_EXTRA_PAGES)
    assert "next_page" not in packet
    print(
        json.dumps(
            {
                "case": case_id,
                "scope": scope,
                "oracle_released": case["released_count"],
                "actual_coverage": coverage,
                "actual_labels": found,
                "separate_ms": round(separate_ms, 2),
                "batch_ms": round(batch_ms, 2),
                **audit,
            }
        )
    )


@pytest.mark.asyncio
async def test_complete_list_and_oversized_marker(learning):  # noqa: F811
    await seed_vehicles(learning, 2, details=lambda i: "x" * (PAGE_BYTES + 500))
    async with context_session(learning, "Which vehicles do I own?") as (s, _, _):
        packet, audit = await collect_list(s, "owned_item.vehicle")
    assert packet["status"] == "selected"
    assert packet["coverage"]["total"] == 2
    assert packet["coverage"]["enumerated"] == 2
    assert packet["coverage"]["omitted"] == 2
    assert packet["coverage"]["released"] == 0
    assert not packet["coverage"]["complete"]
    assert not packet["coverage"]["more_remaining"]
    assert all("omitted" in fact and "details" not in fact for fact in packet["facts"])
    assert max(audit["page_fact_bytes"]) <= PAGE_BYTES


@pytest.mark.asyncio
async def test_small_list_is_complete(learning):  # noqa: F811
    await seed_vehicles(learning, 3)
    async with context_session(learning, "Which vehicles do I own?") as (s, _, _):
        packet, audit = await collect_list(s, "owned_item.vehicle")
    assert packet["coverage"]["complete"]
    assert packet["coverage"]["released"] == 3
    assert packet["clock_context"]["local_date"]
    assert len(audit["prepared_pages"]) == 1


@pytest.mark.asyncio
async def test_denied_continuation_discards_batch(learning, monkeypatch):  # noqa: F811
    await seed_vehicles(learning, 11)
    async with context_session(learning, "Which vehicles do I own?") as (s, _, _):
        original = s.query_for_question

        async def deny_next(requests, token=None):
            if token is not None:
                return {"status": "denied"}
            return await original(requests, token)

        monkeypatch.setattr(s, "query_for_question", deny_next)
        packet, audit = await collect_list(s, "owned_item.vehicle")
    assert packet == {"status": "denied", "facts": []}
    assert audit == {}


@pytest.mark.asyncio
async def test_duplicate_page_is_rejected(learning):  # noqa: F811
    await seed_vehicles(learning, 11)
    async with context_session(learning, "Which vehicles do I own?") as (s, _, _):
        page = await s.query_for_question([{"scope_key": "owned_item.vehicle"}])
        with pytest.raises(ValueError):
            compact_list([page, page], "owned_item.vehicle")
