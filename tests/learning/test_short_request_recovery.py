"""Short speech cannot authorize facts, but may receive one neutral retry."""

import time
from types import SimpleNamespace

import pytest
from test_verified_follow_up import follow_up as shared_follow_up
from test_verified_follow_up import lab as shared_lab
from test_voice_request_lifecycle import OWNER, _prepared, _until

from jarvis.config import JarvisConfig
from jarvis.voice.canonical_active_speaker_runtime import (
    CanonicalActiveSpeakerRuntimeController,
)

follow_up = shared_follow_up
lab = shared_lab


@pytest.mark.asyncio
async def test_short_private_question_is_withheld_and_marks_neutral_recovery(follow_up):
    wake = follow_up
    await wake.say(OWNER, 1.0)
    started = time.monotonic()
    wake.gemini_answers("Which vehicle?", "The private Jimny.", input_finished=True)
    assert await _until(lambda: wake.ended, 4)
    assert wake.heard_since(started) == 0
    assert getattr(wake.runtime, "_short_speech_recovery_pending", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up", [True], indirect=True)
async def test_independently_verified_repeat_answers_in_a_fresh_session(
    follow_up, monkeypatch
):
    wake = follow_up
    notices = []

    async def notice(output, *, instructions, label):
        assert wake.runtime._live_session is None
        notices.append(instructions)

    monkeypatch.setattr(wake.runtime, "_speak_ephemeral_realtime_message", notice)
    previous_model = wake.model
    await wake.say(OWNER, 1)
    started = time.monotonic()
    wake.gemini_answers("Which vehicle?", "The private Jimny.", input_finished=True)
    assert await _until(
        lambda: (
            wake.model is not previous_model
            and wake.runtime._agent_state == "listening"
        ),
        12,
    )
    assert wake.heard_since(started) == 0
    assert len(notices) == 1
    assert wake.runtime._follow_up_listening
    # A new PCM capture and a new canonical request; no replay of short input.
    await wake.say(OWNER, 2)
    await _prepared(wake, "Please tell me which vehicle we chose for Nepal trip.")
    answered = time.monotonic()
    wake.gemini_answers("", "You chose the Jimny.")
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.heard_since(answered) > 0, 3)
    assert len(notices) == 1


@pytest.mark.asyncio
async def test_short_recovery_clears_private_context_and_retries_once():
    class Runtime(CanonicalActiveSpeakerRuntimeController):
        sessions = 0

        async def _run_one_session_owned(self, **kwargs):
            self.sessions += 1
            self._short_speech_recovery_pending = True
            self._live_session = None

        async def _speak_ephemeral_realtime_message(
            self, output, *, instructions, label
        ):
            assert self._live_session is None
            notices.append((instructions, label))

    notices = []
    runtime = Runtime(JarvisConfig(), SimpleNamespace(output=object()))
    await runtime._run_one_session()
    assert runtime.sessions == 2
    assert len(notices) == 1
    assert "full sentence" in notices[0][0]
    assert "Jimny" not in notices[0][0]
    assert not runtime._follow_up_listening


@pytest.mark.asyncio
async def test_shutdown_does_not_start_short_recovery():
    runtime = CanonicalActiveSpeakerRuntimeController(
        JarvisConfig(), SimpleNamespace(output=object())
    )
    runtime._short_speech_recovery_pending = True
    runtime._shutdown.set()
    assert not await runtime._recover_short_voice_request()
