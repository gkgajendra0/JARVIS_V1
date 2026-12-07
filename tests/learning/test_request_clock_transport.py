"""Clock delivery through the installed native transport, without network."""

import json
from types import SimpleNamespace

import pytest
from test_project_voice_fast_path import FastWake, lab, nepal  # noqa: F401

from jarvis.memory.request_clock import RequestClock


def clock(text):
    from datetime import datetime

    return RequestClock.from_datetime(datetime.fromisoformat(text))


def test_installed_sdk_serializes_clock_in_user_model_context():
    from google.genai import types
    from livekit.agents.llm import ChatContext, ChatMessage
    from livekit.plugins.google.realtime.realtime_api import RealtimeSession

    events = []
    native = SimpleNamespace(
        _chat_ctx=ChatContext.empty(),
        _unsent_item_ids=set(),
        _opts=SimpleNamespace(
            vertexai=False,
            tool_behavior=types.Behavior.BLOCKING,
            tool_response_scheduling=None,
        ),
        _realtime_model=SimpleNamespace(
            capabilities=SimpleNamespace(mutable_chat_context=True)
        ),
        _send_client_event=events.append,
    )
    context = ChatContext(
        items=[
            ChatMessage(
                role="user", content=[clock("2032-01-01T00:01:00+05:30").instructions()]
            ),
            ChatMessage(role="assistant", content=["Noted."]),
        ]
    )
    RealtimeSession._sync_chat_ctx(native, context)
    assert len(events) == 1
    turns = [turn.model_dump(mode="json") for turn in events[0].turns]
    assert [turn["role"] for turn in turns] == ["user", "model"]
    assert "2032-01-01" in json.dumps(turns)
    assert events[0].turn_complete is False


@pytest.mark.asyncio
async def test_preload_delivers_calendar_and_rollover_requires_blocking_tool(
    lab,  # noqa: F811
    monkeypatch,
):
    before = clock("2031-12-31T23:59:00+05:30")
    monkeypatch.setattr(RequestClock, "now", classmethod(lambda cls: before))
    voice = await nepal(lab)
    wake = FastWake(voice)
    await wake.preload()
    assert "2031-12-31" in " ".join(wake.agent.injected())
    monkeypatch.setattr(
        RequestClock, "now", classmethod(lambda cls: clock("2032-01-01T00:01:00+05:30"))
    )
    wake.speech()
    wake.partial("How are we doing?")
    assert not wake.turns._fast_path_allows(
        wake.turns._conversation.user_activity_epoch
    )
    wake.close()
    await voice.aclose()


@pytest.mark.asyncio
async def test_empty_preload_still_delivers_its_calendar(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr("jarvis.voice.project_voice._preload_message", lambda *args: "")
    now = clock("2032-01-01T00:01:00+05:30")
    monkeypatch.setattr(RequestClock, "now", classmethod(lambda cls: now))
    voice = await lab.runtime()
    wake = FastWake(voice)
    await wake.preload()
    assert "2032-01-01" in " ".join(wake.agent.injected())
    wake.close()
    await voice.aclose()


@pytest.mark.parametrize(
    "context",
    [
        None,
        {},
        {"request_at": "2032-01-01T00:01:00", "local_date": "2032-01-01"},
        {"request_at": "2032-01-01T00:01:00+05:30", "local_date": "2031-12-31"},
    ],
)
def test_invalid_calendar_packet_never_qualifies_for_reuse(context):
    from jarvis.memory.request_clock import clock_calendar_key

    assert clock_calendar_key(context) is None


def test_calendar_reuse_compares_date_and_offset_not_request_second():
    from jarvis.memory.request_clock import clock_calendar_key

    first = clock_calendar_key(clock("2032-01-01T00:01:00+05:30").as_dict())
    assert first == clock_calendar_key(clock("2032-01-01T19:21:00+05:30").as_dict())
    assert first != clock_calendar_key(clock("2032-01-01T00:01:00+06:00").as_dict())
    assert first != clock_calendar_key(clock("2031-12-31T23:59:00+05:30").as_dict())
