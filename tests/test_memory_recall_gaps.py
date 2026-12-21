"""The recall gap list: encrypted store rules and recall wiring. Fictional data."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.memory import recall_gaps
from jarvis.memory.migration_runner import MemoryMigrationRunner
from jarvis.memory.recall_gaps import RecallGapStore
from jarvis.memory.worker import SerialConnectionWorker
from jarvis.voice import canonical_active_speaker_runtime as active
from jarvis.voice.recall_tool import RecallAgentTools, gaps_enabled


def _worker(path):
    def open_connection():
        connection = sqlite3.connect(
            path, check_same_thread=False, isolation_level=None
        )
        MemoryMigrationRunner().apply(connection)
        return connection

    return SerialConnectionWorker(open_connection, thread_name="gap-test")


async def _yes():
    return True


async def _no():
    return False


def test_rows_are_kept_only_when_authorized_and_listed_newest_first(tmp_path):
    async def run():
        worker = _worker(tmp_path / "m.db")
        times = iter(
            [
                datetime(2026, 12, 20, 10, tzinfo=UTC),
                datetime(2026, 12, 21, 10, tzinfo=UTC),
            ]
        )
        store = RecallGapStore(writer=worker, reader=worker, clock=lambda: next(times))
        try:
            assert await store.add(
                "Mera favourite colour?", "nothing_saved", authorized=_yes
            )
            assert not await store.add("Not kept", "nothing_saved", authorized=_no)
            assert not await store.add("   ", "x", authorized=_yes)
            assert await store.add("Plumber kab aayega?", "", authorized=_yes)
            rows = await store.recent()
            assert [r.question for r in rows] == [
                "Plumber kab aayega?",
                "Mera favourite colour?",
            ]
            assert rows[0].reason == "nothing_saved"
            assert await store.clear() == 2 and await store.recent() == ()
        finally:
            await worker.close()

    asyncio.run(run())


def test_old_and_excess_rows_are_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(recall_gaps, "MAX_ROWS", 3)

    async def run():
        worker = _worker(tmp_path / "m.db")
        start = datetime(2026, 11, 1, tzinfo=UTC)
        moments = [start, *(start + timedelta(days=40, minutes=i) for i in range(5))]
        clock = iter(moments)
        store = RecallGapStore(writer=worker, reader=worker, clock=lambda: next(clock))
        try:
            for i in range(len(moments)):
                await store.add(f"question {i}", "nothing_saved", authorized=_yes)
            rows = await store.recent()
            assert [r.question for r in rows] == [
                "question 5",
                "question 4",
                "question 3",
            ]
        finally:
            await worker.close()

    asyncio.run(run())


def _conversation(text):
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, text)
    return conversation


class _Personal:
    def __init__(self, status):
        self.status = status
        self.supports_question_query = True

    async def _learning_session_status(self):
        return self.status

    async def recall_for_question(self, choose):
        return {"status": "no_match", "facts": []}


class _Store:
    def __init__(self):
        self.rows = []

    async def add(self, question, reason, *, authorized):
        if await authorized():
            self.rows.append((question, reason))
            return True
        return False


@pytest.mark.parametrize(("status", "kept"), [("active", 1), ("expired", 0)])
def test_unanswered_question_is_kept_only_in_an_open_memory_session(
    status, kept, monkeypatch
):
    monkeypatch.delenv("JARVIS_MEMORY_RECALL", raising=False)
    monkeypatch.delenv("JARVIS_MEMORY_RECALL_GAPS", raising=False)
    store = _Store()
    (recall,) = active._with_recall(
        [],
        _conversation("Mera favourite colour kya hai?"),
        personal=_Personal(status),
        project_turns=None,
        gap_store=store,
    )
    result = asyncio.run(recall({"question": "favourite colour"}))
    assert result["status"] == "nothing_saved"
    assert len(store.rows) == kept
    if kept:
        assert store.rows[0] == ("Mera favourite colour kya hai?", "nothing_saved")


def test_gap_list_can_be_turned_off_and_never_breaks_an_answer(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_GAPS", "off")
    assert not gaps_enabled()
    store = _Store()
    (recall,) = active._with_recall(
        [],
        _conversation("Mera favourite colour kya hai?"),
        personal=_Personal("active"),
        project_turns=None,
        gap_store=store,
    )
    asyncio.run(recall({"question": "x"}))
    assert store.rows == []

    async def broken(question, reason):
        raise RuntimeError("PRIVATE-CANARY")

    tools = RecallAgentTools(personal=_Personal("active"), gap_sink=broken)
    result = asyncio.run(tools.recall_for("favourite colour?"))
    assert result["status"] == "nothing_saved" and "PRIVATE-CANARY" not in str(result)
