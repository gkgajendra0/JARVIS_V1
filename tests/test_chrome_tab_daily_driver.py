from dataclasses import replace

import pytest

from jarvis.authority.types import ActionOrigin
from jarvis.capabilities.browser_chrome_tab import (
    ChromeTabExecutor,
    ChromeWindow,
    is_chrome_tab_goal,
)
from jarvis.capabilities.models import CapabilityRequest


@pytest.mark.parametrize(
    "text",
    ["Add a new tab", "Open a new tab in Chrome", "Please create one new tab"],
)
def test_exact_blank_tab_goal(text):
    assert is_chrome_tab_goal(text)


@pytest.mark.parametrize(
    "text",
    [
        "Do not open a new tab",
        "Open a new tab in Firefox",
        "Open a new tab and go to Gmail",
        "How do I open a new tab?",
        "Open two new tabs",
    ],
)
def test_tab_goal_does_not_accept_other_intent(text):
    assert not is_chrome_tab_goal(text)


class Backend:
    def __init__(self):
        self.window = ChromeWindow(1, 2, 3.0)
        self.calls = []
        self.after = 2

    def foreground(self):
        return self.window

    def open_tab(self, target):
        self.calls.append(target)
        return {"tab_count_before": 1, "tab_count_after": self.after}


def request(parameters=None):
    return CapabilityRequest(
        session_id="daily-driver",
        capability_key="browser:chrome_tab",
        operation="open_chrome_tab",
        parameters=parameters or {},
        origin=ActionOrigin.DIRECT_USER,
    )


def test_tab_executor_requires_same_authorized_window_and_verified_count():
    backend = Backend()
    executor = ChromeTabExecutor(backend)
    prepared = executor.prepare(request())
    backend.window = replace(backend.window, pid=4)
    assert not executor.execute(prepared).ok
    assert backend.calls == []
    prepared = executor.prepare(request())
    backend.after = 1
    assert not executor.execute(prepared).ok
    backend.after = 2
    assert executor.execute(executor.prepare(request())).ok


def test_no_model_supplied_target():
    with pytest.raises(ValueError):
        ChromeTabExecutor(Backend()).prepare(request({"hwnd": 123}))


def test_native_executor_is_disabled_until_qualified():
    executor = ChromeTabExecutor()
    assert not executor.descriptor.execution_enabled
    with pytest.raises(ValueError, match="not qualified"):
        executor.prepare(request())
    prepared = ChromeTabExecutor(Backend()).prepare(request())
    assert not executor.execute(prepared).ok


class _NoAuthority:
    def authorize(self, prepared):
        raise AssertionError("a disabled capability must not reach Authority")

    def consume(self, authorized):
        raise AssertionError("a disabled capability must not consume a permit")

    def audit_result(self, **kwargs):
        raise AssertionError("nothing executed")

    def close(self):
        pass


def _default_chrome_runtime():
    from jarvis.capabilities.discovery import CapabilityResolver
    from jarvis.capabilities.runtime import CapabilityRuntime

    executor = ChromeTabExecutor()
    return CapabilityRuntime(
        executors=(executor,),
        resolver=CapabilityResolver((), builtins=(executor.descriptor,)),
        authority=_NoAuthority(),
    )


def test_default_registration_rejects_execution_before_authority():
    runtime = _default_chrome_runtime()
    descriptor = runtime.catalog.by_key("browser:chrome_tab")
    assert descriptor is not None and not descriptor.execution_enabled
    result = runtime.execute(request())
    assert not result.ok
    assert result.reason == "capability executor is unavailable on this machine"


@pytest.mark.asyncio
async def test_voice_chrome_goal_reports_unavailable_without_any_other_route():
    from jarvis.conversation import ConversationRole, ConversationSession
    from jarvis.voice.hands_goal_tools import HandsGoalAgentTools

    class Orchestrator:
        def __init__(self):
            self.calls = []

        async def execute_goal(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True}

    conversation = ConversationSession()
    conversation.start()
    conversation.accept_turn(ConversationRole.USER, "Open a new tab in Chrome")
    orchestrator = Orchestrator()
    tools = HandsGoalAgentTools(
        _default_chrome_runtime(), conversation, orchestrator=orchestrator
    )
    result = await tools.execute_goal(operation_hint="open_chrome_tab")
    assert result["status"] == "unavailable"
    assert orchestrator.calls == []  # no planner, Playwright or shortcut fallback
