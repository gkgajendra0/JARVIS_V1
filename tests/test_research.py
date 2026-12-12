import asyncio
from datetime import UTC, datetime

import pytest

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.knowledge.research import (
    CurrentResearchService,
    EvidenceSource,
    ProviderResearchEvidence,
    ResearchMode,
    ResearchStatus,
)
from jarvis.knowledge.research_providers import (
    ExaWebResearchProvider,
    build_current_research_service,
)
from jarvis.voice.research_tools import ResearchAgentTools


def _source(
    domain: str, path: str = "/", *, excerpt: str = "evidence"
) -> EvidenceSource:
    return EvidenceSource(
        source_id=f"src-{domain}-{path}",
        url=f"https://{domain}{path}",
        title=domain,
        domain=domain,
        retrieved_at=datetime.now(UTC),
        excerpt=excerpt,
    )


class _FakeProvider:
    provider_name = "fake"
    model_name = "fake-search"

    def __init__(
        self,
        evidence: ProviderResearchEvidence | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.evidence = evidence or ProviderResearchEvidence(sources=())
        self.error = error
        self.calls: list[tuple[str, ResearchMode]] = []
        self.closed = False

    def research(self, query: str, mode: ResearchMode) -> ProviderResearchEvidence:
        self.calls.append((query, mode))
        if self.error is not None:
            raise self.error
        return self.evidence

    def close(self) -> None:
        self.closed = True


class _QuotaError(RuntimeError):
    status_code = 429


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("current", ResearchMode.CURRENT),
        ("FACT-CHECK", ResearchMode.FACT_CHECK),
        (" authoritative ", ResearchMode.AUTHORITATIVE),
    ],
)
def test_research_mode_parses_bounded_values(
    value: str, expected: ResearchMode
) -> None:
    assert ResearchMode.parse(value) is expected


def test_research_mode_rejects_unknown_value() -> None:
    with pytest.raises(ValueError, match="unsupported research mode"):
        ResearchMode.parse("whatever")


@pytest.mark.asyncio
async def test_current_research_marks_one_source_as_web_researched() -> None:
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    service = CurrentResearchService(provider)

    result = await service.research("current example", mode=ResearchMode.CURRENT)

    assert result.status is ResearchStatus.WEB_RESEARCHED
    assert result.ok is True
    assert result.query == "current example"
    assert provider.calls == [("current example", ResearchMode.CURRENT)]


@pytest.mark.asyncio
async def test_fact_check_requires_multiple_source_domains() -> None:
    service = CurrentResearchService(
        _FakeProvider(ProviderResearchEvidence(sources=(_source("example.com"),)))
    )

    result = await service.research("Is this true?", mode=ResearchMode.FACT_CHECK)

    assert result.status is ResearchStatus.INSUFFICIENT_EVIDENCE
    assert result.reason_code == "fact_check_requires_multiple_source_domains"


@pytest.mark.asyncio
async def test_fact_check_accepts_multiple_source_domains() -> None:
    service = CurrentResearchService(
        _FakeProvider(
            ProviderResearchEvidence(
                sources=(_source("one.example"), _source("two.example"))
            )
        )
    )

    result = await service.research("Is this true?", mode=ResearchMode.FACT_CHECK)

    assert result.status is ResearchStatus.MULTI_SOURCE_RESEARCHED
    assert result.ok is True


@pytest.mark.asyncio
async def test_authoritative_mode_accepts_curated_first_party_docs() -> None:
    service = CurrentResearchService(
        _FakeProvider(
            ProviderResearchEvidence(
                sources=(_source("ai.google.dev", "/gemini-api/docs/models"),)
            )
        )
    )

    result = await service.research(
        "What does Google document?", mode=ResearchMode.AUTHORITATIVE
    )

    assert result.status is ResearchStatus.AUTHORITATIVE_SOURCE_PRESENT
    assert result.ok is True


@pytest.mark.asyncio
async def test_authoritative_mode_fails_closed_for_unknown_domain() -> None:
    service = CurrentResearchService(
        _FakeProvider(
            ProviderResearchEvidence(sources=(_source("random-university.edu"),))
        )
    )

    result = await service.research(
        "What does the regulator require?", mode=ResearchMode.AUTHORITATIVE
    )

    assert result.status is ResearchStatus.INSUFFICIENT_EVIDENCE
    assert result.reason_code == "authoritative_source_not_observed"


@pytest.mark.asyncio
async def test_provider_quota_failure_keeps_exact_failure_class() -> None:
    service = CurrentResearchService(
        _FakeProvider(error=_QuotaError("quota exceeded for this account"))
    )

    result = await service.research("What happened today?")

    assert result.status is ResearchStatus.RESEARCH_UNAVAILABLE
    assert result.reason_code == "research_quota_exhausted"
    assert result.sources == ()


