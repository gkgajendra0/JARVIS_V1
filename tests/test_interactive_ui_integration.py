"""Interactive UI lane through the real production path (no fabricated results).

USER transcript -> HandsGoalAgentTools.execute_goal (canonical claim, direct
proposal, app grounding) -> LeaseAwareCapabilityRuntime -> real CapabilityRuntime
(Authority, permit) -> real WindowsStructuredControlExecutor -> real
WinAppCliBackend -> a fake winapp PROCESS that answers argv exactly as winapp
v0.7.1 does (shapes from its source: UiJsonContext CamelCase/WhenWritingNull,
UiListWindowsCommand, SearchAsync, UiGetValueResult, UiFocusResult). The
element tree is based on the real Notepad output captured on the owner's machine
(Stage B, 15 Dec). The cloud planner is forbidden: every call fails the test.
"""

from __future__ import annotations

import json
import os
import subprocess
import types
from pathlib import Path

import pytest
from tests.test_windows_practical_commands import (
    FakeCatalog,
    FakeLifecycle,
    ForbiddenPlanner,
    RecordingAuthority,
)

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice.interactive_ui import INTERACTIVE_UI_ENV

HWND, PID = 1116574, 4242


def element(selector, type_, name, *, enabled=True, offscreen=False, **extra):
    node = {
        "type": type_,
        "className": "X",
        "isEnabled": enabled,
        "isOffscreen": offscreen,
        "x": 0,
        "y": 0,
        "width": 10,
        "height": 10,
        "selector": selector,
        "isInvokable": False,
        **extra,
    }
    if name is not None:
        node["name"] = name
    return node


class Winapp:
    """argv-level winapp v0.7.1 stand-in for one Notepad window."""

    def __init__(self, extra_controls=0) -> None:
        self.commands: list[list[str]] = []
        self.focused: str | None = None
        self.foreground = True
        self.second_window = False
        self.value = "Fictional draft"
        self.editor = element("doc-texteditor-4555", "Document", "Text editor")
        self.search_box = element("edt-search-77aa", "Edit", "Search")
        self.search_button = element("btn-search-12cd", "Button", "Search")
        self.tools = [
            element(f"btn-tool{i}-{i:04x}", "Button", f"Tool {i}")
            for i in range(extra_controls)
        ]

    def tree(self):
        return [
            element(
                "win-untitlednotepad-1a2b",
                "Window",
                "Untitled - Notepad",
                children=[
                    element(
                        "pn-4ea9",
                        "Pane",
                        None,
                        children=[self.editor, *self.tools, self.search_box],
                    ),
                    element(
                        "bar-menu-0c1d",
                        "MenuBar",
                        "Menu",
                        children=[self.search_button],
                    ),
                    element("btn-hidden-9e9e", "Button", "Hidden", offscreen=True),
                ],
            )
        ]

    def flat(self):
        out, pending = [], self.tree()
        while pending:
            node = pending.pop(0)
            out.append(node)
            pending.extend(node.get("children") or [])
        return out

    @staticmethod
    def _ok(argv, payload, code=0):
        return subprocess.CompletedProcess(
            argv, code, json.dumps(payload, indent=2), ""
        )

    def _error(self, argv, code, selector):
        body = {"error": {"code": code, "message": code, "selector": selector}}
        return subprocess.CompletedProcess(argv, 1, json.dumps(body), "")

    def __call__(self, argv, **_kwargs):
        args = list(argv[1:])
        self.commands.append(args)
        verb = args[1]
        if verb == "list-windows":
            windows = [
                {
                    "hwnd": HWND,
                    "processId": PID,
                    "processName": "Notepad",
                    "title": "Untitled - Notepad",
                    "label": "Untitled - Notepad",
                    "width": 1432,
                    "height": 1023,
                    "ownerHwnd": 0,
                    "className": "Notepad",
                    "isForeground": self.foreground,
                }
            ]
            if self.second_window:
                windows.append({**windows[0], "hwnd": HWND + 2, "isForeground": False})
            return self._ok(argv, windows)
        assert args[args.index("-w") + 1] == str(HWND), "every action is window-scoped"
        if verb == "inspect":
            elements = self.tree()
            return self._ok(
                argv,
                {
                    "depth": int(args[args.index("--depth") + 1]),
                    "interactive": False,
                    "hideDisabled": False,
                    "hideOffscreen": False,
                    "windows": [
                        {
                            "hwnd": HWND,
                            "title": "Untitled - Notepad",
                            "elementCount": len(self.flat()),
                            "elements": elements,
                        }
                    ],
                },
            )
        if verb == "search":
            query, limit = args[2], int(args[args.index("--max") + 1])
            flat = self.flat()
            found = [n for n in flat if n.get("selector") == query] or [
                n for n in flat if query.casefold() in (n.get("name") or "").casefold()
            ]
            found = [{k: v for k, v in n.items() if k != "children"} for n in found]
            payload = {
                "matchCount": len(found[:limit]),
                "hasMore": len(found) > limit,
                "matches": found[:limit],
            }
            return self._ok(argv, payload, 0 if found else 1)
        selector = args[2] if verb != "get-focused" else None
        by_selector = {n.get("selector"): n for n in self.flat()}
        if verb == "get-value":
            if selector not in by_selector:
                return self._error(argv, "element_not_found", selector)
            return self._ok(argv, {"elementId": selector, "text": self.value})
        if verb == "focus":
            if selector not in by_selector:
                return self._error(argv, "element_not_found", selector)
            self.focused = selector
            return self._ok(argv, {"elementId": selector, "hwnd": HWND})
        if verb == "get-focused":
            node = by_selector.get(self.focused)
            if node is None:
                return self._ok(argv, {"hasFocus": False})
            plain = {k: v for k, v in node.items() if k != "children"}
            return self._ok(argv, {"hasFocus": True, "element": plain})
        raise AssertionError(f"unexpected winapp call {args}")

    def verbs(self):
        return [command[1] for command in self.commands]


