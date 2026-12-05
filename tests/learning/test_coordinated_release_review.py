"""Release 4 reconciliation regressions for consent and scoped reads."""

from unittest.mock import AsyncMock

import pytest
from context_query_helpers import context_session, seed_item
from test_slice1_pr_c import seed_plan

from jarvis.conversation import ConversationRole
from jarvis.memory import query
from jarvis.memory.explicit import ExplicitMemoryAuthorizationError
from jarvis.voice.memory_tools import MemoryAgentTools


QUESTION = "Remember my devices are a Dell XPS and an iPad Air."
VALUE = "a Dell XPS and an iPad Air"


@pytest.mark.asyncio
async def test_owned_list_membership_is_not_read_without_consent(learning, monkeypatch):
    lookup = AsyncMock(return_value={"dell xps", "ipad air"})
    monkeypatch.setattr(learning.service, "current_owned_item_labels", lookup)
    async with context_session(learning, QUESTION, delegated=False) as (s, c, _):
        tools = MemoryAgentTools(learning.service, c, personal_context=s)
        with pytest.raises(PermissionError, match="consent"):
            await tools.remember(predicate="devices", value=VALUE)
        lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_owned_list_duplicate_result_is_protected_by_read_authority(learning):
    await seed_item(learning, "Dell XPS", "device")
    await seed_item(learning, "iPad Air", "device")
    async with context_session(learning, QUESTION) as (s, c, _):
        tools = MemoryAgentTools(learning.service, c, personal_context=s)
        result = await tools.remember(predicate="devices", value=VALUE)
        assert result["ok"]
        assert result["saved"] == []
        assert result["already_saved"] == ["Dell XPS", "iPad Air"]
        assert s._protected
        assert s._operation == "read"


@pytest.mark.asyncio
async def test_owned_list_lookup_rejects_a_replaced_request(learning, monkeypatch):
    async with context_session(learning, QUESTION) as (s, c, _):

        async def lookup():
            c.accept_turn(ConversationRole.USER, "A different question.")
            return {"dell xps", "ipad air"}

        monkeypatch.setattr(learning.service, "current_owned_item_labels", lookup)
        tools = MemoryAgentTools(learning.service, c, personal_context=s)
        with pytest.raises(ExplicitMemoryAuthorizationError, match="request changed"):
            await tools.remember(predicate="devices", value=VALUE)


@pytest.mark.asyncio
async def test_read_ceiling_applies_only_to_requested_scope(learning, monkeypatch):
    monkeypatch.setattr(query, "SCOPED_READ_CEILING", 2)
    reader = learning.service.canonical_reader
    await seed_plan(learning, "Trip A")
    await seed_plan(learning, "Trip B")
    car = await seed_item(learning, "Car A")

    with pytest.raises(ValueError, match="learning_scope_too_large"):
        await reader.learning_current_scoped()
    rows = await reader.learning_current_scoped(("owned_item.vehicle",))
    assert [(record.assertion_id, scope) for record, scope in rows] == [
        (car.assertion_id, "owned_item.vehicle")
    ]
    assert len(await reader.learning_current_scoped(("plan",))) == 2
    assert await reader.learning_current_scoped(("owned_item.device",)) == ()

    await seed_plan(learning, "Trip C")
    with pytest.raises(ValueError, match="learning_scope_too_large"):
        await reader.learning_current_scoped(("plan",))
    assert len(await reader.learning_current_scoped(("owned_item.vehicle",))) == 1
