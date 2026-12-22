"""recall: the application chooses what is read; the session's rules still hold.

Real PersonalContextSession, real fictional SQLite memory, real learning grant.
"""

import pytest
from context_query_helpers import context_session, seed_item

from jarvis.voice import recall_tool
from jarvis.voice.recall_tool import (
    RecallAgentTools,
    choose_scopes,
    recall_enabled,
    render_recall_note,
    search_words,
)


class _History:
    def __init__(self, rows=(), status="ok"):
        self.queries = []
        self._rows = list(rows)
        self._status = status

    async def search_history(self, query, **kwargs):
        self.queries.append(query)
        self.options = kwargs
        return {
            "status": self._status if self._rows else "no_match",
            "history": self._rows,
        }


@pytest.mark.asyncio
async def test_recall_releases_vehicle_facts_for_a_hinglish_question(
    learning, authority_parts
):
    await seed_item(learning, "Jimny")
    await seed_item(learning, "Royal Enfield Classic 350")
    await seed_item(learning, "Pixel 10", "device")
    question = "Abhi mere paas kaun kaun si gaadiyan hain?"
    async with context_session(learning, question) as (s, _, _):
        tools = RecallAgentTools(personal=s, question_getter=lambda: question)
        result = await tools.recall_for("which vehicles do I have")
        note = result["memory"]
        assert result["status"] == "found"
        assert "Jimny" in note and "Royal Enfield Classic 350" in note
        assert "Pixel 10" not in note  # another scope was not released
        assert "Roman-script Hinglish" in note.splitlines()[-1]
        assert len(s._released) == 2 and s._release_path == "query"
        # A second recall in the same turn returns the same release, no more.
        again = await tools.recall_for("phones?")
        assert again["memory"] == note
        assert await s.allow_audio()
    assert len(authority_parts.hello.calls) == 1  # one Hello for the session


@pytest.mark.asyncio
async def test_recall_with_no_matching_fact_releases_nothing(learning):
    await seed_item(learning, "Jimny")
    question = "Meri behen ka favourite colour kya hai?"
    async with context_session(learning, question) as (s, _, _):
        tools = RecallAgentTools(personal=s, question_getter=lambda: question)
        result = await tools.recall_for(question)
        assert result["status"] == "nothing_saved" and "Jimny" not in result["memory"]
        assert not s._released
        assert recall_tool.GAPS.items()[-1].question == question


@pytest.mark.asyncio
async def test_recall_after_a_legacy_read_does_not_widen_the_release(learning):
    await seed_item(learning, "Jimny")
    await seed_item(learning, "Pixel 10", "device")
    question = "Which phone and which car do I have?"
    async with context_session(learning, question) as (s, _, _):
        catalog = await s.catalog()
        assert (await s.read(catalog["catalog_id"], [0]))["status"] == "selected"
        result = await RecallAgentTools(
            personal=s, question_getter=lambda: question
        ).recall_for(question)
        assert result["status"] == "nothing_saved"
        assert any(
            issue.startswith("facts_invalid_selection") for issue in result["issues"]
        )


@pytest.mark.asyncio
async def test_recall_combines_facts_and_saved_conversation(learning):
    await seed_item(learning, "Jimny")
    question = "Jimny kab aayi thi?"
    history = _History(
        [
            {
                "role": "owner",
                "date": "2026-10-24",
                "text": "Jimny le li! October mein delivery.",
            },
            {
                "role": "owner",
                "date": "2026-11-02",
                "text": "Galat bola tha, Jimny September mein aayi thi.",
                "from_project": "Garage",
            },
        ]
    )
    async with context_session(learning, question) as (s, _, _):
        tools = RecallAgentTools(
            personal=s, project_turns=history, question_getter=lambda: question
        )
        note = (await tools.recall_for("when did the jimny arrive"))["memory"]
    assert history.queries == [search_words(question)]
    assert history.options == {"rerank": question, "previous": None}
    lines = note.splitlines()
    assert lines[1].startswith("Current facts JARVIS has checked")
    assert any("Jimny" in line and "state owned" in line for line in lines)
    assert "- 2026-11-02 owner (project: Garage): Galat bola tha" in note
    assert tools.last_note == note


@pytest.mark.asyncio
async def test_history_only_recall_and_unavailable_history():
    question = "Kitchen ke baad kya kaam baaki hai?"
    rows = [
        {"role": "owner", "date": "2026-12-12", "text": "Bathroom ki tiles baaki hain."}
    ]
    found = await RecallAgentTools(
        project_turns=_History(rows), question_getter=lambda: question
    ).recall_for(question)
    assert found["status"] == "found" and "Bathroom ki tiles" in found["memory"]

    class Broken:
        async def search_history(self, query, **kwargs):
            raise RuntimeError("PRIVATE-CANARY")

    broken = await RecallAgentTools(project_turns=Broken()).recall_for(question)
    assert broken["status"] == "nothing_saved"
    assert broken["issues"] == ["history_unavailable"]
    assert "PRIVATE-CANARY" not in str(broken)


@pytest.mark.asyncio
async def test_recall_refuses_empty_or_oversized_questions():
    tools = RecallAgentTools(project_turns=_History())
    assert (await tools.recall_for(""))["reason"] == "question_required"
    assert (await tools.recall_for("x" * 3000))["reason"] == "question_too_long"
    assert (await tools.recall({"question": None}))["reason"] == "question_required"


def test_choose_scopes_ranks_scopes_and_never_names_a_label():
    class Record:
        def __init__(self, text):
            self.normalized_text = text

    snapshot = type(
        "S",
        (),
        {
            "entries": (
                (Record("Pixel 10; state=owned"), "owned_item.device"),
                (Record("Jimny; state=owned"), "owned_item.vehicle"),
                (Record("Tata Tigor; state=not_owned"), "owned_item.vehicle"),
                (Record("vegetarian"), "food_preference"),
            )
        },
    )()
    candidates = choose_scopes(snapshot, "Meri gaadiyan kaunsi hain?")
    assert [r.scope_key for r in candidates[0]] == ["owned_item.vehicle"]
    assert all(r.target_quote is None for c in candidates for r in c)
    assert choose_scopes(snapshot, "Aaj mausam kaisa hai?") == []
    assert choose_scopes(type("E", (), {"entries": ()})(), "gaadi") == []


def test_render_note_and_setting():
    note = render_recall_note([], [], "Did I buy a Thar?", today="2026-12-21")
    assert note.splitlines() == [
        "Today is 2026-12-21.",
        "Nothing saved matches this question.",
        "Reply language: the owner asked in English; answer in English.",
    ]
    assert recall_enabled({}) and recall_enabled({"JARVIS_MEMORY_RECALL": "on"})
    assert not recall_enabled({"JARVIS_MEMORY_RECALL": "OFF"})
    assert "gaadi" in search_words("Meri gaadiyan?") or "car" in search_words(
        "Meri gaadiyan?"
    )