def _world(monkeypatch, winapp, authority):
    import jarvis.computer.structured_windows as structured
    from jarvis.capabilities.discovery import CapabilityResolver
    from jarvis.capabilities.runtime import CapabilityRuntime
    from jarvis.capabilities.windows_control import WindowsStructuredControlExecutor
    from jarvis.capabilities.windows_native import AppLifecycleExecutor
    from jarvis.computer.structured_windows import WinAppCliBackend
    from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

    monkeypatch.setenv(INTERACTIVE_UI_ENV, "1")
    monkeypatch.setattr(structured.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        "jarvis.hands.orchestrator.WindowsAppsFolderCatalog", FakeCatalog
    )
    lifecycle = FakeLifecycle()
    executors = (
        AppLifecycleExecutor(lifecycle, catalog=FakeCatalog()),
        WindowsStructuredControlExecutor(
            backend_factory=lambda: WinAppCliBackend(
                executable="winapp.exe", runner=winapp
            ),
            execution_enabled=True,
        ),
    )
    planner = ForbiddenPlanner()
    runtime = CapabilityRuntime(
        executors=executors,
        resolver=CapabilityResolver(
            (), builtins=tuple(executor.descriptor for executor in executors)
        ),
        authority=authority,
        hands_planner=planner,
    )
    conversation = ConversationSession(session_id="interactive")
    conversation.start()
    tools = LatencyOptimizedHandsGoalAgentTools(runtime, conversation)

    async def say(text, *, hint="", actions="", reference="none", activity=True):
        if activity:
            conversation.begin_user_activity()
            conversation.end_user_activity()
        conversation.accept_turn(ConversationRole.USER, text)
        return await tools.execute_goal(
            operation_hint=hint,
            parameters_json="{}",
            evidence="",
            reference=reference,
            actions_json=actions if isinstance(actions, str) else json.dumps(actions),
        )

    return types.SimpleNamespace(
        say=say,
        winapp=winapp,
        planner=planner,
        authority=authority,
        lifecycle=lifecycle,
        conversation=conversation,
        tools=tools,
    )


def ui(action, reference="previous_target", **params):
    return [
        {
            "operation": "interactive_ui",
            "parameters": {"action": action, **params},
            "reference": reference,
        }
    ]


