"""Standby grounding, runtime owner trust (flag) and catalogue refresh."""

from __future__ import annotations

import threading
import time
import types

import pytest

from jarvis.authority.session import AuthoritySession
from jarvis.authority.types import ActionAttributes, TrustTier
from jarvis.capabilities.authority_bridge import CapabilityAuthorityBroker
from jarvis.capabilities.execution import PreparedCapability
from jarvis.capabilities.models import CapabilityRequest
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice.standby_tools import StandbyAgentTools

# -- standby grounding -------------------------------------------------------------


def _standby(text: str | None):
    conversation = ConversationSession()
    conversation.start()
    if text is not None:
        conversation.accept_turn(ConversationRole.USER, text)
    calls: list[int] = []
    clock = [0.0]
    tools = StandbyAgentTools(
        lambda: calls.append(1) or True, conversation, clock=lambda: clock[0]
    )
    return tools, conversation, calls, clock


async def _invoke(tools):
    return await tools.enter_standby(types.SimpleNamespace())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["Goodbye Jarvis", "bas itna hi", "ठीक है, बाय", "Thanks, that's all", "so jao"],
)
async def test_standby_with_closing_words_is_accepted(text):
    tools, _, calls, _ = _standby(text)
    assert "accepted" in await _invoke(tools)
    assert calls == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Okay. Andhra Bank", "Notepad kholo", None])
async def test_ungrounded_standby_asks_first_and_does_not_transition(text):
    tools, _, calls, _ = _standby(text)
    result = await _invoke(tools)
    assert "NOT started" in result
    assert calls == []


@pytest.mark.asyncio
async def test_short_affirmative_confirms_a_standby_question_only_within_window():
    tools, conversation, calls, clock = _standby("Okay. Andhra Bank")
    await _invoke(tools)
    # 13 Dec stability brief (D): a confirmation must answer the question JARVIS
    # actually asked, so the assistant's question turn is now part of the setup.
    conversation.accept_turn(ConversationRole.ASSISTANT, "Shall I stand by?")
    conversation.accept_turn(ConversationRole.USER, "haan")
    clock[0] = 5.0
    assert "accepted" in await _invoke(tools)
    assert calls == [1]
    # A later "haan" without a fresh question does not end the conversation.
    conversation.accept_turn(ConversationRole.USER, "haan")
    assert "NOT started" in await _invoke(tools)
    assert calls == [1]


@pytest.mark.asyncio
async def test_affirmative_after_window_expiry_is_not_confirmation():
    tools, conversation, calls, clock = _standby("Andhra Bank")
    await _invoke(tools)
    clock[0] = 31.0
    conversation.accept_turn(ConversationRole.USER, "yes")
    assert "NOT started" in await _invoke(tools)
    assert calls == []


# -- runtime owner trust -----------------------------------------------------------


class _Strong:
    def __init__(self) -> None:
        self.calls = 0

    def verify_and_resolve(self, *, proposal, session_id):
        self.calls += 1
        return types.SimpleNamespace(
            granted=True,
            approval=types.SimpleNamespace(approval_id=f"approval-{self.calls}"),
            verification=types.SimpleNamespace(reason_codes=()),
        )


class _Canonical:
    def __init__(self) -> None:
        self.contexts = []

    def evaluate(self, *, proposal, context, approval_id):
        self.contexts.append(context)
        return types.SimpleNamespace(
            effect=__import__(
                "jarvis.authority.types", fromlist=["x"]
            ).AuthorityEffect.ALLOW,
            execution_permit=types.SimpleNamespace(permit_id="p"),
            reason_codes=(),
        )

    def invalidate_session(self, session_id):
        pass


class _Approvals:
    def request(self, proposal, *, session_id, requirement, ttl_seconds):
        return types.SimpleNamespace(approval_id="a")

    def grant(self, approval_id, *, proposal, session_id, method):
        return types.SimpleNamespace(approval_id=approval_id)


def _windows(generation=0, unlocked=True, user="u1"):
    return AuthoritySession(
        session_id="wts:1",
        windows_session_id=1,
        windows_user_sid_hash=user,
        active_unlocked=unlocked,
        generation=generation,
        created_at_monotonic=100.0,
    )


def _broker(flag: bool, state: dict):
    broker = CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(current_session=lambda: state["w"]),
        runtime_owner_trust=flag,
    )
    broker._authority = _Canonical()
    broker._strong = _Strong()
    broker._approvals = _Approvals()
    return broker


def _prepared(conversation_id: str, attributes=None):
    request = CapabilityRequest(
        session_id=conversation_id,
        capability_key="local:apps",
        operation="open_app",
        parameters={"app": "Calculator"},
    )
    return PreparedCapability(
        request=request,
        target={"app": "calc"},
        parameters=dict(request.parameters),
        material_summary="Open Calculator",
        attributes=attributes or ActionAttributes(private_read=True),
        execution_payload={},
    )


