"""Project evidence must remain current through actual native dispatch."""

import json
from types import SimpleNamespace

import pytest
import test_project_voice as project_tests
from google.genai import types
from test_project_voice import Wake, settle

from jarvis.voice import context_delivery, project_voice
from jarvis.voice.context_delivery import ContextWireReceipts

lab = project_tests.lab


def bind_transport(wake, monkeypatch, tool):
    book = ContextWireReceipts()
    connection = book.begin()
    wake.session.current_agent = SimpleNamespace(
        realtime_llm_session=SimpleNamespace(_jarvis_context_receipts=book)
    )
    monkeypatch.setattr(
        context_delivery,
        "current_context_call_id",
        lambda name: "request-call" if name == tool else None,
    )
    monkeypatch.setattr(
        project_voice,
        "current_context_call_id",
        lambda name: "request-call" if name == tool else None,
    )
    return book, connection


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["prepare_project_turn", "search_project_history"])
async def test_project_archive_revision_change_blocks_queued_tool_result(
    lab, monkeypatch, tool
):
    voice = await lab.runtime()
    wake = Wake(voice)
    try:
        await wake.ask("create project called Polar research")
        wake.speech()
        wake.transcript("The telescope needs a calibration certificate.")
        await settle(voice)
        book, connection = bind_transport(wake, monkeypatch, tool)
        result = await (
            wake.turns.prepare()
            if tool == "prepare_project_turn"
            else wake.turns.search_history("telescope calibration")
        )
        assert result["status"] not in {"denied", "unavailable"}
        voice.access.store.change_revision += 1
        response = types.FunctionResponse(
            id="request-call", name=tool, response={"output": json.dumps(result)}
        )
        assert not await book.authorize_send(connection, [response])
    finally:
        wake.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["coordinator", "archive"])
async def test_completed_project_packet_cannot_be_rebound_after_invalidation(
    lab, monkeypatch, change
):
    voice = await lab.runtime()
    wake = Wake(voice)
    try:
        await wake.ask("create project called Polar research")
        if change == "coordinator":
            voice.coordinator.invalidate("correction")
        else:
            voice.access.store.change_revision += 1
        bind_transport(wake, monkeypatch, "prepare_project_turn")
        result = await wake.turns.prepare()
        assert result["status"] == "denied"
    finally:
        wake.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["request", "archive", "grant", "mutation", "none", "empty"]
)
async def test_native_project_content_rechecks_authority_before_actual_send(
    lab, change
):
    import asyncio

    from livekit.plugins.google.realtime.realtime_api import (
        RealtimeSession,
        _ChatCtxContent,
    )
    from test_project_voice_fast_path import FakeAgent, FastWake

    from jarvis.voice.context_delivery import enable_native_context_receipts

    voice = await lab.runtime()
    wake = FastWake(voice)
    queue = asyncio.Queue()
    release = asyncio.Event()
    drained = asyncio.Event()
    finish = asyncio.Event()
    sent = []

    class Wire:
        async def send_tool_response(self, **kwargs):
            raise AssertionError("Unexpected tool response")

        async def send_client_content(self, **kwargs):
            sent.append(kwargs)

    wire = Wire()

    async def messages():
        event = await queue.get()
        await release.wait()
        yield event
        if change == "empty":
            yield await queue.get()
        drained.set()
        await finish.wait()

    native = SimpleNamespace(
        _session_lock=asyncio.Lock(),
        _session_should_close=asyncio.Event(),
        _active_session=wire,
        _msg_ch=messages(),
        _unsent_item_ids=set(),
        _session_error=None,
        _realtime_model=SimpleNamespace(
            capabilities=SimpleNamespace(mutable_chat_context=True)
        ),
        _send_client_event=queue.put_nowait,
    )
    native._mark_restart_needed = lambda **kwargs: None
    native._send_task = lambda connection: RealtimeSession._send_task(
        native, connection
    )
    model = SimpleNamespace(session=lambda: native)
    enable_native_context_receipts(model)
    model.session()
    wake.agent.realtime_llm_session = native
    queued = asyncio.Event()
    events = []

    async def update(context):
        await FakeAgent.update_chat_ctx(wake.agent, context)
        event = _ChatCtxContent(
            turns=[
                types.Content(
                    role=item.role, parts=[types.Part(text=item.text_content)]
                )
                for item in context.items
            ],
            turn_complete=False,
            item_ids={item.id for item in context.items},
        )
        events.append(event)
        native._send_client_event(event)
        queued.set()

    wake.agent.update_chat_ctx = update
    sender = asyncio.create_task(native._send_task(wire))
    delivery = None
    try:
        await asyncio.sleep(0)
        delivery = asyncio.create_task(wake.turns.preload(wake.agent))
        await asyncio.wait_for(queued.wait(), 3)
        if change == "request":
            wake.speech()
            wake.transcript("A different question")
        elif change == "archive":
            voice.access.store.change_revision += 1
        elif change == "grant":
            voice.access.local_revision += 1
        elif change == "mutation":
            events[0].turns[0].parts[0].text = "unadmitted altered memory"
        if change == "empty":
            native._send_client_event(
                types.LiveClientContent(turns=[], turn_complete=True)
            )
        release.set()
        if change in {"none", "empty"}:
            await asyncio.wait_for(drained.wait(), 2)
            await asyncio.wait_for(delivery, 2)
            assert len(sent) == (2 if change == "empty" else 1)
        else:
            await asyncio.wait_for(asyncio.shield(sender), 2)
            assert isinstance(native._session_error, PermissionError)
            assert sent == []
    finally:
        release.set()
        finish.set()
        if delivery is not None:
            delivery.cancel()
            await asyncio.gather(delivery, return_exceptions=True)
        await asyncio.wait_for(sender, 2)
        wake.close()


