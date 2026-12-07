"""Fresh memory tools cannot inherit another accepted request or activity."""

import pytest
from context_query_helpers import context_session, seed_item
from test_project_voice import Wake, settle
from test_project_voice import lab as project_lab

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.memory.reply_settlement import ReplySettlement
from jarvis.voice.memory_tools import MemoryAgentTools

lab = project_lab


def _tracker(conversation):
    return ReplySettlement(
        speech_feed=True, activity_epoch=lambda: conversation.user_activity_epoch
    )


def test_read_binding_requires_the_exact_accepted_activity():
    c = ConversationSession()
    c.start()
    tracker = _tracker(c)
    c.begin_user_activity()
    original = c.accept_turn(ConversationRole.USER, "What did we decide?")
    tracker.observe(original)
    tracker.speech_started()
    assert tracker.bind_current_request() == original.turn_id
    tracker.speech_finished(tool_call=True, interrupted=False)
    c.begin_user_activity()
    assert tracker.bind_current_request() is None
    newer = c.accept_turn(ConversationRole.USER, "Another question.")
    tracker.observe(newer)
    assert tracker.bind_request() == original.turn_id
    assert tracker.bind_current_request() is None
    tracker.speech_started()
    tracker.speech_finished(tool_call=False, interrupted=True)
    tracker.speech_started()
    assert tracker.bind_current_request() == newer.turn_id
    tracker.close()


def test_tool_before_final_input_does_not_inherit_previous_owner():
    c = ConversationSession()
    c.start()
    tracker = _tracker(c)
    c.begin_user_activity()
    tracker.observe(c.accept_turn(ConversationRole.USER, "Earlier question."))
    c.begin_user_activity()
    tracker.speech_started()
    assert tracker.bind_current_request() is None
    current = c.accept_turn(ConversationRole.USER, "Current question.")
    tracker.observe(current)
    assert tracker.bind_current_request() == current.turn_id
    tracker.close()


@pytest.mark.asyncio
async def test_personal_query_refuses_an_interloper_before_any_release(learning):
    await seed_item(learning, "Fictional vehicle")
    async with context_session(learning, "What vehicles do I own?") as (s, c, _):
        tracker = _tracker(c)
        c.begin_user_activity()
        original = c.accept_turn(ConversationRole.USER, "What vehicles do I own?")
        tracker.observe(original)
        tracker.speech_started()
        assert tracker.bind_current_request() == original.turn_id
        s._request_binding = tracker
        c.begin_user_activity()
        newer = c.accept_turn(ConversationRole.USER, "What vehicles do I own now?")
        tracker.observe(newer)
        tools = MemoryAgentTools(learning.service, c, request_binding=tracker)
        assert not await tools._speaker_verified(newer)
        result = await s.query_for_question([{"scope_key": "owned_item.vehicle"}])
        assert result["status"] == "denied"
        assert not result.get("facts")
        tracker.close()


@pytest.mark.asyncio
async def test_project_tool_cannot_rebind_an_older_chain(lab):
    voice = await lab.runtime()
    wake = Wake(voice)
    await wake.ask("create project called Glacier trip", "Done.")
    await wake.ask("We booked the cabin.", "Noted.")
    tracker = _tracker(wake.conversation)
    wake.speech()
    original = wake.transcript("What did we book?")
    tracker.observe(original)
    tracker.speech_started()
    assert tracker.bind_current_request() == original.turn_id
    wake.turns.bind_request_binding(tracker)
    wake.speech()
    newer = wake.transcript("What did we decide?")
    tracker.observe(newer)
    await settle(voice)
    result = await wake.turns.prepare()
    assert result == {"status": "unavailable", "reason": "request_changed"}
    tracker.close()
    wake.close()
