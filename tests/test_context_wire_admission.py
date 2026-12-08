"""Provider-independent one-shot wire admission contracts."""

import json
from types import SimpleNamespace

import pytest

from jarvis.voice import context_delivery
from jarvis.voice.context_delivery import (
    ContextWireReceipts,
    PreparedContextWire,
    capture_context_responses,
)

TOOL = "read_personal_context_for_question"


def response(call_id="first", *, text="fictional"):
    return SimpleNamespace(
        name=TOOL,
        id=call_id,
        response={"output": json.dumps({"status": "selected", "facts": [text]})},
    )


def prepared(book, result):
    (receipt,) = capture_context_responses([result])
    return PreparedContextWire(
        book, book.connection, receipt.call_id, receipt.tool, receipt.payload_sha256
    )


async def allowed():
    return True


@pytest.mark.asyncio
async def test_consumed_call_cannot_be_admitted_again():
    book = ContextWireReceipts()
    connection = book.begin()
    result = response()
    binding = prepared(book, result)
    assert book.admit_prepared(binding, allowed, still_current=lambda: True)
    assert await book.authorize_send(connection, [result])
    assert not book.admit_prepared(binding, allowed, still_current=lambda: True)
    assert not await book.authorize_send(connection, [result])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["payload", "identity", "tool", "batch"])
async def test_exact_send_batch_rechecked_after_async_validation(change):
    book = ContextWireReceipts()
    connection = book.begin()
    result = response()
    batch = [result]

    async def current():
        if change == "payload":
            result.response = response(text="changed").response
        elif change == "identity":
            result.id = "other"
        elif change == "tool":
            result.name = "search_project_history"
        else:
            batch.append(response("additional"))
        return True

    assert book.admit_prepared(
        prepared(book, result), current, still_current=lambda: True
    )
    assert not await book.authorize_send(connection, batch)


@pytest.mark.asyncio
async def test_duplicate_unadmitted_refusal_ids_are_not_a_valid_batch():
    book = ContextWireReceipts()
    connection = book.begin()
    book.require_admission()
    refusal = SimpleNamespace(
        name=TOOL, id="duplicate", response={"output": '{"status":"denied"}'}
    )
    assert not await book.authorize_send(connection, [refusal, refusal])
    assert await book.authorize_send(connection, [refusal])
    assert not await book.authorize_send(connection, [refusal])


@pytest.mark.asyncio
async def test_admission_bound_never_evicts_consumed_id(monkeypatch):
    monkeypatch.setattr(context_delivery, "MAX_ADMISSION_IDS", 2)
    book = ContextWireReceipts()
    connection = book.begin()
    for call_id in ("one", "two"):
        result = response(call_id)
        assert book.admit_prepared(
            prepared(book, result), allowed, still_current=lambda: True
        )
        assert await book.authorize_send(connection, [result])
    assert not book.admit_prepared(
        prepared(book, response("three")), allowed, still_current=lambda: True
    )
    assert not book.admit_prepared(
        prepared(book, response("one")), allowed, still_current=lambda: True
    )
    next_connection = book.begin()
    assert not await book.authorize_send(connection, [response("one")])
    assert book.admit_prepared(
        prepared(book, response("one")), allowed, still_current=lambda: True
    )
    assert await book.authorize_send(next_connection, [response("one")])
