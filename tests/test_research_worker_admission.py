"""Research currentness is enforced where the external request is sent.

Checking currentness before scheduling is not enough: the provider call runs
in a worker thread that may start later (busy executor) or after the request
was superseded. Cancelling the awaiting coroutine cannot retract a request the
worker already sent; the result is then discarded, never published.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from livekit.agents.llm import ToolError

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.knowledge.research import (
    CurrentResearchService,
    EvidenceSource,
    ProviderResearchEvidence,
    ResearchMode,
    ResearchSuperseded,
)
from jarvis.voice.research_tools import ResearchAgentTools


def _evidence():
    return ProviderResearchEvidence(
        sources=(
            EvidenceSource(
                source_id="src-example",
                url="https://example.com/a",
                title="Example",
                domain="example.com",
                retrieved_at=datetime.now(UTC),
                excerpt="Evidence.",
            ),
        )
    )


class RecordingProvider:
    provider_name = "fake"
    model_name = "fake-search"

    def __init__(self, *, block: threading.Event | None = None) -> None:
        self.calls: list[str] = []
        self.entered = threading.Event()
        self.block = block

    def research(self, query, mode):
        self.calls.append(query)
        self.entered.set()
        if self.block is not None:
            self.block.wait(5)
        return _evidence()

    def close(self):
        pass


def current_conversation(text="Search the latest Snowflake release"):
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, text)
    handle = SimpleNamespace(id="reply", interrupted=False)
    conversation.bind_response_request(handle.id)
    return conversation, handle


@pytest.mark.asyncio
async def test_queued_worker_never_dispatches_after_supersession():
    """The provider worker is queued behind a busy executor thread. The
    response is interrupted at the instant that thread frees up, before the
    event loop polls currentness again: only a worker-entry check stops it."""
    provider = RecordingProvider()
    conversation, handle = current_conversation()
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    loop = asyncio.get_running_loop()
    release = threading.Event()
    busy = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(busy)

    def occupy():
        release.wait(5)
        handle.interrupted = True  # barge-in lands as the worker becomes free

    try:
        blocker = loop.run_in_executor(busy, occupy)
        call = asyncio.create_task(
            tools.tools[0](
                SimpleNamespace(speech_handle=handle), "latest Snowflake release"
            )
        )
        await asyncio.sleep(0.1)  # dispatch is queued behind the busy worker
        assert provider.calls == []
        release.set()
        await blocker
        with pytest.raises(ToolError, match="superseded"):
            await asyncio.wait_for(call, 2)
        await asyncio.sleep(0.1)
        assert provider.calls == []
    finally:
        release.set()
        busy.shutdown(wait=True)
        loop.set_default_executor(ThreadPoolExecutor())


@pytest.mark.asyncio
async def test_admission_is_checked_inside_the_worker_at_entry():
    provider = RecordingProvider()
    service = CurrentResearchService(provider)
    with pytest.raises(ResearchSuperseded):
        await service.research(
            "latest release", mode=ResearchMode.CURRENT, admission=lambda: False
        )
    assert provider.calls == []

    def explode():
        raise RuntimeError("currentness unknown")

    with pytest.raises(ResearchSuperseded):
        await service.research("latest release", admission=explode)
    assert provider.calls == []
    result = await service.research("latest release", admission=lambda: True)
    assert result.ok and provider.calls == ["latest release"]


@pytest.mark.asyncio
async def test_superseded_after_dispatch_discards_the_result(caplog):
    """An already-sent request cannot be retracted; its result is withheld."""
    block = threading.Event()
    provider = RecordingProvider(block=block)
    observed = []
    conversation, handle = current_conversation()
    tools = ResearchAgentTools(
        CurrentResearchService(provider),
        conversation,
        result_observer=observed.append,
    )
    caplog.set_level("INFO", logger="jarvis.knowledge.research")
    call = asyncio.create_task(
        tools.tools[0](
            SimpleNamespace(speech_handle=handle), "latest Snowflake release"
        )
    )
    await asyncio.wait_for(asyncio.to_thread(provider.entered.wait, 2), 3)
    conversation.begin_user_activity()
    with pytest.raises(ToolError, match="superseded"):
        await asyncio.wait_for(call, 2)
    await asyncio.sleep(0.05)  # the discarded dispatch observes its cancellation
    block.set()
    assert provider.calls == ["latest Snowflake release"]  # sent once, not retried
    assert observed == []  # stale result never published
    assert "external_request_sent=True" in caplog.text


@pytest.mark.asyncio
async def test_repeated_cancellation_does_not_dispatch_twice():
    block = threading.Event()
    provider = RecordingProvider(block=block)
    service = CurrentResearchService(provider)
    admitted = True
    task = asyncio.create_task(
        service.research("latest release", admission=lambda: admitted)
    )
    await asyncio.wait_for(asyncio.to_thread(provider.entered.wait, 2), 3)
    task.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    block.set()
    assert provider.calls == ["latest release"]


@pytest.mark.asyncio
async def test_fresh_explicit_request_after_rejected_clarification_still_works():
    provider = RecordingProvider()
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Research overseas jobs")
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    question = "What technologies do you use?"
    await tools.research("overseas jobs", clarification_question=question)
    conversation.accept_turn(ConversationRole.ASSISTANT, question)
    conversation.accept_turn(ConversationRole.USER, "Snowflake, but keep it private")
    rejected = await tools.research(
        "overseas jobs Snowflake", continue_clarification=True
    )
    assert not rejected["ok"] and provider.calls == []
    conversation.accept_turn(ConversationRole.USER, "Search for remote Snowflake jobs")
    fresh = await tools.research("remote Snowflake jobs")
    assert fresh["ok"] and provider.calls == ["remote Snowflake jobs"]
