"""Admission of provider transcripts that are parts of one physical utterance.

Physical run 7bcfc770 (15 Dec): one continuous "open notepad and then type hello
world" was finalized by Gemini as two USER turns, "open note" and "pad and then
type hello world.", both in local activity epoch 3 (local VAD heard no new speech
onset between them). The first request reached Windows Hello before it was
superseded; the second was then cancelled; nothing ran.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from jarvis.capabilities.discovery import CapabilityResolver
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice import hands_goal_tools
from jarvis.voice.hands_goal_tools import HandsGoalAgentTools
from jarvis.voice.hands_transaction import HandsGoalSuperseded


class NoAuthority:
    def authorize(self, prepared):
        raise AssertionError

    def consume(self, authorized):
        raise AssertionError

    def audit_result(self, **kwargs):
        raise AssertionError

    def close(self):
        pass


def _runtime() -> CapabilityRuntime:
    return CapabilityRuntime(
        executors=(),
        resolver=CapabilityResolver((), builtins=()),
        authority=NoAuthority(),
    )


class Orchestrator:
    """Records goals; a goal 'blocks' until a newer utterance supersedes it."""

    def __init__(self, conversation: ConversationSession, *, block_first=False):
        self.goals: list[str] = []
        self.started: list[float] = []
        self._conversation = conversation
        self._block_first = block_first

    async def execute_goal(self, **kwargs):
        self.goals.append(kwargs["goal"])
        self.started.append(time.monotonic())
        if self._block_first and len(self.goals) == 1:
            generation = self._conversation.user_utterance_generation
            # e.g. waiting on Windows Hello: stops at the next lease check
            while self._conversation.user_utterance_generation == generation:
                await asyncio.sleep(0.01)
            raise HandsGoalSuperseded("a newer USER utterance replaced this goal")
        return {"ok": True, "status": "succeeded", "completed_steps": 1}


@pytest.fixture(autouse=True)
def _short_endpoint(monkeypatch):
    monkeypatch.setenv("JARVIS_GEMINI_SILENCE_MS", "400")  # settle = 0.8 s


@pytest.mark.asyncio
async def test_transcript_finalized_mid_speech_waits_and_joins_its_continuation():
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()  # owner starts speaking (epoch 1)
    conversation.accept_turn(ConversationRole.USER, "open note")  # provider split
    orchestrator = Orchestrator(conversation)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)

    first = asyncio.create_task(tools.execute_goal())
    await asyncio.sleep(0.3)
    assert orchestrator.goals == []  # nothing runs, no Hello prompt, mid-utterance

    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "pad and then type hello world.")
    second = await tools.execute_goal()
    held = await first

    assert held["status"] == "superseded"
    assert held["execution_outcome"] == "not_started"
    assert second["ok"] is True
    assert orchestrator.goals == ["open note pad and then type hello world."]


@pytest.mark.asyncio
async def test_exact_physical_order_joins_the_unexecuted_fragment():
    """The 7bcfc770 order: VAD had ended, the first request started and was superseded."""

    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()  # epochs 1..3 as in the log
    conversation.end_user_activity()
    conversation.begin_user_activity()
    conversation.end_user_activity()
    epoch = conversation.begin_user_activity()
    conversation.end_user_activity()
    first_turn = conversation.accept_turn(ConversationRole.USER, "open note")
    orchestrator = Orchestrator(conversation, block_first=True)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)

    first = asyncio.create_task(tools.execute_goal())
    await asyncio.sleep(0.1)
    second_turn = conversation.accept_turn(
        ConversationRole.USER, "pad and then type hello world."
    )
    assert first_turn.user_activity_epoch == second_turn.user_activity_epoch == epoch
    second = await tools.execute_goal()
    superseded = await first

    assert superseded["status"] == "superseded"
    assert superseded["execution_outcome"] == "not_started"
    assert second["ok"] is True
    assert orchestrator.goals == [
        "open note",
        "open note pad and then type hello world.",
    ]


@pytest.mark.asyncio
async def test_a_fragment_that_executed_is_never_joined():
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "open notepad")
    orchestrator = Orchestrator(conversation)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)
    assert (await tools.execute_goal())["ok"] is True

    conversation.accept_turn(ConversationRole.USER, "and type hello")  # same epoch
    await tools.execute_goal()

    assert orchestrator.goals == ["open notepad", "and type hello"]


@pytest.mark.asyncio
async def test_separate_speech_activities_are_separate_instructions():
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "open notepad")
    conversation.begin_user_activity()  # a real pause: new onset, new epoch
    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "open calculator")
    orchestrator = Orchestrator(conversation)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)

    await tools.execute_goal()

    assert orchestrator.goals == ["open calculator"]


@pytest.mark.asyncio
async def test_a_completed_utterance_is_admitted_without_any_hold():
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.end_user_activity()  # VAD end precedes the provider's final
    conversation.accept_turn(ConversationRole.USER, "open notepad")
    orchestrator = Orchestrator(conversation)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)

    started = time.monotonic()
    await tools.execute_goal()

    assert orchestrator.started[0] - started < 0.1


@pytest.mark.asyncio
async def test_continuous_speech_past_the_bound_still_proceeds(monkeypatch):
    monkeypatch.setattr(hands_goal_tools, "_UTTERANCE_SPEECH_MAX_SECONDS", 0.2)
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()  # never ends (e.g. background speech)
    conversation.accept_turn(ConversationRole.USER, "open notepad")
    orchestrator = Orchestrator(conversation)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)

    result = await asyncio.wait_for(tools.execute_goal(), 2)

    assert result["ok"] is True
    assert orchestrator.goals == ["open notepad"]


@pytest.mark.asyncio
async def test_a_stop_in_the_same_activity_is_never_joined_into_an_action():
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.end_user_activity()
    conversation.accept_turn(ConversationRole.USER, "stop")
    orchestrator = Orchestrator(conversation)
    tools = HandsGoalAgentTools(_runtime(), conversation, orchestrator=orchestrator)
    stop = await tools.execute_goal()
    assert stop["status"] == "conversational_stop"

    conversation.accept_turn(ConversationRole.USER, "open notepad")
    await tools.execute_goal()

    assert orchestrator.goals == ["open notepad"]
