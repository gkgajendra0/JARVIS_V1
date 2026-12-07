"""Receipts require an actual wire return on the same connection."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from google.genai import types
from livekit.plugins.google.realtime.realtime_api import RealtimeSession

from jarvis.voice.context_delivery import (
    MAX_RECEIPTS,
    ContextWireReceipts,
    PreparedContextWire,
    capture_context_responses,
    enable_native_context_receipts,
    wait_for_context_wire,
)

TOOL = "read_personal_context_for_question"
PACKET = {"status": "selected", "facts": [{"evidence_ref": 1, "text": "fictional"}]}


def _response(call_id="call-1", packet=None, name=TOOL):
    return types.FunctionResponse(
        id=call_id,
        name=name,
        response={"output": json.dumps(PACKET if packet is None else packet)},
    )


def test_receipt_is_exact_bounded_and_connection_scoped():
    book = ContextWireReceipts()
    pending = capture_context_responses([_response()])
    assert book.snapshot() == ()
    first = book.begin()
    book.record(first, pending)
    assert book.matches("call-1", TOOL, PACKET)
    assert not book.matches("other-call", TOOL, PACKET)
    assert not book.matches("call-1", "prepare_project_turn", PACKET)
    assert not book.matches("call-1", TOOL, {"status": "selected"})
    # Reusing the same ID for different evidence is not a valid receipt.
    book.record(first, capture_context_responses([_response(packet={"changed": 1})]))
    assert not book.matches("call-1", TOOL, PACKET)
    second = book.begin()
    book.record(first, pending)
    assert not book.snapshot()
    for i in range(MAX_RECEIPTS + 1):
        book.record(second, capture_context_responses([_response(str(i))]))
    assert len(book.snapshot()) == MAX_RECEIPTS
    assert not book.matches("0", TOOL, PACKET)
    assert book.matches(str(MAX_RECEIPTS), TOOL, PACKET)
    book.end(second)
    assert not book.snapshot()


def test_error_and_other_tool_do_not_attest_context():
    responses = [
        _response(name="search_web"),
        types.FunctionResponse(
            id="error", name=TOOL, response={"error": "unavailable"}
        ),
        types.FunctionResponse(id="invalid", name=TOOL, response={"output": "no json"}),
    ]
    assert capture_context_responses(responses) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "failed", "obsolete"])
async def test_pinned_native_sender_attests_only_current_successful_send(outcome):
    # Exercise the pinned SDK's actual serialized send loop, with a fake wire
    # and no network. The native hook is installed through model.session().
    started = asyncio.Event()
    release = asyncio.Event()
    sent = asyncio.Event()
    finish = asyncio.Event()

    class Wire:
        async def send_tool_response(self, *, function_responses):
            assert function_responses[0].id == "call-1"
            started.set()
            await release.wait()
            if outcome == "failed":
                raise RuntimeError("synthetic wire failure")
            sent.set()

    wire = Wire()
    message = types.LiveClientToolResponse(function_responses=[_response()])
    drained = asyncio.Event()

    async def messages():
        yield message
        drained.set()
        await finish.wait()

    native = SimpleNamespace(
        _session_lock=asyncio.Lock(),
        _session_should_close=asyncio.Event(),
        _active_session=wire,
        _msg_ch=messages(),
        _unsent_item_ids=set(),
        _session_error=None,
    )
    native._mark_restart_needed = lambda **_: None
    native._send_task = lambda connection: RealtimeSession._send_task(
        native, connection
    )
    model = SimpleNamespace(session=lambda: native)
    enable_native_context_receipts(model)
    assert model.session() is native
    book = native._jarvis_context_receipts
    task = asyncio.create_task(native._send_task(wire))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert not book.snapshot()  # queue and in-flight send are not receipts
        if outcome == "obsolete":
            native._active_session = object()
        release.set()
        if outcome == "failed":
            await asyncio.wait_for(task, timeout=1)
            assert native._session_error is not None
            assert not book.snapshot()
        else:
            await asyncio.wait_for(drained.wait(), timeout=1)
            assert sent.is_set()
            assert book.matches("call-1", TOOL, PACKET) == (outcome == "success")
    finally:
        release.set()
        finish.set()
        await asyncio.wait_for(task, timeout=1)
    assert not book.snapshot()  # closed wire cannot attest a later request


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [False, True])
async def test_wait_for_receipt_resolves_send_race_without_rebinding(reconnect):
    book = ContextWireReceipts()
    connection = book.begin()
    (receipt,) = capture_context_responses([_response()])
    prepared = PreparedContextWire(
        book, connection, receipt.call_id, receipt.tool, receipt.payload_sha256
    )
    session = SimpleNamespace(
        current_agent=SimpleNamespace(
            realtime_llm_session=SimpleNamespace(_jarvis_context_receipts=book)
        )
    )
    pending = asyncio.create_task(wait_for_context_wire(session, (prepared,)))
    await asyncio.sleep(0)
    assert not pending.done()
    if reconnect:
        book.begin()
    book.record(connection, (receipt,))
    assert await pending is not reconnect
