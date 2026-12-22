"""recall in the daily tool set and instructions (fictional data only)."""

from __future__ import annotations

from types import SimpleNamespace

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice import agent as agent_module
from jarvis.voice import canonical_active_speaker_runtime as active
from jarvis.voice.personal_context import PersonalContextAgentTools


def _session(**overrides):
    values = {
        "supports_question_query": True,
        "supports_topic_resume": False,
        "_topic_continuity": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _conversation(text="Meri gaadiyan kaunsi hain?"):
    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, text)
    return conversation


def _ids(tools):
    return [getattr(tool, "id", None) for tool in tools]


def test_recall_replaces_the_model_driven_reads(monkeypatch):
    monkeypatch.delenv("JARVIS_MEMORY_RECALL", raising=False)
    personal_tools = PersonalContextAgentTools(_session()).tools
    assert "read_personal_context_for_question" in _ids(personal_tools)
    tools = active._with_recall(
        personal_tools, _conversation(), personal=_session(), project_turns=None
    )
    ids = _ids(tools)
    assert "recall" in ids and "read_personal_context_for_question" not in ids
    # The correction route keeps its catalog and read.
    assert {"personal_context_catalog", "read_personal_context"} <= set(ids)


def test_recall_off_or_without_memory_changes_nothing(monkeypatch):
    personal_tools = PersonalContextAgentTools(_session()).tools
    monkeypatch.setenv("JARVIS_MEMORY_RECALL", "off")
    assert (
        active._with_recall(
            personal_tools, _conversation(), personal=_session(), project_turns=None
        )
        == personal_tools
    )
    monkeypatch.delenv("JARVIS_MEMORY_RECALL")
    assert (
        active._with_recall([], _conversation(), personal=None, project_turns=None)
        == []
    )


def test_recall_searches_the_owners_accepted_words(monkeypatch):
    monkeypatch.delenv("JARVIS_MEMORY_RECALL", raising=False)
    seen = []

    class History:
        async def search_history(self, query, **kwargs):
            seen.append(query)
            seen.append(kwargs)
            return {"status": "no_match", "history": []}

    import asyncio

    tools = active._with_recall(
        [],
        _conversation("Spiti trip ka budget kitna hai?"),
        personal=None,
        project_turns=History(),
    )
    (recall,) = tools
    result = asyncio.run(recall({"question": "trip budget"}))
    assert result["status"] == "nothing_saved"
    assert seen and "spiti" in seen[0] and "budget" in seen[0]
    assert seen[1] == {"rerank": "Spiti trip ka budget kitna hai?", "previous": None}


def test_recall_follow_up_searches_with_the_previous_owner_turn(monkeypatch):
    monkeypatch.delenv("JARVIS_MEMORY_RECALL", raising=False)
    seen = []

    class History:
        async def search_history(self, query, **kwargs):
            seen.append((query, kwargs))
            return {"status": "no_match", "history": []}

    import asyncio

    conversation = _conversation("Pixel 10 ka camera kaisa hai?")
    conversation.accept_turn(ConversationRole.USER, "Aur uski battery?")
    (recall,) = active._with_recall(
        [], conversation, personal=None, project_turns=History()
    )
    asyncio.run(recall({"question": "battery"}))
    query, options = seen[0]
    assert "pixel" in query and "battery" in query
    assert options == {
        "rerank": "Aur uski battery?",
        "previous": "Pixel 10 ka camera kaisa hai?",
    }


def test_agent_instructions_send_memory_reads_to_recall(monkeypatch):
    monkeypatch.delenv("JARVIS_MEMORY_RECALL", raising=False)
    tools = active._with_recall(
        PersonalContextAgentTools(_session()).tools,
        _conversation(),
        personal=_session(),
        project_turns=None,
    )
    agent = agent_module.JarvisVoiceAgent(tools=tools, personal_learning_mode="apply")
    text = agent.instructions
    assert agent_module.RECALL_INSTRUCTIONS in text
    assert "then read_personal_context with up to four relevant" not in text
    assert "read_personal_context_for_question with one to four" not in text
    assert "personal_context_catalog" in text  # corrections still use the catalog


def test_project_history_instruction_points_at_recall():
    text = agent_module.with_recall_instructions(
        agent_module.PROJECT_MEMORY_INSTRUCTIONS
    )
    assert (
        "search_project_history" not in text
        and "For older details call recall;" in text
    )
