"""Owner PC, 26 Dec 2026: JARVIS went silent and dropped "close Notepad"."""

from __future__ import annotations

import asyncio
import types

import pytest
from tests import test_windows_practical_commands as practical

from jarvis.voice.contested_recovery import ContestedRecovery
from jarvis.voice.hands_goal_tools import plain_command_for
from jarvis.voice.system_speech import SystemSpeaker

world = practical.world


class Handle:
    def __init__(self, finished):
        self.interrupted = False
        self._done = asyncio.get_running_loop().create_future()
        if finished:
            self._done.set_result(None)

    async def wait_for_playout(self):
        await asyncio.shield(self._done)

    def interrupt(self):
        self.interrupted = True
        if not self._done.done():
            self._done.set_result(None)


class Voice:
    def __init__(self, speaks):
        self.speaks = list(speaks)
        self.handles, self.local, self.segments, self.turns = [], [], 0, 0

    def request(self, _text):
        speaks = self.speaks.pop(0) if self.speaks else False
        self.segments += bool(speaks)
        self.handles.append(Handle(speaks))
        return self.handles[-1]

    async def say(self, text):
        self.local.append(text)

    def speaker(self, **kwargs):
        # ``played`` is read before the request, so it must lag by one look.
        return SystemSpeaker(
            request=self.request,
            played=lambda: self.segments,
            busy=lambda: False,
            user_turns=lambda: self.turns,
            local=self.say,
            start_seconds=0.12,
            **kwargs,
        )


@pytest.mark.asyncio
async def test_the_model_speaks_it():
    voice = Voice([True])
    assert await voice.speaker()("Notepad is open.") is True
    assert voice.local == []


@pytest.mark.asyncio
async def test_a_silent_model_is_released_and_the_windows_voice_says_it():
    voice = Voice([])
    assert await voice.speaker()("Notepad is open.") is True
    assert [h.interrupted for h in voice.handles] == [True, True]
    assert voice.local == ["Notepad is open."]


@pytest.mark.asyncio
async def test_owner_speech_releases_an_unspoken_request_at_once():
    voice = Voice([])
    speaker = voice.speaker()
    task = asyncio.create_task(speaker("Notepad is open."))
    await asyncio.sleep(0.03)
    speaker.owner_spoke()
    assert voice.handles[0].interrupted is True
    voice.turns += 1  # and what they said was a new request
    assert await task is False
    assert len(voice.handles) == 1
    assert voice.local == []


@pytest.mark.asyncio
async def test_a_noise_does_not_lose_the_sentence():
    voice = Voice([False, True])
    speaker = voice.speaker()
    task = asyncio.create_task(speaker("Should I close Steam?"))
    await asyncio.sleep(0.03)
    speaker.owner_spoke()  # a click, no words followed
    assert await task is True
    assert len(voice.handles) == 2


def contested(world, **kwargs):
    said, restarts = [], []

    async def speak(text):
        said.append(text)

    async def settled():
        return None

    conversation = types.SimpleNamespace(
        session_id=world.conversation.session_id,
        contested=True,
        user_speaking=False,
        user_activity_ended_at=0.0,
    )
    recovery = ContestedRecovery(
        conversation=conversation,
        speak=speak,
        restart=lambda: restarts.append(True),
        answerer=lambda _sid: None,
        command=plain_command_for,
        settled=settled,
        clock=lambda: 100.0,
        **kwargs,
    )
    return recovery, said, restarts


def utter(world, text):
    world.conversation.begin_user_activity()
    return world.conversation.accept_turn(practical.ConversationRole.USER, text)


async def finish(recovery):
    while recovery._tasks:
        await asyncio.gather(*recovery._tasks)


@pytest.mark.asyncio
async def test_a_plain_command_is_carried_out_even_while_contested(world):
    recovery, said, restarts = contested(world)
    recovery.observe_turn(utter(world, "Jarvis, now close Notepad."))
    await finish(recovery)
    assert world.lifecycle.calls == [("close", "Notepad")]
    assert said == ["Done."]
    assert restarts == [True]


