"""Owner run 20 Dec: "Send it." was ignored after the conversation was contested."""

from __future__ import annotations

import asyncio
import types

import pytest

from jarvis.voice.contested_recovery import ContestedRecovery


class _Conversation:
    session_id = "s1"
    contested = True
    user_speaking = False
    user_activity_ended_at = 0.0


class _Desktop:
    def __init__(self, outcome=None, question="press ENTER in WhatsApp"):
        self.outcome = outcome
        self.question = question
        self.answered = []

    def pending_question(self):
        return self.question

    async def answer_pending(self, turn):
        self.answered.append(turn.text)
        return self.outcome


def _turn(text, role="user"):
    return types.SimpleNamespace(role=types.SimpleNamespace(value=role), text=text)


def _recovery(desktop, conversation=None, clock=lambda: 100.0):
    spoken, restarts = [], []

    async def speak(text):
        spoken.append(text)

    recovery = ContestedRecovery(
        conversation=conversation or _Conversation(),
        speak=speak,
        restart=lambda: restarts.append(True),
        answerer=lambda sid: desktop,
        clock=clock,
    )
    return recovery, spoken, restarts


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_an_answer_to_a_pending_send_is_carried_out_then_the_session_restarts():
    desktop = _Desktop({"declined": False, "result": {"ok": True}})
    recovery, spoken, restarts = _recovery(desktop)
    recovery.observe_turn(_turn("Send it."))
    await _settle()
    assert desktop.answered == ["Send it."]
    assert spoken == ["Done."] and restarts == [True]


@pytest.mark.asyncio
async def test_a_no_is_acknowledged():
    recovery, spoken, restarts = _recovery(_Desktop({"declined": True}))
    recovery.observe_turn(_turn("nahi"))
    await _settle()
    assert spoken == ["Okay, I won't do that."] and restarts == [True]


@pytest.mark.asyncio
async def test_anything_else_gets_an_apology_and_a_fresh_session():
    recovery, spoken, restarts = _recovery(_Desktop(None))
    recovery.observe_turn(_turn("Open Chrome."))
    await _settle()
    assert spoken == ["Sorry, I lost track for a moment. Please say that again."]
    assert restarts == [True]


@pytest.mark.asyncio
async def test_nothing_happens_while_the_conversation_is_not_contested():
    conversation = _Conversation()
    conversation.contested = False
    recovery, spoken, restarts = _recovery(_Desktop(None), conversation)
    recovery.observe_turn(_turn("Open Chrome."))
    recovery.observe_turn(_turn("Done.", role="assistant"))
    await _settle()
    assert spoken == [] and restarts == []


@pytest.mark.asyncio
async def test_a_swallowed_confirmation_is_asked_aloud_once(monkeypatch):
    monkeypatch.setattr("jarvis.voice.contested_recovery._POLL_SECONDS", 0.01)
    recovery, spoken, _ = _recovery(_Desktop(None), clock=lambda: 100.0)
    watch = asyncio.create_task(recovery.watch())
    await asyncio.sleep(0.08)
    watch.cancel()
    assert spoken == ["Should I press ENTER in WhatsApp? Please say yes or no."]


@pytest.mark.asyncio
async def test_the_question_waits_while_the_owner_is_speaking(monkeypatch):
    monkeypatch.setattr("jarvis.voice.contested_recovery._POLL_SECONDS", 0.01)
    conversation = _Conversation()
    conversation.user_speaking = True
    recovery, spoken, _ = _recovery(_Desktop(None), conversation)
    watch = asyncio.create_task(recovery.watch())
    await asyncio.sleep(0.05)
    watch.cancel()
    assert spoken == []