def test_exa_provider_normalizes_realistic_sdk_results() -> None:
    class _FakeExa:
        def search(self, query: str, **kwargs: object):
            assert query == "latest Gemini API"
            assert kwargs["type"] == "auto"
            assert kwargs["contents"] == {"highlights": True}
            return {
                "results": [
                    {
                        "title": "Gemini API docs",
                        "url": "https://ai.google.dev/gemini-api/docs",
                        "publishedDate": "2026-09-02T00:00:00Z",
                        "highlights": ["Gemini 3.8 Flash is generally available."],
                    }
                ]
            }

    provider = ExaWebResearchProvider()
    provider._client = _FakeExa()  # type: ignore[assignment]

    evidence = provider.research("latest Gemini API", ResearchMode.CURRENT)

    assert len(evidence.sources) == 1
    source = evidence.sources[0]
    assert source.domain == "ai.google.dev"
    assert source.excerpt == "Gemini 3.8 Flash is generally available."
    assert source.published_at == "2026-09-02T00:00:00Z"
    assert evidence.usage == {
        "search_requests": 1.0,
        "content_pages": 1.0,
    }
    costs = provider.estimate_costs(evidence.usage)
    assert len(costs) == 2
    assert sum(item.estimated_cost_usd or 0.0 for item in costs) == pytest.approx(0.008)


def test_research_builder_is_independent_of_active_ai_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("EXA_API_KEY", raising=False)

    runtime = build_current_research_service()

    assert runtime.provider_name == "exa"
    assert runtime.model_name == "exa-search"


@pytest.mark.asyncio
async def test_voice_stable_definition_is_blocked_before_network_research() -> None:
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    service = CurrentResearchService(provider)
    conversation = ConversationSession(session_id="stable-research-gate")
    conversation.start()
    latest = conversation.accept_turn(ConversationRole.USER, "What is a SQL join?")
    tools = ResearchAgentTools(service, conversation)

    payload = await tools.research("SQL join definition", mode="current")

    assert provider.calls == []
    assert payload["ok"] is False
    assert payload["status"] == "research_not_warranted"
    assert payload["reason"] == "research_not_warranted_by_current_user_request"
    assert payload["canonical_user_turn_id"] == latest.turn_id


@pytest.mark.asyncio
async def test_voice_explicit_current_request_can_reach_web_provider() -> None:
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("ai.google.dev"),))
    )
    service = CurrentResearchService(provider)
    conversation = ConversationSession(session_id="current-research-gate")
    conversation.start()
    latest = conversation.accept_turn(
        ConversationRole.USER,
        "Search the web and tell me the latest Gemini API recommendation.",
    )
    tools = ResearchAgentTools(service, conversation)

    payload = await tools.research("latest Gemini API recommendation", mode="current")

    assert provider.calls == [
        ("latest Gemini API recommendation", ResearchMode.CURRENT)
    ]
    assert payload["ok"] is True
    assert payload["canonical_user_turn_id"] == latest.turn_id


@pytest.mark.asyncio
async def test_voice_brain_can_issue_subquery_but_canonical_turn_remains_anchored() -> (
    None
):
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("docs.snowflake.com"),))
    )
    service = CurrentResearchService(provider)
    conversation = ConversationSession(session_id="research-session")
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Old question")
    conversation.accept_turn(ConversationRole.ASSISTANT, "Old answer")
    latest = conversation.accept_turn(
        ConversationRole.USER,
        "Research what changed in Snowflake today and verify the release notes.",
    )
    tools = ResearchAgentTools(service, conversation)

    payload = await tools.research(
        "Snowflake release notes September 2026",
        mode="authoritative",
    )

    assert provider.calls == [
        ("Snowflake release notes September 2026", ResearchMode.AUTHORITATIVE)
    ]
    assert payload["ok"] is True
    assert payload["canonical_user_turn_id"] == latest.turn_id


@pytest.mark.asyncio
async def test_research_service_closes_provider() -> None:
    provider = _FakeProvider()
    service = CurrentResearchService(provider)

    await service.close()

    assert provider.closed is True


