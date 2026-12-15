"""End-to-end regression for the 15 Dec physical run (no desktop, no network).

"Open Notepad and then type Hello World." failed on Windows:
* the transcript ledger invented ``open_app "type hello world"`` (fuzzy app
  mentions of "Word" and "Hello"), so every planner ledger "contradicted" it;
* the planner typed into selector ``Document`` (the editor's control TYPE, found
  in the raw observation) -> winapp ``element_not_found``;
* five planner calls, 20 s.

These tests run the real voice orchestrator, the real app resolver, the real
structured executor and the real winapp CLI adapter (argument building, JSON
parsing, error envelope) against a fake winapp *CLI process* that follows the
documented selector rules: a selector is an element's ``selector`` (unique
AutomationId or slug) or a case-insensitive substring of Name/AutomationId.
"""

from __future__ import annotations

import json
import subprocess

import pytest
from tests.test_hands_correctness import Catalog
from tests.test_hands_orchestrator import RecordingExecutor, ScriptedPlanner

from jarvis.capabilities.discovery import CapabilityResolver
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.capabilities.windows_control import WindowsStructuredControlExecutor
from jarvis.computer.structured_windows import WinAppCliBackend
from jarvis.computer.ui_elements import extract_elements
from jarvis.hands.contracts import PlannedAction, PlannerTurn
from jarvis.voice.hands_orchestrator import VoiceHandsOrchestrator

GOAL = "Open Notepad and then type Hello World."
LEDGER = [
    {"span": "Open Notepad", "operation": "open_app", "target": "Notepad"},
    {
        "span": "type Hello World",
        "operation": "execute_windows_plan",
        "text": "Hello World",
    },
]


class FakeWinapp:
    """A winapp CLI process modelled on its documented behaviour."""

    def __init__(self) -> None:
        self.text = ""
        self.editor_slug = "doc-texteditor-4b1e"
        self.typed: list[str] = []
        self.commands: list[list[str]] = []

    def tree(self):
        return {
            "depth": 6,
            "windows": [
                {
                    "hwnd": 101,
                    "title": "Untitled - Notepad",
                    "elements": [
                        {
                            "selector": "MenuBar",
                            "automationId": "MenuBar",
                            "type": "MenuBar",
                            "name": "Menu",
                            "children": [
                                {
                                    "selector": "itm-file-1a2b",
                                    "type": "MenuItem",
                                    "name": "File",
                                },
                                {
                                    "selector": "itm-edit-3c4d",
                                    "type": "MenuItem",
                                    "name": "Edit",
                                },
                            ],
                        },
                        {
                            "selector": self.editor_slug,
                            "type": "Document",
                            "name": "Text editor",
                            "isEnabled": True,
                        },
                    ],
                }
            ],
        }

    def _elements(self):
        return extract_elements(self.tree())

    def _resolve(self, selector):
        matches = [
            e
            for e in self._elements()
            if selector == e["selector"]
            or selector == e.get("automation_id")
            or selector.casefold() in (e.get("name") or "").casefold()
            or selector.casefold() in (e.get("automation_id") or "").casefold()
        ]
        return matches[0] if len(matches) == 1 else None

    def __call__(self, argv, **_kwargs):
        args = list(argv[1:])
        self.commands.append(args)

        def ok(payload):
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")

        def error(code, selector):
            body = {
                "error": {
                    "code": code,
                    "message": f"No element found matching '{selector}'",
                    "selector": selector,
                }
            }
            return subprocess.CompletedProcess(argv, 1, json.dumps(body), "")

        verb = args[1]
        if verb == "status":
            return ok({"app": "Notepad", "hwnd": 101})
        if verb == "inspect":
            return ok(self.tree())
        if verb == "send-keys":
            text = args[2]
            if "--target" in args:
                selector = args[args.index("--target") + 1]
                if self._resolve(selector) is None:
                    return error("element_not_found", selector)
            self.text += text
            self.typed.append(text)
            return ok({"sent": True})
        if verb == "get-value":
            selector = args[2]
            if self._resolve(selector) is None:
                return error("element_not_found", selector)
            return ok({"value": self.text})
        raise AssertionError(f"unexpected winapp call {args}")


@pytest.fixture
def winapp(monkeypatch):
    import jarvis.computer.structured_windows as structured

    monkeypatch.setattr(structured.platform, "system", lambda: "Windows")
    return FakeWinapp()


def structured_executor(winapp):
    return WindowsStructuredControlExecutor(
        backend_factory=lambda: WinAppCliBackend(
            executable="winapp.exe", runner=winapp
        ),
        execution_enabled=True,
    )


def runtime(winapp):
    from tests.test_hands_orchestrator import PassAuthority

    opener = RecordingExecutor(("open_app",))
    ui = WindowsStructuredControlExecutor(
        backend_factory=lambda: WinAppCliBackend(
            executable="winapp.exe", runner=winapp
        ),
        execution_enabled=True,
    )
    return CapabilityRuntime(
        executors=(opener, ui),
        resolver=CapabilityResolver((), builtins=(opener.descriptor, ui.descriptor)),
        authority=PassAuthority(),
    ), opener