@pytest.mark.asyncio
async def test_other_words_are_still_asked_again(world):
    recovery, said, restarts = contested(world)
    recovery.observe_turn(utter(world, "tell him I will be late"))
    await finish(recovery)
    assert world.lifecycle.calls == []
    assert said == ["Sorry, I lost track for a moment. Please say that again."]
    assert restarts == [True]


@pytest.mark.asyncio
async def test_a_contest_without_new_words_restarts_by_itself(world, monkeypatch):
    monkeypatch.setattr("jarvis.voice.contested_recovery._POLL_SECONDS", 0.01)
    recovery, said, restarts = contested(world)
    await asyncio.wait_for(recovery.watch(), 2)
    assert restarts == [True]
    assert said == []


@pytest.mark.asyncio
async def test_a_model_guess_is_never_handed_to_the_operator(world, monkeypatch):
    from jarvis.operator import service as operator_module

    goals = []
    fake = types.SimpleNamespace(
        busy=lambda: False, start=lambda goal, **_: goals.append(goal) or {"ok": True}
    )
    monkeypatch.setattr(operator_module, "_SERVICE", fake)
    failed = {"ok": False, "status": "failed", "planning_failure": "timeout"}
    hand = world.tools._hand_to_operator
    assert hand(failed, [], "कर रहे हो क्या?", "close_app", '{"app":"Notepad"}') is failed
    assert goals == []
    handed = hand(failed, [], "Notepad ko hatao", "close_app", '{"app":"Notepad"}')
    assert handed["status"] == "handed_to_operator"


# --- wired into the live voice session ------------------------------------------


@pytest.mark.asyncio
async def test_the_operator_speaks_through_the_live_session(monkeypatch):
    from tests.test_voice_runtime import FakeLocalStatusSpeech, ack_runtime

    from jarvis.operator import service as operator_module
    from jarvis.voice import system_speech

    # Short waits; the real class and the real session wiring.
    real = system_speech.SystemSpeaker
    monkeypatch.setattr(
        system_speech,
        "SystemSpeaker",
        lambda **kwargs: real(**{**kwargs, "start_seconds": 0.15}),
    )
    operator = operator_module.OperatorService(
        runtime=None, brain_factory=lambda: None, steps_factory=lambda *_: None
    )
    monkeypatch.setattr(operator_module, "_SERVICE", operator)
    runtime, session, audio = ack_runtime()
    windows_voice = FakeLocalStatusSpeech()
    runtime._local_status_speech = windows_voice
    task = asyncio.create_task(runtime._run_one_session())
    await asyncio.wait_for(session.started.wait(), 1)
    try:
        # The model stays silent: released twice, then the Windows voice.
        await asyncio.wait_for(operator._say("Notepad is open."), 3)
        assert windows_voice.spoken == ["Notepad is open."]
        # (The fake ends every later reply at once after the first release.)
        assert len(session.handles) == 2
        assert session.handles[0].interrupt_calls == 1
        assert "Notepad is open." in session.generated_replies[0]["instructions"]

        # The owner starts to speak before any audio: released at once.
        session.reply_release.clear()
        says = asyncio.create_task(operator._say("Steam is open."))
        await asyncio.sleep(0.05)
        waiting = session.handles[-1]
        assert waiting.interrupt_calls == 0
        session.emit("user_state_changed", types.SimpleNamespace(new_state="speaking"))
        assert waiting.interrupt_calls == 1

        # A click, no words: it is said again, and this time the model speaks.
        session.reply_release.clear()
        await asyncio.sleep(0.12)
        audio.output.started_segment_sequence += 1
        session.reply_release.set()
        await asyncio.wait_for(says, 3)
        assert windows_voice.spoken == ["Notepad is open."]
    finally:
        runtime.request_shutdown()
        await asyncio.wait_for(task, 2)