@pytest.mark.asyncio
async def test_research_waits_for_current_activity_not_old_research_request() -> None:
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    conversation = ConversationSession(session_id="research-currentness")
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Research overseas jobs")
    conversation.begin_user_activity()
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    task = asyncio.create_task(tools.research("overseas jobs"))
    await asyncio.sleep(0)
    assert provider.calls == []
    latest = conversation.accept_turn(ConversationRole.USER, "Stop talking")
    payload = await asyncio.wait_for(task, timeout=1)
    assert payload["status"] == "research_not_warranted"
    assert payload["canonical_user_turn_id"] == latest.turn_id
    assert provider.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply,query,interrupted,intervening,expected",
    [
        (
            "Search for overseas jobs Snowflake dbt Python",
            "overseas jobs Snowflake dbt Python",
            False,
            False,
            True,
        ),
        (
            "Snowflake dbt Python",
            "overseas jobs Snowflake dbt Python",
            False,
            False,
            False,
        ),
        (
            "That is unrelated. Explain Python instead",
            "overseas jobs Python",
            False,
            False,
            False,
        ),
        (
            "Snowflake but do not share Python",
            "overseas jobs Python",
            False,
            False,
            False,
        ),
        (
            "Do not search for overseas jobs Snowflake",
            "overseas jobs Snowflake",
            False,
            False,
            False,
        ),
        (
            "Search for overseas jobs Snowflake dbt",
            "overseas jobs Snowflake dbt",
            True,
            False,
            False,
        ),
        (
            "Search for overseas jobs Snowflake dbt",
            "overseas jobs Snowflake dbt",
            False,
            True,
            False,
        ),
        ("Snowflake dbt", "overseas jobs Snowflake Java", False, False, False),
        ("Snowflake dbt", "unrelated query Snowflake dbt", False, False, False),
        ("Stop search", "overseas jobs stop search", False, False, False),
    ],
)
async def test_research_clarification_is_one_turn_and_grounded(
    reply, query, interrupted, intervening, expected
) -> None:
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Research overseas jobs")
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    question = "What technologies do you use?"
    pending = await tools.research(
        "overseas jobs", clarification_question=question
    )
    assert pending["status"] == "clarification_required"
    assert provider.calls == []
    conversation.accept_turn(
        ConversationRole.ASSISTANT, question, interrupted=interrupted
    )
    if intervening:
        conversation.accept_turn(ConversationRole.USER, "Other subject")
    conversation.accept_turn(ConversationRole.USER, reply)
    payload = await tools.research(query, continue_clarification=True)
    assert payload["ok"] is expected
    assert len(provider.calls) == int(expected)
    duplicate = await tools.research(query, continue_clarification=True)
    assert duplicate["ok"] is False
    assert len(provider.calls) == int(expected)


@pytest.mark.asyncio
async def test_public_research_rejects_stale_response_handle():
    from types import SimpleNamespace

    from livekit.agents.llm import ToolError

    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    conversation = ConversationSession()
    conversation.start()
    conversation.begin_user_activity()
    conversation.accept_turn(ConversationRole.USER, "Research overseas jobs")
    old = SimpleNamespace(id="old", interrupted=False)
    conversation.bind_response_request(old.id)
    conversation.begin_user_activity()
    latest = conversation.accept_turn(ConversationRole.USER, "Latest Snowflake release")
    new = SimpleNamespace(id="new", interrupted=False)
    conversation.bind_response_request(new.id)
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    with pytest.raises(ToolError, match="superseded"):
        await tools.tools[0](SimpleNamespace(speech_handle=old), "overseas jobs")
    assert provider.calls == []
    result = await tools.tools[0](
        SimpleNamespace(speech_handle=new), "latest Snowflake release"
    )
    assert result["ok"]
    assert result["canonical_user_turn_id"] == latest.turn_id
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_clarification_cannot_be_bypassed_by_omitting_flag():
    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Research overseas jobs")
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    question = "What technologies do you use?"
    await tools.research("overseas jobs", clarification_question=question)
    conversation.accept_turn(ConversationRole.ASSISTANT, question)
    conversation.accept_turn(ConversationRole.USER, "Explain Python today instead")
    for flag in (False, True, False):
        result = await tools.research(
            "overseas jobs Python", continue_clarification=flag
        )
        assert not result["ok"]
    assert provider.calls == []


@pytest.mark.asyncio
async def test_expired_clarification_cannot_authorize_search():
    from dataclasses import replace

    provider = _FakeProvider(
        ProviderResearchEvidence(sources=(_source("example.com"),))
    )
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Research overseas jobs")
    tools = ResearchAgentTools(CurrentResearchService(provider), conversation)
    question = "What technologies do you use?"
    await tools.research("overseas jobs", clarification_question=question)
    tools._pending = replace(tools._pending, expires_at=0.0)
    conversation.accept_turn(ConversationRole.ASSISTANT, question)
    conversation.accept_turn(ConversationRole.USER, "Search for overseas jobs Snowflake")
    result = await tools.research(
        "overseas jobs Snowflake", continue_clarification=True
    )
    assert not result["ok"]
    assert provider.calls == []
