"""Owner, 26 Dec 2026: "I ask again and again but no response"."""

from __future__ import annotations

import asyncio
import types

import pytest

from jarvis.voice import turn_guard
from jarvis.voice.turn_guard import (
    ANSWER_AGAIN,
    LONGER,
    MOMENT,
    NO_ANSWER,
    NOT_HEARD,
    WORKING,
    TurnGuard,
)


class World:
    def __init__(self):
        self.now = 100.0
        self.played = 3
        self.thinking = self.speaking = self.background = self.paused = False
        self.question = False
        self.guard = TurnGuard(
            say=None,
            played=lambda: self.played,
            thinking=lambda: self.thinking,
            speaking=lambda: self.speaking,
            background=lambda: self.background,
            paused=lambda: self.paused,
            question_open=lambda: self.question,
            clock=lambda: self.now,
        )

    def speak(self, seconds=1.5, text="open the garage list"):
        self.guard.owner_started()
        self.wait(seconds)
        self.guard.owner_stopped()
        self.wait(0.8)
        if text:
            self.guard.owner_said(text)

    def wait(self, seconds):
        """Said meanwhile, as (seconds from now, sentence)."""

        out = []
        for step in range(round(seconds * 10)):
            self.now += 0.1
            sentence = self.guard.due()
            if sentence:
                out.append((round((step + 1) / 10), sentence))
        return out


def said(events):
    return [sentence for _, sentence in events]


def test_a_normal_answer_needs_no_word_from_the_guard():
    world = World()
    world.speak()
    world.thinking = True
    assert world.wait(2) == []
    world.thinking, world.played = False, 4
    assert world.wait(60) == []


def test_a_slow_answer_gets_no_apology_first():
    # Owner PC, 26 Dec, game running: "Are you there?" - "Yes." after 7.7 s.
    world = World()
    world.speak(text="are you there")
    assert world.wait(6.9) == []
    world.played += 1
    assert world.wait(60) == []


def test_an_answer_before_the_transcript_counts():
    world = World()
    world.guard.owner_started()
    world.wait(1.5)
    world.guard.owner_stopped()
    world.wait(0.5)
    world.played += 1
    world.wait(0.4)
    world.guard.owner_said("what time is it")
    assert world.wait(60) == []


def test_slow_work_is_announced_and_not_endlessly():
    world = World()
    world.speak()
    world.thinking = True
    events = world.wait(300)
    assert said(events) == [MOMENT, WORKING, LONGER, WORKING]
    assert events[0][0] <= 6


def test_silence_with_nothing_running_is_admitted_within_seconds():
    world = World()
    world.speak()
    events = world.wait(60)
    assert said(events) == [NO_ANSWER]
    assert 8 <= events[0][0] <= 11


def test_work_that_ends_without_a_reply_is_admitted_too():
    world = World()
    world.speak()
    world.thinking = True
    assert said(world.wait(10)) == [MOMENT]
    world.thinking = False
    assert said(world.wait(30)) == [NO_ANSWER]


def test_stray_words_get_at_most_one_apology_in_a_conversation():
    world = World()
    world.speak(text="planos")
    assert world.wait(30) == []
    world.speak(text="and now the news")
    assert said(world.wait(30)) == [NO_ANSWER]
    world.speak(text="in other news today")
    assert world.wait(30) == []


def test_stop_expects_no_reply():
    world = World()
    world.guard.owner_said("stop", reply_expected=False)
    assert world.wait(30) == []


def test_nothing_is_said_over_anyone_or_while_paused():
    world = World()
    world.speak()
    world.paused = True
    assert world.wait(30) == []
    world.paused = False
    world.guard.owner_started()
    assert world.wait(10) == []


def test_speech_that_never_became_words_is_mentioned_once():
    world = World()
    world.speak(text=None)
    assert said(world.wait(30)) == [NOT_HEARD]
    world.speak(text=None)
    assert world.wait(30) == []
    noise = World()
    noise.speak(seconds=0.3, text=None)
    assert noise.wait(30) == []