def orchestrator(winapp, planner):
    rt, opener = runtime(winapp)
    # The production-like catalogue: fuzzy grounding matches "world" -> Word.
    return VoiceHandsOrchestrator(
        rt, planner, app_catalog=Catalog("Notepad", "Word", "Hello", "Calculator")
    ), opener


def editor_selector(observations):
    """What a planner does with the evidence: pick the document element."""

    for item in reversed(observations):
        for element in item.get("ui_elements") or ():
            if element.get("type") == "Document":
                return element["selector"]
    return "Document"  # the 15 Dec mistake: the control TYPE


class EvidencePlanner(ScriptedPlanner):
    """Turn 1: open + ledger. Later turns: type into whatever the evidence shows."""

    def __init__(self):
        super().__init__(("app_lifecycle", "app_ui"), [])
        self.plan_calls = 0

    async def next_action(
        self, *, goal, recent_user_turns, candidate_operations, observations
    ):
        self.plan_calls += 1
        self.observation_history.append(observations)
        if self.plan_calls == 1:
            return PlannerTurn(
                action=PlannedAction("open_app", {"app": "Notepad"}, "Open Notepad"),
                requirements=tuple(LEDGER),
            )
        selector = editor_selector(observations)
        return PlannerTurn(
            action=PlannedAction(
                "execute_windows_plan",
                {
                    "app": "Notepad",
                    "plan": [
                        {
                            "action": "send_text",
                            "selector": selector,
                            "text": "Hello World",
                        },
                        {
                            "action": "verify_value",
                            "selector": selector,
                            "expected": "Hello World",
                        },
                    ],
                },
                "type Hello World",
            )
        )


def rejections(planner):
    return [
        item
        for batch in planner.observation_history
        for item in batch
        if item.get("operation") == "requirement_check"
    ]


@pytest.mark.asyncio
async def test_physical_command_completes_with_two_planner_turns(winapp):
    planner = EvidencePlanner()
    hands, _ = orchestrator(winapp, planner)
    result = await hands.execute_goal(session_id="s", goal=GOAL)
    assert result["ok"] is True
    assert result["completion_mode"] == "deterministic_verified_terminal"
    assert rejections(planner) == []  # the ledger is accepted first time
    assert planner.plan_calls == 2  # was 5 on 15 Dec
    assert winapp.typed == ["Hello World"]  # exactly once, exact literal
    verbs = [c[1] for c in winapp.commands if c[1] != "status"]
    assert verbs == ["inspect", "send-keys", "get-value"]
    # The executable selector came from the observation, not the control type.
    sent = next(c for c in winapp.commands if c[1] == "send-keys")
    assert sent[sent.index("--target") + 1] == winapp.editor_slug


@pytest.mark.asyncio
async def test_a_control_type_is_never_accepted_as_a_selector(winapp):
    class TypeGuessingPlanner(EvidencePlanner):
        async def next_action(self, **kwargs):
            if self.plan_calls == 1:
                self.plan_calls += 1
                self.observation_history.append(kwargs["observations"])
                return PlannerTurn(
                    action=PlannedAction(
                        "execute_windows_plan",
                        {
                            "app": "Notepad",
                            "plan": [
                                {
                                    "action": "send_text",
                                    "selector": "Document",
                                    "text": "Hello World",
                                }
                            ],
                        },
                        "type Hello World",
                    )
                )
            return await super().next_action(**kwargs)

    planner = TypeGuessingPlanner()
    hands, _ = orchestrator(winapp, planner)
    result = await hands.execute_goal(session_id="s", goal=GOAL)
    # "Document" was refused BEFORE execution (it is only a type in the
    # evidence); nothing failed on the desktop and the text was typed once.
    assert not any(c[1] == "send-keys" and "Document" in c for c in winapp.commands)
    assert winapp.typed == ["Hello World"]
    assert result["ok"] is True


class RebuildingWinapp(FakeWinapp):
    """The app rebuilds its tree after the first observation: the slug the
    planner saw is stale by the time it types (documented: slugs may go stale)."""

    def __init__(self) -> None:
        super().__init__()
        self.inspections = 0

    def __call__(self, argv, **kwargs):
        args = list(argv[1:])
        if args[1] == "inspect":
            self.inspections += 1
        if args[1] == "send-keys" and self.inspections == 1:
            self.editor_slug = "doc-texteditor-9f0c"
        return super().__call__(argv, **kwargs)


@pytest.mark.asyncio
async def test_stale_selector_recovers_once_when_nothing_changed(monkeypatch):
    import jarvis.computer.structured_windows as structured

    monkeypatch.setattr(structured.platform, "system", lambda: "Windows")
    winapp = RebuildingWinapp()
    planner = EvidencePlanner()
    hands, _ = orchestrator(winapp, planner)
    result = await hands.execute_goal(session_id="s", goal=GOAL)
    assert result["ok"] is True
    assert winapp.typed == ["Hello World"]  # the failed attempt typed nothing
    assert winapp.inspections == 2  # proactive + one recovery observation
    assert planner.plan_calls == 3  # one bounded recovery turn
    sent = [c for c in winapp.commands if c[1] == "send-keys"]
    assert [c[c.index("--target") + 1] for c in sent] == [
        "doc-texteditor-4b1e",  # stale: element_not_found, nothing typed
        "doc-texteditor-9f0c",
    ]