@pytest.fixture
def world(monkeypatch):
    return _world(monkeypatch, Winapp(), RecordingAuthority())


async def _open_notepad(world):
    opened = await world.say("Open Notepad.", hint="open_app")
    assert opened["ok"] is True, opened
    world.winapp.commands.clear()
    return opened


@pytest.mark.asyncio
async def test_consecutive_instructions_reuse_verified_context_without_planner(world):
    await _open_notepad(world)

    found = await world.say("Find Search.", actions=ui("search", query="Search"))
    assert found["ok"] is True, found
    selectors = [c["selector"] for c in found["interactive_ui"]["controls"]]
    assert selectors == ["edt-search-77aa", "btn-search-12cd"]

    focused = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert focused["ok"] is True, focused
    assert world.winapp.focused == "edt-search-77aa"

    read = await world.say(
        "Read the Text editor.", actions=ui("inspect")
    )  # refresh evidence, then read a control named in the instruction
    assert read["ok"] is True, read
    value = await world.say(
        "What does the Text editor say?",
        actions=ui("get_value", selector="doc-texteditor-4555"),
    )
    assert value["ok"] is True, value
    assert value["interactive_ui"]["value"] == "Fictional draft"
    assert world.planner.calls == 0  # no secondary planner call anywhere
    # Fresh, window-scoped revalidation before each control action; no full-tree
    # inspect except the explicit "inspect" instruction.
    assert world.winapp.verbs().count("inspect") == 1


@pytest.mark.asyncio
async def test_focus_is_silent_and_a_read_still_requires_a_reply(world, monkeypatch):
    from livekit.agents.llm import ToolResult
    from livekit.plugins import google

    from jarvis.config import DEFAULT_GEMINI_REALTIME_MODEL
    from jarvis.voice.hands_goal_tools import _compact_voice_result
    from jarvis.voice.silent_hands import (
        SILENT_INTERACTIVE_ENV,
        interactive_tool_result,
    )

    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    context = types.SimpleNamespace(
        session=types.SimpleNamespace(
            llm=google.realtime.RealtimeModel(
                api_key="offline", model=DEFAULT_GEMINI_REALTIME_MODEL
            )
        )
    )
    await _open_notepad(world)
    await world.say("Find Search.", actions=ui("search", query="Search"))
    focused = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    silent = interactive_tool_result(context, focused, _compact_voice_result(focused))
    assert isinstance(silent, ToolResult) and silent.reply_required is False

    await world.say("Inspect it.", actions=ui("inspect"))
    read = await world.say(
        "What does the Text editor say?",
        actions=ui("get_value", selector="doc-texteditor-4555"),
    )
    spoken = interactive_tool_result(context, read, _compact_voice_result(read))
    assert not isinstance(spoken, ToolResult)  # requested information is spoken


@pytest.mark.asyncio
async def test_search_is_complete_beyond_the_reported_control_limit(monkeypatch):
    world = _world(monkeypatch, Winapp(extra_controls=90), RecordingAuthority())
    await _open_notepad(world)
    found = await world.say("Find Search.", actions=ui("search", query="Search"))
    assert found["ok"] is True, found
    assert {c["selector"] for c in found["interactive_ui"]["controls"]} == {
        "edt-search-77aa",
        "btn-search-12cd",
    }
    focused = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert focused["ok"] is True, focused


@pytest.mark.asyncio
async def test_same_named_controls_need_the_owner_to_say_which(world):
    await _open_notepad(world)
    await world.say("Find Search.", actions=ui("search", query="Search"))
    ambiguous = await world.say(
        "Focus Search.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert ambiguous["status"] == "clarification_required", ambiguous
    assert world.winapp.focused is None
    # The refusal ran nothing, so the verified context survives for the answer.
    chosen = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert chosen["ok"] is True, chosen


@pytest.mark.asyncio
async def test_changed_window_or_selector_never_acts(world):
    await _open_notepad(world)
    await world.say("Find Search.", actions=ui("search", query="Search"))
    world.winapp.search_box = element("edt-search-ffff", "Edit", "Search")  # rebuilt
    stale = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert stale["ok"] is False and world.winapp.focused is None
    assert stale["execution_outcome"] == "no_effect", stale
    assert "focus" not in world.winapp.verbs()

    await world.say(
        "Find Search.",
        actions=ui("search", query="Search", app="Notepad"),
        reference="none",
    )
    world.winapp.foreground = False  # the owner switched to another app
    moved = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-ffff")
    )
    assert moved["ok"] is False and world.winapp.focused is None