def test_a_short_answer_that_never_became_words_is_asked_for_again():
    # Owner PC, 26 Dec: "Should I close ...?" - "Yes" (0.5 s, no transcript),
    # then 50 seconds of silence.
    world = World()
    world.speak()
    world.played += 1
    world.wait(1)
    world.question = True
    world.speak(seconds=0.5, text=None)
    events = world.wait(20)
    assert said(events) == [ANSWER_AGAIN]
    assert events[0][0] <= 3
    world.speak(seconds=0.5, text="yes")
    world.question = False
    world.played += 1
    assert world.wait(20) == []
    world.question = True
    for _ in range(5):
        world.speak(seconds=0.5, text=None)
        world.wait(10)
    assert world.guard._answers_again == 2  # noise cannot repeat it for ever


def test_quiet_background_work_is_mentioned():
    world = World()
    world.speak()
    world.played += 1  # "I'm on it."
    world.background = True
    events = world.wait(200)
    assert said(events) == [WORKING] * 3
    assert events[0][0] >= 25


@pytest.mark.asyncio
async def test_its_own_sentence_is_not_the_answer(monkeypatch):
    monkeypatch.setattr(turn_guard, "_POLL_SECONDS", 0.001)
    state = types.SimpleNamespace(now=0.0, played=0, thinking=True)
    spoken, given_up = [], []

    async def say(text):
        spoken.append(text)
        state.played += 1

    def clock():
        state.now += 0.05
        return state.now

    guard = TurnGuard(
        say=say,
        played=lambda: state.played,
        thinking=lambda: state.thinking,
        speaking=lambda: False,
        no_answer=lambda: given_up.append(True),
        clock=clock,
    )
    guard.owner_said("find the report")
    task = asyncio.create_task(guard.run())
    while len(spoken) < 2:
        await asyncio.sleep(0.001)
    assert guard.unanswered
    state.thinking = False
    while not given_up:
        await asyncio.sleep(0.001)
    task.cancel()
    assert spoken == [MOMENT, WORKING, NO_ANSWER]


@pytest.mark.asyncio
async def test_wired_into_the_live_session(monkeypatch):
    from tests.test_voice_runtime import ack_runtime

    from jarvis.conversation import ConversationRole
    from jarvis.voice import own_voice

    monkeypatch.setattr(turn_guard, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(turn_guard, "_PROGRESS", ((0.1, MOMENT), (9.0, WORKING)))
    monkeypatch.setattr(turn_guard, "_IDLE_SECONDS", 0.1)
    monkeypatch.setattr(turn_guard, "_LEAST_WAIT", 0.1)
    runtime, session, _audio = ack_runtime()
    heard = []

    async def play(_output, recording):
        heard.append(recording.decode())

    monkeypatch.setattr(own_voice, "play", play)
    runtime._own_voice = own_voice.OwnVoice(None)
    runtime._own_voice._fixed = {p: p.encode() for p in turn_guard.PHRASES}
    bridges = []
    factory = runtime._session_factory
    runtime._session_factory = lambda config: (
        bridges.append(factory(config)) or (bridges[-1])
    )
    session.agent_state = "listening"
    task = asyncio.create_task(runtime._run_one_session())
    await asyncio.wait_for(session.started.wait(), 1)
    try:
        bridge = bridges[0][1]
        turn = bridge.conversation.accept_turn(ConversationRole.USER, "find the report")
        session.agent_state = "thinking"
        bridge._notify_accepted_turn(turn)
        await asyncio.sleep(0.3)
        assert heard == [MOMENT]
        assert not task.done()
        session.agent_state = "listening"  # the work ended without a word
        # Apologised, then a fresh session listens (the fake cannot be reused).
        with pytest.raises(RuntimeError, match="cannot start a closed"):
            await asyncio.wait_for(task, 2)
        assert heard == [MOMENT, NO_ANSWER]
        assert len(bridges) == 2
    finally:
        runtime.request_shutdown()
        await asyncio.gather(task, return_exceptions=True)
