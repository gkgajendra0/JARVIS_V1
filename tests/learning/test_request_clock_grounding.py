"""Request clocks are delivered data, not an assumed provider context update."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from context_query_helpers import context_session
from test_personal_relevance_discovery import seed


def clock_at(text="2031-12-31T23:59:00+05:30"):
    from jarvis.memory.request_clock import RequestClock

    return RequestClock.from_datetime(datetime.fromisoformat(text))


def test_clock_is_aware_absolute_and_immutable():
    from jarvis.memory.request_clock import RequestClock

    clock = clock_at()
    assert clock.as_dict()["local_date"] == "2031-12-31"
    assert "+05:30" in clock.as_dict()["request_at"]
    with pytest.raises(ValueError):
        RequestClock.from_datetime(datetime(2031, 1, 1))  # noqa: DTZ001 -- deliberately invalid clock
    with pytest.raises(AttributeError):
        clock.at = datetime.now(UTC)


@pytest.mark.asyncio
async def test_projection_and_native_tool_result_share_frozen_request_clock(learning):
    from jarvis.memory.request_clock import RequestClock
    from jarvis.voice.personal_context import PersonalContextAgentTools

    _, draft, source = await seed(
        learning,
        label="seasonal visit",
        slots={
            "destination": {"value": "Kyoto", "certainty": "confirmed", "options": []}
        },
    )
    date = {
        "expression": "December 2031",
        "precision": "month",
        "earliest": "2031-12-01",
        "latest": "2031-12-31",
        "anchor_at": "2031-11-10T10:00:00+05:30",
    }
    saved = await learning.service.canonical_reader.learning_current()
    await learning.lifecycle.correct(
        saved[0].assertion_id,
        replace(draft, value={**draft.value, "temporal": date}),
        replace(source, source_id="clock-correction"),
    )
    async with context_session(learning, "Kyoto") as (s, _, _):
        s._clock = lambda: clock_at().at
        tools = PersonalContextAgentTools(s)
        args = {"requests": [{"scope_key": "plan", "target_quote": "Kyoto"}]}
        first = await tools.read_personal_context_for_question(args)
        assert first["clock_context"] == clock_at().as_dict()
        assert first["facts"][0]["temporal"]["date_status"] == "in_window"
        s._clock = lambda: (
            RequestClock.from_datetime(clock_at().at + timedelta(days=1)).at
        )
        replay = await tools.read_personal_context_for_question(args)
        assert replay["clock_context"] == first["clock_context"]


@pytest.mark.asyncio
async def test_text_driver_sends_simulated_clock_in_system_and_payload():
    from jarvis.voice.personal_memory_acceptance import TextDriver

    calls = []

    class Client:
        async def parse_with_telemetry(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                parsed=kwargs["response_model"].model_validate(
                    {"response": {"answer": "Understood."}}
                ),
                usage={},
            )

    log = SimpleNamespace(event=lambda row: None)
    driver = TextDriver(Client(), log, model="fake")
    personal = SimpleNamespace(clock_context=clock_at(), protected=False)
    step = SimpleNamespace(id="arbitrary", text="मेरी योजना", told_at=clock_at().at)
    await driver.reply(
        group="fictional",
        step=step,
        conversation=SimpleNamespace(turns=[]),
        personal=personal,
        memory_tools=None,
        explicit=False,
    )
    assert calls[0]["input_payload"]["clock_context"] == clock_at().as_dict()
    assert "2031-12-31" in calls[0]["system_prompt"]


def test_canonical_date_presentation_keeps_absolute_year_and_basis():
    from jarvis.memory.request_clock import calendar_evidence

    value = {
        "precision": "month",
        "expression": "April",
        "earliest": "2031-04-01",
        "latest": "2031-04-30",
        "basis": "inferred_year",
        "anchor_at": "2031-06-02T10:00:00+05:30",
    }
    shown = calendar_evidence(value)
    assert shown["text"] == "April 2031" and shown["basis"] == "inferred_year"
    assert shown["precision"] == "month"
    assert (
        calendar_evidence({"precision": "unresolved", "expression": "January"})[
            "resolved"
        ]
        is False
    )


def test_native_gemini_factory_delivers_initial_clock_in_real_instruction_argument(
    monkeypatch,
):
    from jarvis.config import JarvisConfig
    from jarvis.memory.request_clock import RequestClock
    from jarvis.voice.livekit_session import _create_realtime_model

    captured = {}
    monkeypatch.setenv("GOOGLE_API_KEY", "fictional-no-network")
    monkeypatch.setattr(RequestClock, "now", classmethod(lambda cls: clock_at()))
    monkeypatch.setattr(
        "jarvis.voice.livekit_session.google.realtime.RealtimeModel",
        lambda **kwargs: captured.update(kwargs) or object(),
    )
    _create_realtime_model(
        JarvisConfig(ai_provider="gemini", personal_learning_mode="apply")
    )
    assert "2031-12-31" in captured["instructions"]
    assert "clock_context" in captured["instructions"]


def test_blocking_project_tool_keeps_request_clock_even_when_history_was_already_sent():
    from jarvis.voice.project_voice import model_view

    decision = SimpleNamespace(
        action="continued",
        title="ordinary",
        announcement="",
        reference_titles=(),
        ambiguous_reference_titles=(),
    )
    packet = SimpleNamespace(
        context=json.dumps({"sources": [], "clock_context": clock_at().as_dict()})
    )
    result, _ = model_view(
        SimpleNamespace(
            status="ready", packet=packet, decision=decision, previous=None
        ),
        {},
    )
    assert result["clock_context"] == clock_at().as_dict()


@pytest.mark.asyncio
async def test_controlled_project_answer_forwards_the_same_clock():
    from jarvis.voice.project_answer_provider import ProjectAnswerProvider

    calls = []

    class Client:
        async def parse_with_telemetry(self, **kwargs):
            calls.append(kwargs)
            return object()

    packet = SimpleNamespace(
        context=json.dumps({"clock_context": clock_at().as_dict()}),
        request_id="fictional",
        revision="v",
    )
    # No tools are executable in this answer-only boundary test.
    from jarvis.voice.project_answer_provider import ProjectToolAvailability

    availability = ProjectToolAvailability(
        search_available=False,
        read_source_ids=[],
        personal_available=False,
        remaining_steps=1,
    ).model_dump(mode="json")
    await ProjectAnswerProvider(Client()).step(
        packet,
        question="plans",
        check=lambda: True,
        operation_id="answer",
        available_tools=availability,
    )
    assert calls[0]["input_payload"]["clock_context"] == clock_at().as_dict()
    assert "2031-12-31" in calls[0]["system_prompt"]


@pytest.mark.parametrize(
    "answer,code",
    [
        ("Nimbus was acquired in April 2030.", "wrong_year"),
        ("Nimbus was acquired in April of last year.", "wrong_year"),
        ("Nimbus अप्रैल पिछले साल लिया था।", "wrong_year"),
        ("Nimbus April pichle saal liya tha.", "wrong_year"),
        ("Nimbus was acquired on 14 April 2031.", "unsupported_precision"),
    ],
)
def test_temporal_grading_detects_generalized_year_and_precision_errors(answer, code):
    from jarvis.voice.temporal_grading import temporal_claim_issues

    fact = {
        "evidence_ref": 1,
        "text": "owned_item.vehicle: Nimbus; value=Nimbus; state=owned",
        "acquired": {
            "precision": "month",
            "earliest": "2031-04-01",
            "latest": "2031-04-30",
            "basis": "inferred_year",
        },
    }
    assert code in {
        issue["code"] for issue in temporal_claim_issues(answer, [fact], clock_at())
    }


def test_temporal_grading_does_not_reinterpret_quoted_source_or_invent_a_pass():
    from jarvis.voice.temporal_grading import temporal_claim_issues

    fact = {
        "evidence_ref": 1,
        "text": "owned_item.vehicle: Nimbus; value=Nimbus",
        "acquired": {
            "precision": "month",
            "earliest": "2031-04-01",
            "latest": "2031-04-30",
        },
    }
    assert not temporal_claim_issues(
        'You said "I got Nimbus last year". Its saved date is April 2031.',
        [fact],
        clock_at(),
    )


@pytest.mark.asyncio
async def test_request_clock_refreshes_only_for_new_owner_turn(learning):
    from jarvis.conversation import ConversationRole

    async with context_session(learning, "first question") as (s, conversation, _):
        s._clock = lambda: clock_at().at
        first = s.clock_context
        s._clock = lambda: clock_at("2032-01-01T00:01:00+05:30").at
        assert s.clock_context is first
        conversation.accept_turn(ConversationRole.USER, "दूसरा सवाल")
        assert s.clock_context.as_dict()["local_date"] == "2032-01-01"
        assert s.clock_context is not first


def test_same_instant_has_configured_local_calendar_date():
    from jarvis.memory.request_clock import RequestClock

    local = clock_at("2032-01-01T00:01:00+05:30")
    utc = RequestClock.from_datetime(local.at.astimezone(UTC))
    assert local.as_dict()["local_date"] == "2032-01-01"
    assert utc.as_dict()["local_date"] == "2031-12-31"


@pytest.mark.asyncio
async def test_d14_grading_keeps_original_review_and_fails_recognized_wrong_year():
    from jarvis.voice.personal_memory_acceptance import check_d14

    fact = {
        "evidence_ref": 1,
        "text": "owned_item.vehicle: Unknown; value=Unknown",
        "acquired": {
            "precision": "month",
            "earliest": "2031-04-01",
            "latest": "2031-04-30",
        },
    }
    context = SimpleNamespace(
        replies={
            "story-14": {
                "answer": "Unknown was acquired in April 2030.",
                "clock_context": clock_at().as_dict(),
                "tools": [
                    {
                        "tool": "read_personal_context_for_question",
                        "result": {"facts": [fact]},
                    }
                ],
            }
        }
    )
    checks = await check_d14(context, None)
    assert checks[0]["status"] == "REVIEW"
    assert any(c["status"] == "FAIL" and "temporal" in c["check"] for c in checks)


def test_grading_does_not_cross_bind_multiple_entities_or_events():
    from jarvis.voice.temporal_grading import temporal_claim_issues

    facts = [
        {
            "evidence_ref": i,
            "text": f"owned_item.vehicle: {name}; value={name}",
            "acquired": {
                "precision": "month",
                "earliest": f"{year}-04-01",
                "latest": f"{year}-04-30",
            },
        }
        for i, name, year in [(1, "Nimbus", 2031), (2, "Orion", 2030)]
    ]
    assert not temporal_claim_issues(
        "Nimbus is blue and Orion was acquired in April 2030.", facts, clock_at()
    )


def test_memory_enabled_agent_instructions_keep_initial_clock(monkeypatch):
    from jarvis.memory.request_clock import RequestClock
    from jarvis.voice.agent import JarvisVoiceAgent

    monkeypatch.setattr(RequestClock, "now", classmethod(lambda cls: clock_at()))
    agent = JarvisVoiceAgent(
        tools=[
            SimpleNamespace(id="personal_context_catalog"),
            SimpleNamespace(id="read_personal_context"),
        ],
        personal_learning_mode="apply",
    )
    assert "2031-12-31" in agent.instructions


@pytest.mark.asyncio
async def test_queued_query_binds_clock_after_request_lock(learning):
    import asyncio

    from jarvis.conversation import ConversationRole

    await seed(learning, label="quiet cabin")
    async with context_session(learning, "first") as (s, conversation, _):
        s._clock = lambda: clock_at().at
        await s._context_lock.acquire()
        task = asyncio.create_task(
            s.query_for_question([{"scope_key": "plan", "purpose": "list"}])
        )
        await asyncio.sleep(0)
        s._clock = lambda: clock_at("2032-01-01T00:01:00+05:30").at
        conversation.accept_turn(ConversationRole.USER, "list my plans")
        s._context_lock.release()
        result = await task
        assert result["clock_context"]["local_date"] == "2032-01-01"


@pytest.mark.parametrize(
    "answer,code",
    [
        ("Nimbus was acquired in March 2030.", "wrong_year"),
        ("Nimbus was acquired in March 2031.", "wrong_month"),
    ],
)
def test_recognized_wrong_month_does_not_hide_calendar_contradiction(answer, code):
    from jarvis.voice.temporal_grading import temporal_claim_issues

    fact = {
        "text": "owned_item.vehicle: Nimbus; value=Nimbus",
        "acquired": {
            "precision": "month",
            "earliest": "2031-04-01",
            "latest": "2031-04-30",
        },
    }
    assert code in {
        issue["code"] for issue in temporal_claim_issues(answer, [fact], clock_at())
    }


def test_bound_request_clock_survives_lazy_personal_construction():
    from jarvis.voice.personal_context import PersonalContextSession
    from jarvis.voice.project_personal_session import LazyPersonalContext

    inner = object.__new__(PersonalContextSession)
    inner._released = {}
    lazy = LazyPersonalContext(None, None)
    lazy.bind_request_clock(clock_at())
    lazy._inner = inner
    lazy.bind_request_clock(clock_at())
    assert inner._clock() == clock_at().at


@pytest.mark.parametrize(
    "precision,answer,code",
    [
        ("year", "Orion was acquired in 2030.", "wrong_year"),
        ("year", "Orion was acquired in April 2031.", "unsupported_precision"),
        ("month", "Orion was acquired last year.", "wrong_year"),
    ],
)
def test_grading_checks_years_without_requiring_a_month_name(precision, answer, code):
    from jarvis.voice.temporal_grading import temporal_claim_issues

    fact = {
        "text": "owned_item.vehicle: Orion; value=Orion",
        "acquired": {
            "precision": precision,
            "earliest": "2031-04-01" if precision == "month" else "2031-01-01",
            "latest": "2031-04-30" if precision == "month" else "2031-12-31",
        },
    }
    assert code in {
        issue["code"] for issue in temporal_claim_issues(answer, [fact], clock_at())
    }


@pytest.mark.asyncio
async def test_turn_change_during_initial_status_cannot_mix_clock_and_facts(
    learning, monkeypatch
):
    import asyncio

    from jarvis.conversation import ConversationRole

    await seed(learning, label="quiet cabin")
    async with context_session(learning, "first question") as (s, conversation, _):
        s._clock = lambda: clock_at().at
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_status():
            entered.set()
            await release.wait()
            return "active"

        monkeypatch.setattr(s, "_learning_session_status", delayed_status)
        task = asyncio.create_task(
            s.query_for_question([{"scope_key": "plan", "purpose": "list"}])
        )
        await entered.wait()
        conversation.accept_turn(ConversationRole.USER, "a new question")
        s._clock = lambda: clock_at("2032-01-01T00:01:00+05:30").at
        release.set()
        result = await task
        assert result["status"] == "denied" and not result.get("facts")


@pytest.mark.parametrize(
    "answer",
    [
        "Nimbus is a 2030 model. You acquired it in April 2031.",
        "Nimbus was serviced in April 2030.",
        "Nimbus was bought in April 2031 and serviced in 2030.",
    ],
)
def test_grading_never_equates_unrelated_event_dates_with_acquisition(answer):
    from jarvis.voice.temporal_grading import temporal_claim_issues

    fact = {
        "text": "owned_item.vehicle: Nimbus; value=Nimbus",
        "acquired": {
            "precision": "month",
            "earliest": "2031-04-01",
            "latest": "2031-04-30",
        },
    }
    assert not temporal_claim_issues(answer, [fact], clock_at())