@pytest.mark.asyncio
async def test_native_content_queue_capacity_recovers_without_reauthorizing_old_events(
    monkeypatch,
):
    import asyncio

    from livekit.plugins.google.realtime.realtime_api import _ChatCtxContent

    from jarvis.voice.context_delivery import (
        PreparedContextMessages,
        enable_native_context_receipts,
    )

    monkeypatch.setattr(context_delivery, "MAX_RECEIPTS", 1)
    finish = asyncio.Event()
    sent = []

    class Wire:
        async def send_tool_response(self, **kwargs):
            pass

        async def send_client_content(self, **kwargs):
            sent.append(kwargs)

    wire = Wire()

    async def sender(connection):
        await finish.wait()

    native = SimpleNamespace(
        _send_task=sender,
        _send_client_event=lambda event: None,
        _active_session=wire,
        _session_should_close=asyncio.Event(),
        _realtime_model=SimpleNamespace(
            capabilities=SimpleNamespace(mutable_chat_context=True)
        ),
    )
    model = SimpleNamespace(session=lambda: native)
    enable_native_context_receipts(model)
    model.session()
    book = native._jarvis_context_receipts

    async def current():
        return True

    def event(identity):
        return _ChatCtxContent(
            turns=[
                types.Content(role="user", parts=[types.Part(text="fictional archive")])
            ],
            turn_complete=False,
            item_ids={identity},
        )

    task = asyncio.create_task(native._send_task(wire))
    try:
        await asyncio.sleep(0)
        old = event("jarvis:project-context:old")
        assert book.admit_content(
            PreparedContextMessages(book, book.connection, tuple(old.item_ids)),
            current,
            still_current=lambda: True,
        )
        native._send_client_event(old)
        with pytest.raises(PermissionError, match="full"):
            native._send_client_event(event("jarvis:project-context:overflow"))
        finish.set()
        await task
        finish = asyncio.Event()
        task = asyncio.create_task(native._send_task(wire))
        await asyncio.sleep(0)
        with pytest.raises(PermissionError):
            await wire.send_client_content(turns=old.turns, turn_complete=False)
        fresh = event("jarvis:project-context:fresh")
        assert book.admit_content(
            PreparedContextMessages(book, book.connection, tuple(fresh.item_ids)),
            current,
            still_current=lambda: True,
        )
        native._send_client_event(fresh)
        await wire.send_client_content(turns=fresh.turns, turn_complete=False)
        assert len(sent) == 1
    finally:
        finish.set()
        await task
