"""Owner notices: few, deduplicated, durable, confirmed only once spoken."""

from __future__ import annotations

import pytest

from jarvis.improvement import notices

DAY = 86_400.0


def _take(path, now):
    claimed = notices.claim(path=path, now=now)
    if claimed is None:
        return []
    notices.confirm(claimed.token, path=path, now=now)
    return claimed.notices


def test_notices_are_few_deduplicated_and_critical_first(tmp_path):
    path = tmp_path / "notices.db"
    assert notices.notify("review", "fix-a", "A fix is ready.", path=path, now=1)
    assert not notices.notify("review", "fix-a", "A fix is ready.", path=path, now=2)
    notices.notify("intervention", "need-label", "I need your label.", path=path, now=3)
    notices.notify("critical", "rolled", "I rolled back.", path=path, now=4)
    with pytest.raises(ValueError):
        notices.notify("chatty", "x", "hello", path=path)
    first = _take(path, 10)
    assert [n.kind for n in first] == ["critical", "intervention"]
    assert [n.kind for n in _take(path, 11)] == ["review"]
    assert _take(path, 12) == []
    # Delivered recently: not repeated; after a week it may come back.
    assert not notices.notify("review", "fix-a", "again", path=path, now=13)
    assert notices.notify("review", "fix-a", "again", path=path, now=13 + 8 * DAY)
    assert notices.spoken_text(first).startswith("Before we start")


def test_a_notice_not_spoken_is_never_lost(tmp_path):
    path = tmp_path / "notices.db"
    notices.notify("critical", "rolled", "I rolled back.", path=path, now=1)
    claimed = notices.claim(path=path, now=10, lease_seconds=60)
    assert [n.key for n in claimed.notices] == ["rolled"]
    # Claimed by one conversation: another does not speak it as well ...
    assert notices.claim(path=path, now=20) is None
    # ... but if that one never confirms (JARVIS stopped), the lease ends.
    again = notices.claim(path=path, now=71)
    assert [n.key for n in again.notices] == ["rolled"]
    notices.release(again.token, path=path)  # speech failed
    assert [n.key for n in notices.pending(path=path, now=72)] == ["rolled"]
    # A late confirm of the expired first claim changes nothing.
    notices.confirm(claimed.token, path=path, now=73)
    assert [n.key for n in notices.pending(path=path, now=74)] == ["rolled"]
    # While pending it is not queued twice.
    assert not notices.notify("critical", "rolled", "again", path=path, now=75)


def _write_many(path, prefix, count):
    for i in range(count):
        assert notices.notify("review", f"{prefix}-{i}", "ready", path=path)


def test_notices_survive_concurrent_writers(tmp_path):
    """Review 25 Dec (CI): a writer must never fail on a busy database, in
    threads or in separate processes (voice runtime, supervisor, builder)."""
    import multiprocessing
    import threading

    path = tmp_path / "notices.db"
    errors = []

    def writer(n):
        try:
            _write_many(path, f"t{n}", 20)
        except Exception as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    context = multiprocessing.get_context("spawn")
    processes = [
        context.Process(target=_write_many, args=(path, f"p{n}", 20)) for n in range(3)
    ]
    for worker in (*threads, *processes):
        worker.start()
    for worker in (*threads, *processes):
        worker.join(120)
    assert errors == []
    assert all(p.exitcode == 0 for p in processes)
    assert len(notices.pending(path=path)) == 6 * 20 + 3 * 20


@pytest.mark.asyncio
async def test_notices_are_spoken_only_after_the_first_answer(tmp_path, monkeypatch):
    import asyncio

    from jarvis.conversation import ConversationRole, ConversationSession
    from jarvis.voice.runtime import _deliver_improvement_notices

    path = tmp_path / "notices.db"
    monkeypatch.setattr(notices, "default_notices_path", lambda: path)
    notices.notify("review", "fix-b", "A fix is ready for review.", path=path)
    conversation = ConversationSession()
    conversation.start()
    spoken = []

    async def speak(text):
        spoken.append(text)
        return True

    end = asyncio.Event()
    task = asyncio.create_task(_deliver_improvement_notices(conversation, speak, end))
    await asyncio.sleep(0.7)
    assert spoken == []
    conversation.begin_user_activity()
    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "open notepad")
    conversation.accept_turn(ConversationRole.ASSISTANT, "Done.")
    await asyncio.wait_for(task, 5)
    assert spoken and "A fix is ready for review." in spoken[0]
    assert notices.pending(path=path) == []


@pytest.mark.asyncio
async def test_a_notice_whose_speech_failed_stays_pending(tmp_path, monkeypatch):
    from jarvis.conversation import ConversationRole, ConversationSession
    from jarvis.voice.runtime import _deliver_improvement_notices

    path = tmp_path / "notices.db"
    monkeypatch.setattr(notices, "default_notices_path", lambda: path)
    notices.notify("critical", "c", "I rolled back.", path=path)
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "hi")
    conversation.accept_turn(ConversationRole.ASSISTANT, "Hello.")

    async def interrupted(_text):
        return False

    await _deliver_improvement_notices(
        conversation, interrupted, __import__("asyncio").Event()
    )
    assert [n.key for n in notices.pending(path=path)] == ["c"]