@pytest.mark.asyncio
async def test_a_second_background_window_does_not_block_the_foreground_one(world):
    world.winapp.second_window = True
    await _open_notepad(world)
    found = await world.say("Find Search.", actions=ui("search", query="Search"))
    assert found["ok"] is True, found


@pytest.mark.asyncio
async def test_a_newer_utterance_during_grounding_supersedes_before_any_action(
    world, monkeypatch
):
    from jarvis.hands.entities import AppEntityResolver

    await _open_notepad(world)
    await world.say("Find Search.", actions=ui("search", query="Search"))
    original = AppEntityResolver.resolve_verified_context

    def owner_speaks_again(self, *args, **kwargs):
        resolved = original(self, *args, **kwargs)
        world.conversation.begin_user_activity()
        world.conversation.accept_turn(ConversationRole.USER, "Open Calculator.")
        return resolved

    monkeypatch.setattr(
        AppEntityResolver, "resolve_verified_context", owner_speaks_again
    )
    world.winapp.commands.clear()
    result = await world.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert result["ok"] is False
    assert result["status"] == "superseded" or result.get(
        "superseded_by_newer_request"
    ), result
    assert world.winapp.focused is None
    assert world.winapp.commands == []  # nothing reached winapp


@pytest.mark.asyncio
async def test_a_spoken_stop_runs_nothing(world):
    await _open_notepad(world)
    await world.say("Find Search.", actions=ui("search", query="Search"))
    world.winapp.commands.clear()
    stop = await world.say(
        "Actually, never mind.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert stop["status"] == "conversational_stop", stop
    assert stop["execution_outcome"] == "not_started"
    assert world.winapp.commands == [] and world.winapp.focused is None


@pytest.mark.asyncio
async def test_disabled_by_default_the_marker_is_not_a_direct_lane(world, monkeypatch):
    monkeypatch.delenv(INTERACTIVE_UI_ENV)
    await _open_notepad(world)
    result = await world.say("Find Search.", actions=ui("search", query="Search"))
    assert result.get("completion_mode") != "interactive_ui"
    assert "search" not in world.winapp.verbs()


@pytest.fixture
def governed(monkeypatch, tmp_path):
    opa = os.environ.get("JARVIS_TEST_OPA_BINARY") or "/home/claude/opa"
    if not Path(opa).is_file():
        pytest.skip("real OPA binary not available")
    from tests.test_multistep_execution import _TestHello

    from jarvis.authority.session import AuthoritySession
    from jarvis.capabilities import authority_bridge

    monkeypatch.setenv("JARVIS_OPA_PATH", opa)
    monkeypatch.setenv("JARVIS_AUTHORITY_AUDIT_DB", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setattr(authority_bridge, "WindowsHelloVerifier", _TestHello)
    session = AuthoritySession(
        session_id="wts:1",
        windows_session_id=1,
        windows_user_sid_hash="owner",
        active_unlocked=True,
        generation=0,
        created_at_monotonic=1.0,
    )
    broker = authority_bridge.CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(
            current_session=lambda: session, close=lambda: None
        )
    )
    yield _world(monkeypatch, Winapp(), broker)
    broker.close()


@pytest.mark.asyncio
async def test_real_authority_and_opa_admit_direct_focus_and_read(governed):
    await _open_notepad(governed)
    found = await governed.say("Find Search.", actions=ui("search", query="Search"))
    assert found["ok"] is True, found
    focused = await governed.say(
        "Focus the Search edit.", actions=ui("focus", selector="edt-search-77aa")
    )
    assert focused["ok"] is True, focused
    assert governed.planner.calls == 0