def test_runtime_owner_trust_is_off_by_default_hello_per_wake_session(monkeypatch):
    monkeypatch.delenv("JARVIS_RUNTIME_OWNER_TRUST", raising=False)
    state = {"w": _windows()}
    broker = CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(current_session=lambda: state["w"])
    )
    broker._authority, broker._strong, broker._approvals = (
        _Canonical(),
        _Strong(),
        _Approvals(),
    )
    broker.authorize(_prepared("wake-1"))
    broker.authorize(_prepared("wake-2"))
    assert broker._strong.calls == 2


def test_runtime_owner_trust_reuses_hello_across_wake_sessions_when_enabled():
    state = {"w": _windows()}
    broker = _broker(True, state)
    broker.authorize(_prepared("wake-1"))
    broker.invalidate_session("wake-1")  # conversation ended
    second = broker.authorize(_prepared("wake-2"))
    assert broker._strong.calls == 1
    assert second.context.trust_tier is TrustTier.CORROBORATED_OWNER


@pytest.mark.parametrize(
    "change",
    [
        {"generation": 1},  # lock/unlock or reconnect
        {"user": "u2"},  # different Windows user
    ],
)
def test_runtime_owner_trust_is_invalidated_by_windows_session_change(change):
    state = {"w": _windows()}
    broker = _broker(True, state)
    broker.authorize(_prepared("wake-1"))
    state["w"] = _windows(**change)
    with pytest.raises(Exception, match="changed"):
        broker.authorize(_prepared("wake-2"))
    broker.authorize(_prepared("wake-3"))
    assert broker._strong.calls == 2


def test_runtime_owner_trust_is_invalidated_by_lock():
    state = {"w": _windows()}
    broker = _broker(True, state)
    broker.authorize(_prepared("wake-1"))
    state["w"] = _windows(unlocked=False)
    with pytest.raises(Exception, match="not active and unlocked"):
        broker.authorize(_prepared("wake-2"))
    state["w"] = _windows()
    broker.authorize(_prepared("wake-3"))
    assert broker._strong.calls == 2


def test_runtime_owner_trust_expires():
    state = {"w": _windows()}
    now = [0.0]
    broker = CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(current_session=lambda: state["w"]),
        runtime_owner_trust=True,
        clock=lambda: now[0],
        trusted_session_ttl_seconds=60,
    )
    broker._authority, broker._strong, broker._approvals = (
        _Canonical(),
        _Strong(),
        _Approvals(),
    )
    broker.authorize(_prepared("wake-1"))
    now[0] = 61.0
    broker.authorize(_prepared("wake-2"))
    assert broker._strong.calls == 2


def test_runtime_owner_trust_never_covers_critical_or_fresh_strong():
    state = {"w": _windows()}
    broker = _broker(True, state)
    broker.authorize(_prepared("wake-1"))
    broker.authorize_fresh_owner(_prepared("wake-2"))
    assert broker._strong.calls == 2
    critical = ActionAttributes(irreversible=True, destructive=True)
    broker.authorize(_prepared("wake-3", critical))
    assert broker._strong.calls == 3


# -- catalogue stale-while-revalidate ----------------------------------------------


class _Shell:
    def __init__(self, delay: float = 0.0) -> None:
        self.enumerations = 0
        self.delay = delay
        self.names = ["Notepad"]

    def __call__(self, _progid):
        shell = self

        class Item:
            def __init__(self, name):
                self.Name = name
                self.Path = f"{name}.App!App"

        class Folder:
            def Items(self):
                shell.enumerations += 1
                time.sleep(shell.delay)
                items = [Item(name) for name in shell.names]
                return types.SimpleNamespace(Count=len(items), Item=items.__getitem__)

        return types.SimpleNamespace(NameSpace=lambda _path: Folder())


def _catalog(shell, now):
    from jarvis.hands.app_catalog import WindowsAppsFolderCatalog

    return WindowsAppsFolderCatalog(dispatch=shell, clock=lambda: now[0])


def test_expired_catalogue_serves_names_and_refreshes_in_background():
    shell, now = _Shell(), [0.0]
    catalog = _catalog(shell, now)
    catalog.entries()
    assert shell.enumerations == 1
    now[0] = 120.0  # past the 60 s fresh window, inside the stale window
    shell.names = ["Notepad", "Paint"]
    started = time.perf_counter()
    names = [app.display_name for app in catalog.entries()]
    assert (time.perf_counter() - started) < 0.05
    assert names == ["Notepad"]  # served immediately
    names = []
    for _ in range(200):
        names = [app.display_name for app in catalog._cache.get(now[0], 60.0) or ()]
        if names:
            break
        time.sleep(0.01)
    assert names == ["Notepad", "Paint"]
    assert shell.enumerations == 2  # exactly one background refresh


def test_very_old_catalogue_refreshes_synchronously():
    shell, now = _Shell(), [0.0]
    catalog = _catalog(shell, now)
    catalog.entries()
    now[0] = 10_000.0
    shell.names = ["Paint"]
    assert [app.display_name for app in catalog.entries()] == ["Paint"]


def test_concurrent_refreshes_are_coalesced():
    shell, now = _Shell(delay=0.1), [0.0]
    catalog = _catalog(shell, now)
    threads = [threading.Thread(target=catalog.refresh) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert shell.enumerations == 1
