"""An untranscribed provider generation must not lend its PCM to the next turn."""

import asyncio
import time

import pytest
from test_voice_request_audio import _status
from test_voice_request_audio import heard as heard_fixture
from test_voice_request_lifecycle import OTHER, OWNER, _until
from test_voice_request_lifecycle import lab as project_lab

from jarvis.voice.speaker_turn_evidence import SpeakerTurnStatus

lab = project_lab
heard = heard_fixture


@pytest.mark.asyncio
async def test_wordless_previous_answer_does_not_claim_next_speakers_transcript(heard):
    await heard.start()
    await heard.say(OWNER, 2.5)
    heard.gemini_answers("", "Hmm?")
    book = heard.runtime._request_audio
    assert await _until(lambda: book.next_answered() is not None, 2.0)
    owner_epoch = heard.conversation.user_activity_epoch
    await heard.say(OTHER, 2.5)
    other_epoch = heard.conversation.user_activity_epoch
    assert other_epoch == owner_epoch + 1
    heard.gemini_turn_complete()
    await asyncio.sleep(0.1)
    started = time.monotonic()
    request = "Tell me the hotel too."
    heard.gemini_answers(request, "The hotel.")
    await asyncio.sleep(0.1)
    heard.gemini_turn_complete()
    assert await _until(lambda: _status(heard, request) is not None, 3.0)
    turn = next(t for t in heard.conversation.turns if t.text == request)
    assert turn.user_activity_epoch == other_epoch
    assert _status(heard, request) is SpeakerTurnStatus.NON_OWNER
    await asyncio.sleep(0.3)
    assert heard.heard_since(started) == 0
