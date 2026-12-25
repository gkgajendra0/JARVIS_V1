"""Failure signals: owner speech that never became words; failed operator goals."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jarvis.conversation import ConversationRole
from jarvis.improvement.signals import configure_improvement_signals
from jarvis.voice.canonical_active_speaker_runtime import UnheardSpeechWatch


class Recorder:
    def __init__(self):
        self.unheard: list[float] = []
        self.operator: list[tuple[str, int]] = []

    def observe_unheard_speech(self, seconds):
        self.unheard.append(seconds)

    def observe_operator_report(self, state, steps):
        self.operator.append((state, steps))


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def recorder():
    rec = Recorder()
    configure_improvement_signals(rec)
    UnheardSpeechWatch.WAIT_SECONDS, saved = 0.01, UnheardSpeechWatch.WAIT_SECONDS
    yield rec
    UnheardSpeechWatch.WAIT_SECONDS = saved
    configure_improvement_signals(None)


@pytest.mark.asyncio
async def test_speech_with_no_transcript_is_recorded(recorder):
    clock = Clock()
    watch = UnheardSpeechWatch(clock=clock)
    turns = [0]
    watch.start(turns[0], echo_possible=False)
    clock.now += 2.5
    watch.stop(lambda: turns[0], still_current=lambda: True)
    await asyncio.sleep(0.05)
    assert recorder.unheard == [2.5]


@pytest.mark.asyncio
async def test_speech_that_became_a_turn_short_noise_and_echo_are_not(recorder):
    clock = Clock()
    turns = [0]
    watch = UnheardSpeechWatch(clock=clock)
    watch.start(turns[0], echo_possible=False)
    clock.now += 2.0
    watch.stop(lambda: turns[0], still_current=lambda: True)
    turns[0] += 1  # the transcript arrived after the speech ended
    watch.start(turns[0], echo_possible=False)
    clock.now += 0.4  # a cough
    watch.stop(lambda: turns[0], still_current=lambda: True)
    watch.start(turns[0], echo_possible=True)  # began while JARVIS spoke
    clock.now += 3.0
    watch.stop(lambda: turns[0], still_current=lambda: True)
    watch.start(turns[0], echo_possible=False)
    clock.now += 3.0
    watch.stop(lambda: turns[0], still_current=lambda: False)  # session gone
    await asyncio.sleep(0.05)
    assert recorder.unheard == []


@pytest.mark.asyncio
async def test_failed_operator_goals_become_signals(recorder):
    from jarvis.operator.service import OperatorService
    from jarvis.operator.task import OperatorReport

    class Task:
        goal = "g"

        def __init__(self, state):
            self.state = state

        async def run(self):
            return OperatorReport(goal="g", state=self.state, steps=4)

    service = OperatorService(
        runtime=None, brain_factory=lambda: None, steps_factory=lambda *a: None
    )
    await service._run(Task("unconfirmed"))
    await service._run(Task("done"))
    assert recorder.operator == [("unconfirmed", 4), ("done", 4)]


def test_signals_record_content_light_incidents():
    from jarvis.improvement.signals import ImprovementSignals

    recorded = []

    class Incidents:
        def record_signal(self, **kwargs):
            recorded.append(kwargs)
            return SimpleNamespace(incident_id="i1", evidence=[1])

    signals = ImprovementSignals(Incidents())
    signals.observe_unheard_speech(2.04)
    signals.observe_operator_report("failed", 7)
    signals.observe_operator_report("done", 3)
    assert [r["evidence_kind"] for r in recorded] == [
        "speech_without_transcript",
        "goal_failed",
    ]
    assert "2.0 s" in recorded[0]["symptom"] and "7 steps" in recorded[1]["symptom"]
    assert ConversationRole.USER  # transcript text is never part of a signal