@pytest.mark.asyncio
async def test_an_uncertain_effect_is_never_retried(winapp):
    class TwoStepPlanner(EvidencePlanner):
        async def next_action(self, **kwargs):
            if self.plan_calls == 1:
                self.plan_calls += 1
                self.observation_history.append(kwargs["observations"])
                selector = editor_selector(kwargs["observations"])
                return PlannerTurn(
                    action=PlannedAction(
                        "execute_windows_plan",
                        {
                            "app": "Notepad",
                            "plan": [
                                {
                                    "action": "send_text",
                                    "selector": selector,
                                    "text": "Hello World",
                                },
                                # A selector the user named, but the app lacks.
                                {
                                    "action": "verify_value",
                                    "selector": "Hello",
                                    "expected": "Hello World",
                                },
                            ],
                        },
                        "type Hello World",
                    )
                )
            return await super().next_action(**kwargs)

    planner = TwoStepPlanner()
    hands, _ = orchestrator(winapp, planner)
    result = await hands.execute_goal(session_id="s", goal=GOAL)
    # Text was already typed when the later step failed: effect "unknown", so
    # no recovery and no replay of the typing.
    assert result["ok"] is False and result["status"] == "failed"
    assert winapp.typed == ["Hello World"]
    assert planner.plan_calls == 2


# ------------------------------------------------------ executor-level contract


def test_executor_reports_winapp_error_code_and_no_effect(winapp):
    from jarvis.capabilities.models import CapabilityRequest

    ui = structured_executor(winapp)
    request = CapabilityRequest(
        session_id="s",
        capability_key=ui.descriptor.key,
        operation="execute_windows_plan",
        parameters={
            "app": "Notepad",
            "task": GOAL,
            "allow_existing_app": True,
            "plan": [
                {"action": "send_text", "selector": "Document", "text": "Hello World"}
            ],
        },
    )
    result = ui.execute(ui.prepare(request))
    assert not result.ok
    assert result.data["failed_step"] == {
        "index": 1,
        "action": "send_text",
        "error_code": "element_not_found",
    }
    assert result.data["effect"] == "none"
    assert winapp.typed == []


def test_observation_keeps_selectors_even_for_a_large_tree(winapp):
    from jarvis.capabilities.models import CapabilityRequest

    big = winapp.tree()
    big["windows"][0]["elements"] = [
        {
            "selector": f"btn-x{i}-{i:04x}",
            "type": "Button",
            "name": "x" * 60,
            "isOffscreen": True,
        }
        for i in range(400)
    ] + big["windows"][0]["elements"]
    winapp.tree = lambda: big
    ui = structured_executor(winapp)
    request = CapabilityRequest(
        session_id="s",
        capability_key=ui.descriptor.key,
        operation="execute_windows_plan",
        parameters={
            "app": "Notepad",
            "task": GOAL,
            "allow_existing_app": True,
            "plan": [{"action": "inspect"}],
        },
    )
    result = ui.execute(ui.prepare(request))
    record = result.data["steps"][0]
    selectors = [e["selector"] for e in record["elements"]]
    # ~45 KB of offscreen buttons: the old raw-preview path truncated this; the
    # visible editor now survives the element bound.
    assert len(json.dumps(big)) > 40_000
    assert winapp.editor_slug in selectors
    assert (
        "tree" not in json.dumps(record["payload"])
        and "elements" not in record["payload"]
    )
    assert record["payload"]["windows"] == ["Untitled - Notepad"]


def test_elements_come_only_from_executable_selector_fields():
    search = {
        "matchCount": 2,
        "matches": [
            {"selector": "btn-save-c3d4", "type": "Button", "name": "Save"},
            {
                "selector": "lbl-savechanges-a1b2",
                "type": "Text",
                "name": "Save changes",
            },
        ],
    }
    assert [e["selector"] for e in extract_elements(search)] == [
        "btn-save-c3d4",
        "lbl-savechanges-a1b2",
    ]
    # No selector field anywhere: only a UNIQUE AutomationId is executable; a
    # type or name never is.
    legacy = {
        "elements": [
            {"automationId": "SubmitButton", "type": "Button", "name": "Submit"},
            {"automationId": "Row", "type": "ListItem", "name": "a"},
            {"automationId": "Row", "type": "ListItem", "name": "b"},
            {"type": "Document", "name": "Text editor"},
        ]
    }
    assert [e["selector"] for e in extract_elements(legacy)] == ["SubmitButton"]


def test_winapp_error_envelope_code_is_kept(winapp):
    from jarvis.computer.structured_windows import StructuredWindowsError

    backend = WinAppCliBackend(executable="winapp.exe", runner=winapp)
    with pytest.raises(StructuredWindowsError) as caught:
        backend.send_text("Notepad", "Hello World", target_selector="Document")
    assert caught.value.code == "element_not_found"
    assert winapp.typed == []
