"""Coordinator contracts across named, ranked and inventory reads."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from context_query_helpers import context_session
from test_context_projection import record
from test_slice1_pr_c import seed_plan, seed_vehicles

from jarvis.memory.context_coordinator import required_evidence_coverage
from jarvis.memory.personal_context_projection import (
    PAGE_BYTES,
    ScopedContextSnapshot,
    parse_context_requests,
    project_personal_context,
)

QUESTION = "Which of my vehicles should I take on the Glacier trip?"
REQUESTS = [
    {"scope_key": "owned_item.vehicle", "purpose": "list"},
    {"scope_key": "plan", "purpose": "identify", "target_quote": "Glacier trip"},
]


def _plan(label, ident, **changes):
    base = record(label, ident)
    return replace(
        base,
        predicate="plan_" + ident,
        value={
            **base.value,
            "category": "plan",
            "kind": "other",
            "state": "planned",
        },
        **changes,
    )


def _projection(rows, requests=REQUESTS, offset=0, question=QUESTION):
    return project_personal_context(
        ScopedContextSnapshot(tuple(rows), ()),
        parse_context_requests(requests, question=question),
        question=question,
        offset=offset,
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_named_evidence_precedes_inventory_and_survives_paging(reverse):
    rows = [
        (record(f"Vehicle {i:02d}", f"v{i}"), "owned_item.vehicle") for i in range(12)
    ]
    rows.append((_plan("Glacier trip", "p"), "plan"))
    requests = REQUESTS
    if reverse:
        rows.reverse()
        requests = list(reversed(requests))
    page = _projection(rows, requests)
    assert page.status == "selected"
    assert page.facts[0]["scope_key"] == "plan"
    assert page.required_count == 1
    assert page.required_omitted == 0
    assert page.total == 13
    assert page.next_offset is not None
    seen = {row.assertion_id for row in page.selected}
    while page.next_offset is not None:
        page = _projection(rows, requests, offset=page.next_offset)
        assert seen.isdisjoint(row.assertion_id for row in page.selected)
        seen.update(row.assertion_id for row in page.selected)
        assert page.required_count == 1
    assert len(seen) == 13


def test_generic_scope_does_not_override_an_independent_named_request():
    rows = [
        (_plan("A different trip", "a"), "plan"),
        (_plan("Glacier trip", "p"), "plan"),
    ]
    generic = {"scope_key": "plan", "target_quote": "trip"}
    named = REQUESTS[1]
    for requests in ([generic, named], [named, generic]):
        page = _projection(rows, requests)
        assert page.required_count == 1
        assert page.selected[0].assertion_id == "p"
    page = _projection(rows, [generic])
    assert page.required_count == 0


def test_ambiguous_named_scope_does_not_gain_priority_or_release():
    rows = [
        (record("Vehicle", "v"), "owned_item.vehicle"),
        (_plan("Glacier trip", "a"), "plan"),
        (_plan("Glacier trip", "b"), "plan"),
    ]
    page = _projection(rows)
    assert page.status == "selected"
    assert dict(page.scope_results)["plan"] == "clarification_required"
    assert page.required_count == 0
    assert [f["scope_key"] for f in page.facts] == ["owned_item.vehicle"]


@pytest.mark.parametrize("reverse", [False, True])
def test_missing_target_is_not_hidden_by_same_scope_match(reverse):
    scope = "owned_item.vehicle"
    requests = [
        {"scope_key": scope, "target_quote": name}
        for name in ("Vehicle 00", "Vehicle 99")
    ]
    if reverse:
        requests.reverse()
    page = _projection(
        [(record("Vehicle 00", "v0"), scope)],
        requests,
        question="Compare Vehicle 00 and Vehicle 99.",
    )
    assert page.status == "selected"
    assert page.required_count == 1
    assert page.target_outcomes == (
        (scope, "Vehicle 00", "selected"),
        (scope, "Vehicle 99", "no_named_match"),
    )
    assert not page.selection[scope]["identity_resolved"]
    assert page.unresolved_targets == ((scope, "Vehicle 99", "no_named_match"),)


def test_ambiguous_scope_withholds_other_named_match():
    scope = "owned_item.vehicle"
    names = ("City", "Nexon")
    requests = [{"scope_key": scope, "target_quote": name} for name in names]
    page = _projection(
        [
            (record("City", "v0"), scope),
            (record("Nexon", "v1"), scope),
            (record("Nexon", "v2"), scope),
        ],
        requests,
        question="Compare City and Nexon.",
    )
    assert page.status == "clarification_required"
    assert not page.facts
    assert page.target_outcomes == (
        (scope, "City", "withheld"),
        (scope, "Nexon", "clarification_required"),
    )


@pytest.mark.asyncio
async def test_registered_query_reports_missing_named_target(learning):
    from jarvis.voice.personal_context import PersonalContextAgentTools

    await seed_vehicles(learning, 1)
    scope = "owned_item.vehicle"
    requests = [
        {"scope_key": scope, "target_quote": name}
        for name in ("Vehicle 00", "Vehicle 99")
    ]
    question = "Compare Vehicle 00 and Vehicle 99."
    async with context_session(learning, question) as (session, _, _):
        tool = PersonalContextAgentTools(session).read_personal_context_for_question
        result = await tool({"requests": requests})
        assert result["status"] == "selected"
        assert len(result["facts"]) == 1
        assert result["target_outcomes"] == [
            {"scope_key": scope, "target_quote": "Vehicle 00", "status": "selected"},
            {
                "scope_key": scope,
                "target_quote": "Vehicle 99",
                "status": "no_named_match",
            },
        ]
        assert result["required_evidence"]["status"] == "incomplete"
        assert result["required_evidence"]["unresolved_targets"] == 1
        assert result["required_evidence"]["prepared_through"] == 1
        assert not result["paging"]["complete"]
        assert not result["paging"]["scopes"][scope]["complete"]
        assert "named_miss_rule" in result
        assert "target_outcomes" in result["paging"]["list_rule"]


@pytest.mark.asyncio
async def test_missing_target_survives_blocking_page_aggregation(learning):
    from jarvis.voice.personal_context import PersonalContextAgentTools

    await seed_vehicles(
        learning, 2, details=lambda i: f"{i} " + "fictional touring kit " * 38
    )
    scope = "owned_item.vehicle"
    names = ("Vehicle 00", "Vehicle 01", "Vehicle 99")
    requests = [{"scope_key": scope, "target_quote": name} for name in names]
    question = "Compare Vehicle 00, Vehicle 01 and Vehicle 99."
    async with context_session(learning, question) as (session, _, _):
        tool = PersonalContextAgentTools(session).read_personal_context_for_question
        result = await tool({"requests": requests})
        assert result["status"] == "selected"
        assert len(result["facts"]) == 2
        assert result["paging"]["prepared_pages"] == [
            {"from": 1, "to": 1},
            {"from": 2, "to": 2},
        ]
        assert result["required_evidence"]["status"] == "incomplete"
        assert result["required_evidence"]["prepared_through"] == 2
        assert result["required_evidence"]["remaining"] == 0
        assert result["required_evidence"]["unresolved_targets"] == 1
        assert result["target_outcomes"][-1]["target_quote"] == "Vehicle 99"
        assert result["target_outcomes"][-1]["status"] == "no_named_match"
        assert not result["paging"]["complete"]


def test_oversized_named_evidence_is_never_counted_as_prepared():
    rows = [
        (record("Vehicle", "v"), "owned_item.vehicle"),
        (
            _plan("Glacier trip", "p", normalized_text="x" * (PAGE_BYTES * 2)),
            "plan",
        ),
    ]
    page = _projection(rows)
    assert page.facts[0]["scope_key"] == "plan"
    assert "omitted" in page.facts[0]
    assert page.required_omitted == 1


@pytest.mark.parametrize(
    ("offset", "page_size", "omitted", "can_continue", "status", "prepared"),
    [
        (0, 1, 0, True, "continuation_required", 1),
        (0, 1, 0, False, "incomplete", 1),
        (1, 1, 0, False, "prepared", 2),
        (1, 1, 1, False, "incomplete", 1),
        (2, 1, 1, False, "incomplete", 1),
    ],
)
def test_coverage_is_not_selection_or_exhaustiveness(
    offset, page_size, omitted, can_continue, status, prepared
):
    result = required_evidence_coverage(
        required=2,
        offset=offset,
        page_size=page_size,
        omitted=omitted,
        can_continue=can_continue,
    )
    assert result["status"] == status
    assert result["prepared_through"] == prepared


@pytest.mark.asyncio
async def test_authorized_session_prepares_named_plan_before_supporting_list(learning):
    await seed_vehicles(learning, 12)
    await seed_plan(learning, "Glacier trip")
    async with context_session(learning, QUESTION) as (session, _, _):
        first = await session.query_for_question(REQUESTS)
        assert first["status"] == "selected"
        assert first["facts"][0]["scope_key"] == "plan"
        assert first["required_evidence"] == {
            "status": "prepared",
            "matched": 1,
            "prepared_through": 1,
            "remaining": 0,
            "omitted": 0,
        }
        assert not first["paging"]["complete"]
        token = first["paging"]["next_page"]
        refused = await session.query_for_question(REQUESTS[:1], token)
        assert refused["status"] == "invalid_page_token"
        second = await session.query_for_question(REQUESTS, token)
        assert second["status"] == "selected"
        assert second["required_evidence"] == first["required_evidence"]
        assert all(f["scope_key"] == "owned_item.vehicle" for f in second["facts"])


@pytest.mark.asyncio
async def test_blocking_tool_completes_named_pages_before_sdk_queue(learning):
    from google.genai import types
    from livekit.agents import llm
    from livekit.plugins.google.realtime.realtime_api import RealtimeSession

    from jarvis.voice.personal_context import PersonalContextAgentTools

    await seed_vehicles(
        learning, 2, details=lambda i: f"{i} " + "fictional touring kit " * 38
    )
    question = "Compare Vehicle 00 and Vehicle 01."
    requests = [
        {"scope_key": "owned_item.vehicle", "target_quote": name}
        for name in ("Vehicle 00", "Vehicle 01")
    ]
    async with context_session(learning, question) as (session, _, _):
        first = await session.query_for_question(requests)
        assert first["required_evidence"]["status"] == "continuation_required"
        assert len(first["facts"]) == 1
    async with context_session(learning, question) as (session, _, _):
        tool = PersonalContextAgentTools(session).read_personal_context_for_question
        packet = await tool({"requests": requests})
        assert packet["status"] == "selected"
        assert packet["required_evidence"]["status"] == "prepared"
        assert packet["paging"]["prepared_pages"] == [
            {"from": 1, "to": 1},
            {"from": 2, "to": 2},
        ]
        assert [fact["evidence_ref"] for fact in packet["facts"]] == [1, 2]
        for fact in packet["facts"]:
            encoded = json.dumps([fact], ensure_ascii=False, separators=(",", ":"))
            assert len(encoded.encode()) <= PAGE_BYTES
        events = []
        native = SimpleNamespace(
            _chat_ctx=llm.ChatContext.empty(),
            _unsent_item_ids=set(),
            _opts=SimpleNamespace(
                vertexai=False,
                tool_behavior=types.Behavior.BLOCKING,
                tool_response_scheduling=None,
            ),
            _realtime_model=SimpleNamespace(
                capabilities=SimpleNamespace(mutable_chat_context=False)
            ),
            _send_client_event=events.append,
        )
        output = llm.FunctionCallOutput(
            name="read_personal_context_for_question",
            call_id="fictional-call",
            output=json.dumps(packet),
            is_error=False,
        )
        RealtimeSession._sync_chat_ctx(native, llm.ChatContext(items=[output]))
        assert len(events) == 1
        response = events[0].function_responses[0]
        assert response.id == "fictional-call"
        assert response.name == "read_personal_context_for_question"
        assert json.loads(response.response["output"]) == packet
        assert output.id in native._unsent_item_ids


@pytest.mark.asyncio
async def test_failed_required_continuation_releases_no_batch(learning, monkeypatch):
    await seed_vehicles(
        learning, 2, details=lambda i: f"{i} " + "fictional touring kit " * 38
    )
    requests = [
        {"scope_key": "owned_item.vehicle", "target_quote": name}
        for name in ("Vehicle 00", "Vehicle 01")
    ]
    question = "Compare Vehicle 00 and Vehicle 01."
    async with context_session(learning, question) as (session, _, _):
        original = session._query_for_question

        async def fail_next(requests, page_token, **kwargs):
            if page_token is not None:
                return {"status": "denied"}
            return await original(requests, page_token, **kwargs)

        monkeypatch.setattr(session, "_query_for_question", fail_next)
        packet = await session.query_for_question(requests, complete_required=True)
        assert packet["status"] == "denied"
        assert packet["facts"] == []
        assert not await session.allow_audio()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["confirmed", "missing", "reconnected"])
async def test_registered_personal_read_requires_same_connection_wire_receipt(
    learning, outcome
):
    from google.genai import types
    from livekit.agents.voice.agent import _set_activity_task_info

    from jarvis.voice.context_delivery import (
        ContextWireReceipts,
        capture_context_responses,
    )
    from jarvis.voice.personal_context import PersonalContextAgentTools

    await seed_vehicles(learning, 1)
    async with context_session(learning) as (session, _, retired):
        book = ContextWireReceipts()
        connection = book.begin()
        native = SimpleNamespace(_jarvis_context_receipts=book)
        agent = SimpleNamespace(realtime_llm_session=native)
        session.bind_voice_session(SimpleNamespace(current_agent=agent))
        name = "read_personal_context_for_question"
        call = SimpleNamespace(name=name, call_id="fictional-personal-call")
        task = asyncio.create_task(
            PersonalContextAgentTools(session).read_personal_context_for_question(
                {"requests": [{"scope_key": "owned_item.vehicle"}]}
            )
        )
        _set_activity_task_info(task, function_call=call)
        packet = await task
        assert packet["status"] == "selected"
        assert session.protected
        assert len(session._wire_receipts) == 1
        assert not book.snapshot()
        if outcome != "missing":
            response = types.FunctionResponse(
                id=call.call_id,
                name=name,
                response={"output": json.dumps(packet)},
            )
            book.record(connection, capture_context_responses([response]))
        if outcome == "reconnected":
            book.begin()
        assert await session.allow_audio() is (outcome == "confirmed")
        assert bool(retired) is (outcome != "confirmed")
