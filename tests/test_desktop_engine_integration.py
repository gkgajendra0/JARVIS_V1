"""Typed desktop steps through the real JARVIS stack to the real HCU SDK.

Path under test (nothing between is mocked):
Live ``operate_app`` tool (LatencyOptimizedHandsGoalAgentTools) -> DesktopSession
(USER binding, step ledger, verified context) -> LeaseAwareCapabilityRuntime ->
CapabilityRuntime (Authority, permit, audit; real OPA in the governed fixture)
-> DesktopInteractExecutor -> HcuDesktopEngine -> vendored upstream HCU SDK
(``Desktop.call`` with records) -> a fake daemon transport speaking the v1
records contract (tests/hcu_fake_daemon.py).

What this does NOT prove: real UI Automation behaviour on Windows. That is
the owner-machine acceptance package (tools/windows/hcu_hands_acceptance.py).
"""

from __future__ import annotations

import os
import types
from pathlib import Path

import pytest
from tests.hcu_fake_daemon import (
    FakeHcuDaemon,
    calculator,
    chat,
    lookalike,
    notepad,
)
from tests.test_windows_practical_commands import (
    FakeCatalog,
    FakeLifecycle,
    ForbiddenPlanner,
    RecordingAuthority,
)

from jarvis.capabilities.desktop_interact import DesktopInteractExecutor
from jarvis.capabilities.discovery import CapabilityResolver
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.capabilities.windows_native import AppLifecycleExecutor
from jarvis.computer.hcu_engine import HcuDesktopEngine
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.hands.app_catalog import InstalledApp
from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

APPS = (
    InstalledApp(
        display_name="Calculator",
        app_id="Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
    ),
    InstalledApp(
        display_name="Notepad", app_id="Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    ),
    InstalledApp(
        display_name="Fictional Chat", app_id=r"C:\Apps\FictionalChat\chat.exe"
    ),
    InstalledApp(display_name="Fictional Tool", app_id="Vendor.FictionalTool"),
)


class Catalog(FakeCatalog):
    def entries(self):
        return APPS

    def resolve(self, query):
        for app in APPS:
            if app.display_name.casefold() == str(query).casefold().strip():
                return app
        return super().resolve(query)


class FakeGeometry:
    """The bound window sits at frame pixels (100, 50)-(700, 450)."""

    def __init__(self):
        from jarvis.computer.window_geometry import Rect

        self.value = Rect(100, 50, 700, 450)
        self.calls = []

    def rect(self, pid, title, width, height):
        self.calls.append((pid, title, width, height))
        return self.value


class FakeOcr:
    """Text read from every picture: ``lines`` (None = OCR unavailable)."""

    def __init__(self):
        self.lines = None
        self.reads = []

    def read(self, path):
        self.reads.append(path)
        return self.lines


def _world(monkeypatch, daemon, authority):
    geometry = FakeGeometry()
    ocr = FakeOcr()
    monkeypatch.setattr("jarvis.hands.app_catalog.WindowsAppsFolderCatalog", Catalog)
    monkeypatch.setattr("jarvis.hands.orchestrator.WindowsAppsFolderCatalog", Catalog)
    engines: list[HcuDesktopEngine] = []

    def engine_factory():
        engine = HcuDesktopEngine(transport_factory=lambda: daemon)
        engines.append(engine)
        return engine

    executors = (
        AppLifecycleExecutor(FakeLifecycle(), catalog=Catalog()),
        DesktopInteractExecutor(
            engine_factory,
            identity_lookup=daemon.identity,
            geometry=geometry,
            ocr=ocr,
            settle_seconds=0.0,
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
    conversation = ConversationSession(session_id="desktop")
    conversation.start()
    tools = LatencyOptimizedHandsGoalAgentTools(runtime, conversation)
    handles = iter(range(1, 10_000))

    def utter(text):
        conversation.begin_user_activity()
        conversation.end_user_activity()
        conversation.accept_turn(ConversationRole.USER, text)
        handle = types.SimpleNamespace(id=f"speech-{next(handles)}", interrupted=False)
        conversation.bind_response_request(handle.id)
        return types.SimpleNamespace(speech_handle=handle)

    async def step(context, action, n, **kwargs):
        result = await tools.operate_app(
            context, action=action, step_number=n, **kwargs
        )
        return getattr(result, "output", result)

    async def say(text, *, hint=""):
        utter(text)
        return await tools.execute_goal(
            operation_hint=hint,
            parameters_json="{}",
            evidence="",
            reference="none",
            actions_json="",
        )

    return types.SimpleNamespace(
        daemon=daemon,
        tools=tools,
        utter=utter,
        step=step,
        say=say,
        planner=planner,
        authority=authority,
        conversation=conversation,
        engines=engines,
        geometry=geometry,
        ocr=ocr,
    )


@pytest.fixture
def world(monkeypatch):
    daemon = FakeHcuDaemon(notepad(), calculator(), chat(), lookalike(), active="w1")
    return _world(monkeypatch, daemon, RecordingAuthority())


def test_operate_app_is_exposed_only_with_a_desktop_engine(world, monkeypatch):
    names = [tool.__name__ for tool in world.tools.tools]
    assert names == ["use_computer", "operate_app"]


@pytest.mark.asyncio
async def test_observe_then_type_dictated_text_into_foreground_without_planner(world):
    ctx = world.utter("Type hello world in this.")
    observed = await world.step(ctx, "observe", 1, last_step=False)
    assert observed["ok"] is True, observed
    assert {"ref": "r2", "role": "textbox", "name": "Text editor"} in observed[
        "controls"
    ]
    typed = await world.step(ctx, "type", 2, element="r2", text="hello world")
    assert typed["status"] == "succeeded", typed
    assert typed["verification"] == "state"
    assert typed["execution_outcome"] == "applied"
    assert world.daemon.windows["w1"].elements[0]["value"] == "hello world"
    assert world.planner.calls == 0
    # one governed step per call: Authority saw every step
    assert world.authority.events.count("authorize:desktop_interact") >= 3


@pytest.mark.asyncio
async def test_verified_final_step_is_silent_and_reads_are_answered(world, monkeypatch):
    from livekit.agents.llm import ToolResult
    from livekit.plugins import google

    from jarvis.config import DEFAULT_GEMINI_REALTIME_MODEL
    from jarvis.voice.silent_hands import SILENT_INTERACTIVE_ENV

    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    llm = google.realtime.RealtimeModel(
        api_key="offline", model=DEFAULT_GEMINI_REALTIME_MODEL
    )
    ctx = world.utter("Write hi there.")
    ctx.session = types.SimpleNamespace(llm=llm)
    observed = await world.tools.operate_app(
        ctx, action="observe", step_number=1, last_step=False
    )
    assert not isinstance(observed, ToolResult)
    typed = await world.tools.operate_app(
        ctx, action="type", step_number=2, element="r2", text="hi there"
    )
    assert isinstance(typed, ToolResult) and typed.reply_required is False
    ctx = world.utter("What does it say?")
    ctx.session = types.SimpleNamespace(llm=llm)
    read = await world.tools.operate_app(
        ctx, action="read", step_number=1, element="r2"
    )
    assert not isinstance(read, ToolResult)
    assert read["text"] == "hi there" and read["untrusted_application_text"] is True


@pytest.mark.asyncio
async def test_open_then_unnamed_follow_up_targets_the_opened_app(world):
    world.daemon.active = "w3"  # the owner is looking at another window
    opened = await world.say("Open Calculator.", hint="open_app")
    assert opened["ok"] is True, opened
    world.daemon.active = "w2"
    ctx = world.utter("Now multiply 3 by 15 there.")
    observed = await world.step(ctx, "observe", 1, last_step=False)
    assert observed["app"] == "Calculator", observed
    for n, ref in enumerate(["r11", "r12", "r13", "r14", "r15", "r16"], start=2):
        result = await world.step(ctx, "click", n, element=ref, last_step=False)
        assert result["status"] == "succeeded", result
        assert result["verification"] == "delivered"
    display = await world.step(ctx, "read", 8, element="r10")
    assert world.daemon.windows["w2"].elements[0]["name"] == "Display is 45"
    assert display["ok"] is True
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_named_app_binds_by_process_identity_not_title(world):
    # The lookalike browser window is ACTIVE and its title says "Notepad".
    world.daemon.active = "w4"
    ctx = world.utter("Type hello in Notepad.")
    observed = await world.step(ctx, "observe", 1, app="Notepad", last_step=False)
    assert observed["ok"] is True, observed
    assert observed["window"] == "Untitled - Notepad"
    typed = await world.step(ctx, "type", 2, app="Notepad", element="r2", text="hello")
    assert typed["status"] == "succeeded", typed
    assert world.daemon.windows["w4"].elements[0]["value"] == ""
    assert world.daemon.windows["w1"].elements[0]["value"] == "hello"


@pytest.mark.asyncio
async def test_named_app_not_running_is_reported_not_guessed(monkeypatch):
    daemon = FakeHcuDaemon(lookalike(), active="w4")
    world = _world(monkeypatch, daemon, RecordingAuthority())
    ctx = world.utter("Type hello in Notepad.")
    result = await world.step(ctx, "observe", 1, app="Notepad")
    assert result["status"] == "app_not_running", result
    assert result["execution_outcome"] == "not_started"
    assert daemon.inputs == []


@pytest.mark.asyncio
async def test_duplicate_step_is_answered_from_the_ledger_without_new_input(world):
    ctx = world.utter("Type abc.")
    await world.step(ctx, "observe", 1, last_step=False)
    first = await world.step(ctx, "type", 2, element="r2", text="abc")
    again = await world.step(ctx, "type", 2, element="r2", text="abc")
    assert first["status"] == "succeeded"
    assert again["status"] == "already_handled"
    assert again["execution_outcome"] == "not_started"
    assert world.daemon.input_count() == 1
    assert world.daemon.windows["w1"].elements[0]["value"] == "abc"


@pytest.mark.asyncio
async def test_same_input_as_a_later_numbered_step_runs_again(world):
    ctx = world.utter("Press down twice.")
    await world.step(ctx, "observe", 1, last_step=False)
    one = await world.step(ctx, "press_keys", 2, element="r2", keys="DOWN")
    two = await world.step(ctx, "press_keys", 3, element="r2", keys="DOWN")
    assert one["status"] == two["status"] == "succeeded"
    assert world.daemon.input_count() == 2


@pytest.mark.asyncio
async def test_unobserved_ref_is_refused_before_any_input(world):
    ctx = world.utter("Click OK.")
    result = await world.step(ctx, "click", 1, element="r99")
    assert result["status"] == "clarification_required", result
    assert result["execution_outcome"] == "not_started"
    assert world.daemon.inputs == []


@pytest.mark.asyncio
async def test_stale_ref_is_refused_without_input_then_recovers_after_observe(world):
    ctx = world.utter("Click Equals in Calculator.")
    await world.step(ctx, "observe", 1, app="Calculator", last_step=False)
    world.daemon.stale_next.add("r16")
    stale = await world.step(ctx, "click", 2, app="Calculator", element="r16")
    assert stale["execution_outcome"] == "no_effect", stale
    assert stale["code"] == "stale_ref"
    assert "Observe again" in stale["guidance"]
    assert world.daemon.inputs == []
    # The old ref is no longer usable from context.
    again = await world.step(ctx, "click", 3, app="Calculator", element="r16")
    assert again["status"] == "clarification_required"
    fresh = await world.step(ctx, "observe", 4, app="Calculator", last_step=False)
    new_ref = next(c["ref"] for c in fresh["controls"] if c.get("name") == "Equals")
    assert new_ref != "r16"
    clicked = await world.step(ctx, "click", 5, app="Calculator", element=new_ref)
    assert clicked["status"] == "succeeded"
    assert len(world.daemon.inputs) == 1


@pytest.mark.asyncio
async def test_lost_connection_after_input_is_unknown_and_never_replayed(world):
    ctx = world.utter("Type x.")
    await world.step(ctx, "observe", 1, last_step=False)
    world.daemon.transport_drop_after_input = True
    result = await world.step(ctx, "type", 2, element="r2", text="x")
    assert result["status"] == "outcome_unknown", result
    assert result["execution_outcome"] == "unknown"
    assert "never repeat" in result["guidance"]
    assert world.daemon.input_count() == 1
    # Refs were dropped: the same element must be observed again first.
    retry = await world.step(ctx, "type", 3, element="r2", text="x")
    assert retry["status"] == "clarification_required"
    assert world.daemon.input_count() == 1


@pytest.mark.asyncio
async def test_engine_restart_invalidates_context(world):
    ctx = world.utter("Type a.")
    await world.step(ctx, "observe", 1, last_step=False)
    world.daemon.restart_engine()
    ctx = world.utter("Type b.")
    result = await world.step(ctx, "observe", 1, last_step=False)
    # Rebound to the foreground window on the new engine instance.
    assert result["ok"] is True, result
    assert result["controls"][0]["ref"] != "r2"


@pytest.mark.asyncio
async def test_manual_foreground_change_asks_instead_of_guessing(world):
    ctx = world.utter("Type a.")
    await world.step(ctx, "observe", 1, last_step=False)
    world.daemon.active = "w2"  # the owner clicked Calculator
    ctx = world.utter("Type b.")
    result = await world.step(ctx, "type", 1, element="r2", text="b")
    assert result["status"] == "clarification_required", result
    assert "CalculatorApp" in result["reason"] and "Notepad" in result["reason"]
    assert world.daemon.inputs == []


@pytest.mark.asyncio
async def test_closed_window_clears_context(world):
    ctx = world.utter("Type a.")
    await world.step(ctx, "observe", 1, last_step=False)
    del world.daemon.windows["w1"]
    world.daemon.active = "w2"
    ctx = world.utter("Type b.")
    result = await world.step(ctx, "type", 1, element="r2", text="b")
    assert result["status"] == "clarification_required", result
    assert "no longer open" in result["reason"]
    assert world.tools._desktop.context.binding is None


@pytest.mark.asyncio
async def test_failed_step_that_changed_nothing_keeps_context(world):
    ctx = world.utter("Type a.")
    await world.step(ctx, "observe", 1, last_step=False)
    blocked = await world.step(ctx, "press_keys", 2, element="r2", keys="ALT+F4")
    assert blocked["execution_outcome"] == "not_started", blocked
    assert world.tools._desktop.context.binding is not None
    ctx = world.utter("Type b.")
    typed = await world.step(ctx, "type", 1, element="r2", text="b")
    assert typed["status"] == "succeeded", typed


@pytest.mark.asyncio
async def test_line_breaks_in_chat_are_refused(world):
    ctx = world.utter("Write a note to Asha in Fictional Chat and send it.")
    observed = await world.step(
        ctx, "observe", 1, app="Fictional Chat", last_step=False
    )
    assert observed["ok"] is True, observed
    multi = await world.step(
        ctx,
        "type",
        2,
        app="Fictional Chat",
        element="r20",
        text="line one\nline two",
        text_origin="generated",
    )
    assert multi["code"] == "line_break_not_allowed", multi
    one = await world.step(
        ctx,
        "type",
        3,
        app="Fictional Chat",
        element="r20",
        text="See you at five.",
        text_origin="generated",
    )
    assert one["status"] == "succeeded" and one["text_origin"] == "generated"
    assert [a["type"] for a in world.daemon.inputs] == ["type"]


@pytest.mark.asyncio
async def test_generated_document_with_line_breaks_types_into_notepad(world):
    ctx = world.utter("Write a short shopping list in Notepad.")
    await world.step(ctx, "observe", 1, app="Notepad", last_step=False)
    text = "Shopping list\n- apples\n- bread"
    typed = await world.step(
        ctx, "type", 2, app="Notepad", element="r2", text=text, text_origin="generated"
    )
    assert typed["status"] == "succeeded", typed
    assert typed["verification"] == "state"
    assert world.daemon.windows["w1"].elements[0]["value"] == text


@pytest.mark.asyncio
async def test_select_and_replace_text_semantics(world):
    world.daemon.windows["w1"].elements[0]["value"] = "Dear Bob"
    ctx = world.utter("Change Bob to Asha.")
    await world.step(ctx, "observe", 1, last_step=False)
    selected = await world.step(
        ctx, "select_text", 2, element="r2", text="Bob", last_step=False
    )
    assert selected["status"] == "succeeded", selected
    replaced = await world.step(ctx, "replace_text", 3, element="r2", text="Dear Asha")
    assert replaced["verification"] == "state", replaced
    assert [a["type"] for a in world.daemon.inputs] == ["select", "set_value"]


@pytest.mark.asyncio
async def test_partial_coverage_find_is_not_presented_as_complete(world):
    ctx = world.utter("Find the Clear button in Calculator.")
    found = await world.step(ctx, "find", 1, app="Calculator", query="Clear")
    assert found["ok"] is True, found
    assert [m["ref"] for m in found["matches"]] == ["r11"]
    assert found["complete"] is False
    assert "incomplete" in found["guidance"]


@pytest.mark.asyncio
async def test_spoken_stop_runs_nothing(world):
    ctx = world.utter("Stop.")
    result = await world.step(ctx, "observe", 1)
    assert result["status"] == "conversational_stop"
    assert world.daemon.calls == []


@pytest.mark.asyncio
async def test_superseded_call_runs_nothing(world):
    old = world.utter("Type old.")
    world.utter("Never mind, open Calculator.")
    result = await world.tools.operate_app(old, action="observe", step_number=1)
    assert result["status"] in {"superseded", "request_unverified"}, result
    assert world.daemon.calls == []


@pytest.mark.asyncio
async def test_password_fields_are_never_typed_into(world):
    world.daemon.windows["w1"].elements.append(
        {
            "ref": "r9",
            "role": "textbox",
            "name": "PIN",
            "value": "",
            "states": {"protected": "true"},
            "actions": ["type"],
        }
    )
    ctx = world.utter("Type 1234 in the PIN box.")
    await world.step(ctx, "observe", 1, last_step=False)
    result = await world.step(ctx, "type", 2, element="r9", text="1234")
    assert result["code"] == "protected_field", result
    assert world.daemon.inputs == []


@pytest.mark.asyncio
async def test_disallowed_chords_never_reach_the_engine(world):
    ctx = world.utter("Save it.")
    await world.step(ctx, "observe", 1, last_step=False)
    for n, keys in enumerate(["ALT+F4", "WIN+R", "F5"], start=2):
        result = await world.step(ctx, "press_keys", n, keys=keys)
        assert result["execution_outcome"] == "not_started", (keys, result)
    assert world.daemon.inputs == []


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
    daemon = FakeHcuDaemon(notepad(), calculator(), active="w1")
    yield _world(monkeypatch, daemon, broker)
    broker.close()


@pytest.mark.asyncio
async def test_real_authority_and_opa_admit_direct_desktop_steps(governed, monkeypatch):
    from tests.test_multistep_execution import _TestHello

    prompts: list[str] = []
    original = _TestHello.verify

    def counting(self, *, proposal, session_id):
        prompts.append(proposal.fingerprint)
        return original(self, proposal=proposal, session_id=session_id)

    monkeypatch.setattr(_TestHello, "verify", counting)
    ctx = governed.utter("Type hello in Notepad.")
    observed = await governed.step(ctx, "observe", 1, app="Notepad", last_step=False)
    assert observed["ok"] is True, observed
    typed = await governed.step(
        ctx, "type", 2, app="Notepad", element="r2", text="hello"
    )
    assert typed["status"] == "succeeded", typed
    again = await governed.step(
        ctx, "type", 3, app="Notepad", element="r2", text=" world"
    )
    assert again["status"] == "succeeded", again
    assert governed.daemon.windows["w1"].elements[0]["value"] == "hello world"
    # Policy: direct USER reads/reversible changes are direct_intent at trust 2.
    # The session's owner verification happens at most once, never per step.
    assert len(prompts) <= 1


@pytest.mark.asyncio
async def test_unverifiable_named_app_may_be_read_but_not_changed(monkeypatch):
    from tests.hcu_fake_daemon import FakeWindow, el

    tool = FakeWindow(
        "w5",
        "a5",
        "FictionalTool",
        "Fictional Tool",
        8181,
        r"C:\Tools\tool.exe",
        "",
        [el("r50", "textbox", "Notes", "kept", actions=["type"])],
    )
    daemon = FakeHcuDaemon(tool, active="w5")
    world = _world(monkeypatch, daemon, RecordingAuthority())
    ctx = world.utter("Type hi in Fictional Tool.")
    observed = await world.step(
        ctx, "observe", 1, app="Fictional Tool", last_step=False
    )
    assert observed["ok"] is True, observed
    typed = await world.step(
        ctx, "type", 2, app="Fictional Tool", element="r50", text="hi"
    )
    assert typed["status"] == "clarification_required", typed
    assert "could not confirm which program" in typed["reason"]
    assert "security" in typed["guidance"] and typed["code"] == "identity_unverified"
    assert daemon.inputs == []


@pytest.mark.asyncio
async def test_text_pattern_only_document_is_verified_by_text_read(world):
    world.daemon.windows["w1"].elements[0]["text_only"] = True
    ctx = world.utter("Type hello.")
    await world.step(ctx, "observe", 1, last_step=False)
    typed = await world.step(ctx, "type", 2, element="r2", text="hello")
    assert typed["verification"] == "state", typed
    read = await world.step(ctx, "read", 3, element="r2")
    assert read["text"] == "hello"


@pytest.mark.asyncio
async def test_uwp_app_behind_a_frame_host_binds_by_the_hosted_identity(world):
    # HCU reports ApplicationFrameHost's PID for Calculator (owner run).
    assert world.daemon.windows["w2"].host_pid
    world.daemon.active = "w2"
    ctx = world.utter("Click Clear in Calculator.")
    observed = await world.step(ctx, "observe", 1, app="Calculator", last_step=False)
    assert observed["ok"] is True and observed["app"] == "Calculator", observed
    clicked = await world.step(ctx, "click", 2, app="Calculator", element="r11")
    assert clicked["status"] == "succeeded", clicked


@pytest.mark.asyncio
async def test_multiline_text_is_verified_exactly_despite_collapsed_values(world):
    ctx = world.utter("Write a two line note.")
    await world.step(ctx, "observe", 1, last_step=False)
    text = "Line one\n  Line two"
    typed = await world.step(
        ctx, "replace_text", 2, element="r2", text=text, text_origin="generated"
    )
    assert typed["verification"] == "state", typed
    read = await world.step(ctx, "read", 3, element="r2")
    assert read["text"] == text  # exact, not the collapsed record value


@pytest.mark.asyncio
async def test_missing_element_asks_for_an_observation(world):
    ctx = world.utter("Click it.")
    result = await world.step(ctx, "click", 1)
    assert result["status"] == "clarification_required", result
    assert "observe" in result["guidance"]


@pytest.mark.asyncio
async def test_follow_up_may_name_the_app_just_opened_without_repeating_it(world):
    # Owner run: "Open Chrome." then "Select first profile." with app="Chrome"
    # from Live was refused because the latest words did not name the app.
    world.daemon.active = "w2"
    opened = await world.say("Open Calculator.", hint="open_app")
    assert opened["ok"] is True, opened
    ctx = world.utter("Now click on clear.")  # "click" must not match an app
    observed = await world.step(ctx, "observe", 1, app="calculator", last_step=False)
    assert observed["ok"] is True and observed["app"] == "Calculator", observed
    clicked = await world.step(ctx, "click", 2, app="Calculator", element="r11")
    assert clicked["status"] == "succeeded", clicked
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_an_unrelated_app_still_needs_the_owner_to_name_it(world):
    world.daemon.active = "w2"
    await world.say("Open Calculator.", hint="open_app")
    ctx = world.utter("Now click on clear.")
    result = await world.step(ctx, "observe", 1, app="Notepad")
    assert result["status"] == "clarification_required", result
    assert world.daemon.inputs == []


@pytest.fixture(params=["spoken", "session"])
def spoken(request, monkeypatch, tmp_path):
    """Real Authority + OPA in hands-free mode: no Windows Hello at all.

    "session" (owner decision 22 Dec 2026) must keep every Hands behaviour of
    "spoken": consequential steps still need a spoken yes."""

    opa = os.environ.get("JARVIS_TEST_OPA_BINARY") or "/home/claude/opa"
    if not Path(opa).is_file():
        pytest.skip("real OPA binary not available")
    from jarvis.authority import verifier as verifier_module
    from jarvis.authority.session import AuthoritySession
    from jarvis.authority.spoken_confirmation import BROKER
    from jarvis.capabilities import authority_bridge

    def no_hello(*_args, **_kwargs):
        raise AssertionError("Windows Hello must not be used in spoken mode")

    monkeypatch.setenv("JARVIS_OWNER_VERIFICATION", request.param)
    monkeypatch.setenv("JARVIS_OPA_PATH", opa)
    monkeypatch.setenv("JARVIS_AUTHORITY_AUDIT_DB", str(tmp_path / "audit.sqlite3"))
    monkeypatch.setattr(verifier_module.WindowsHelloVerifier, "verify", no_hello)
    BROKER.clear("desktop")
    session = AuthoritySession(
        session_id="wts:1",
        windows_session_id=1,
        windows_user_sid_hash="owner",
        active_unlocked=True,
        generation=0,
        created_at_monotonic=1.0,
    )
    holder = {"session": session}
    broker = authority_bridge.CapabilityAuthorityBroker(
        session_provider=types.SimpleNamespace(
            current_session=lambda: holder["session"], close=lambda: None
        )
    )
    daemon = FakeHcuDaemon(notepad(), calculator(), chat(), active="w1")
    daemon.windows["w3"].elements.append(
        {
            "ref": "r22",
            "role": "button",
            "name": "Delete message",
            "value": "",
            "states": {},
            "actions": ["click"],
        }
    )
    world = _world(monkeypatch, daemon, broker)
    world.windows_session = holder
    yield world
    broker.close()
    BROKER.clear("desktop")


@pytest.mark.asyncio
async def test_spoken_mode_runs_everyday_steps_without_any_prompt(spoken):
    ctx = spoken.utter("Type hello in Notepad.")
    await spoken.step(ctx, "observe", 1, app="Notepad", last_step=False)
    typed = await spoken.step(ctx, "type", 2, app="Notepad", element="r2", text="hello")
    assert typed["status"] == "succeeded", typed
    assert typed["verification"] == "state"


@pytest.mark.asyncio
async def test_enter_needs_a_spoken_yes_for_that_exact_step(spoken):
    ctx = spoken.utter("Press enter in Notepad.")
    await spoken.step(ctx, "observe", 1, app="Notepad", last_step=False)
    asked = await spoken.step(
        ctx, "press_keys", 2, app="Notepad", element="r2", keys="ENTER"
    )
    assert asked["status"] == "confirmation_required", asked
    assert asked["execution_outcome"] == "not_started"
    assert "ENTER" in asked["confirm"]
    assert spoken.daemon.inputs == []
    ctx = spoken.utter("Yes.")
    done = await spoken.step(
        ctx, "press_keys", 1, app="Notepad", element="r2", keys="ENTER", confirmed=True
    )
    assert done["status"] == "succeeded", done
    assert [a["keys"] for a in spoken.daemon.inputs] == [["ENTER"]]
    # The yes was used up: the same step asks again next time.
    again = await spoken.step(
        ctx, "press_keys", 2, app="Notepad", element="r2", keys="ENTER", confirmed=True
    )
    assert again["execution_outcome"] == "not_started", again
    assert len(spoken.daemon.inputs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply", ["No.", "Wait, don't.", "nós", "Yes but first open Calculator please now"]
)
async def test_anything_but_a_plain_yes_confirms_nothing(spoken, reply):
    ctx = spoken.utter("Press enter in Notepad.")
    await spoken.step(ctx, "observe", 1, app="Notepad", last_step=False)
    await spoken.step(ctx, "press_keys", 2, app="Notepad", element="r2", keys="ENTER")
    ctx = spoken.utter(reply)
    result = await spoken.step(
        ctx, "press_keys", 1, app="Notepad", element="r2", keys="ENTER", confirmed=True
    )
    assert result["execution_outcome"] == "not_started", result
    assert spoken.daemon.inputs == []


@pytest.mark.asyncio
async def test_the_model_cannot_confirm_on_its_own(spoken):
    ctx = spoken.utter("Press enter in Notepad.")
    await spoken.step(ctx, "observe", 1, app="Notepad", last_step=False)
    await spoken.step(ctx, "press_keys", 2, app="Notepad", element="r2", keys="ENTER")
    # Same utterance, no yes from the owner.
    result = await spoken.step(
        ctx, "press_keys", 3, app="Notepad", element="r2", keys="ENTER", confirmed=True
    )
    assert result["execution_outcome"] == "not_started", result
    assert spoken.daemon.inputs == []


@pytest.mark.asyncio
async def test_a_yes_does_not_carry_over_to_a_different_step(spoken):
    ctx = spoken.utter("Press enter in Notepad.")
    await spoken.step(ctx, "observe", 1, app="Notepad", last_step=False)
    await spoken.step(ctx, "press_keys", 2, app="Notepad", element="r2", keys="ENTER")
    ctx = spoken.utter("Yes.")
    other = await spoken.step(
        ctx, "press_keys", 1, app="Notepad", element="r2", keys="CTRL+S", confirmed=True
    )
    assert other["execution_outcome"] == "not_started", other
    assert spoken.daemon.inputs == []


@pytest.mark.asyncio
async def test_send_and_delete_run_after_yes_and_never_on_a_changed_control(spoken):
    ctx = spoken.utter("Send it in Fictional Chat.")
    await spoken.step(ctx, "observe", 1, app="Fictional Chat", last_step=False)
    asked = await spoken.step(ctx, "click", 2, app="Fictional Chat", element="r21")
    assert asked["status"] == "confirmation_required", asked
    assert "'Send'" in asked["confirm"]
    ctx = spoken.utter("Haan, kar do.")
    sent = await spoken.step(
        ctx, "click", 1, app="Fictional Chat", element="r21", confirmed=True
    )
    assert sent["status"] == "succeeded", sent
    # Delete is CRITICAL in Authority; a spoken yes satisfies it too (real OPA).
    ctx = spoken.utter("Delete the message.")
    asked = await spoken.step(ctx, "click", 1, app="Fictional Chat", element="r22")
    assert asked["status"] == "confirmation_required", asked
    # The control changes under JARVIS before the yes arrives.
    spoken.daemon.windows["w3"].elements[-1]["name"] = "Pay now"
    ctx = spoken.utter("Yes.")
    changed = await spoken.step(
        ctx, "click", 1, app="Fictional Chat", element="r22", confirmed=True
    )
    assert changed["execution_outcome"] == "no_effect", changed
    assert changed["code"] in {"blocked_control", "control_changed"}
    assert [a["type"] for a in spoken.daemon.inputs] == ["click"]


@pytest.mark.asyncio
async def test_never_allowed_controls_are_refused_before_asking(spoken):
    spoken.daemon.windows["w1"].elements.append(
        {"ref": "r8", "role": "button", "name": "Sign in", "value": "", "states": {}}
    )
    ctx = spoken.utter("Click sign in.")
    await spoken.step(ctx, "observe", 1, last_step=False)
    result = await spoken.step(ctx, "click", 2, element="r8")
    assert result["execution_outcome"] == "not_started", result
    assert result["status"] != "confirmation_required"
    assert spoken.daemon.inputs == []


@pytest.mark.asyncio
async def test_spoken_mode_does_nothing_while_windows_is_locked(spoken):
    from dataclasses import replace as dc_replace

    ctx = spoken.utter("Type hello in Notepad.")
    await spoken.step(ctx, "observe", 1, app="Notepad", last_step=False)
    spoken.windows_session["session"] = dc_replace(
        spoken.windows_session["session"], active_unlocked=False
    )
    result = await spoken.step(ctx, "type", 2, app="Notepad", element="r2", text="hi")
    assert result["ok"] is False, result
    assert result["execution_outcome"] == "not_started"
    assert spoken.daemon.inputs == []


@pytest.mark.asyncio
async def test_close_two_apps_in_one_sentence_needs_no_planner(world):
    import json

    world.utter("close calculator and notepad")
    result = await world.tools.execute_goal(
        operation_hint="",
        parameters_json="{}",
        evidence="",
        reference="none",
        actions_json=json.dumps(
            [
                {"operation": "close_app", "parameters": {"app": "Calculator"}},
                {"operation": "close_app", "parameters": {"app": "Notepad"}},
            ]
        ),
    )
    result = getattr(result, "output", result)
    assert result["ok"] is True, result
    assert world.planner.calls == 0


def _new_request(world):
    handle = types.SimpleNamespace(id=f"retry-{id(object())}", interrupted=False)
    world.conversation.bind_response_request(handle.id)
    return types.SimpleNamespace(speech_handle=handle)


@pytest.mark.asyncio
async def test_untranscribed_noise_does_not_cancel_the_request_for_good(
    world, monkeypatch
):
    # Owner run 19 Dec: a breath after "Search for ..." superseded the step,
    # then every retry was refused as a duplicate.
    monkeypatch.setattr("jarvis.voice.desktop_tool._TRANSCRIPT_SETTLE_SECONDS", 0.0)
    ctx = world.utter("Type abc.")
    session = world.tools._desktop
    original = session._run_step

    async def interrupted_mid_step(**kwargs):
        ctx.speech_handle.interrupted = True  # the breath cut the response
        return await original(**kwargs)

    monkeypatch.setattr(session, "_run_step", interrupted_mid_step)
    first = await world.step(ctx, "observe", 1, last_step=False)
    assert first["status"] == "superseded"
    monkeypatch.setattr(session, "_run_step", original)
    again = await world.step(_new_request(world), "observe", 1, last_step=False)
    assert again["status"] == "succeeded", again
    # Only once: a third identical call is a plain duplicate.
    third = await world.step(_new_request(world), "observe", 1, last_step=False)
    assert third["status"] == "already_handled"


@pytest.mark.asyncio
async def test_a_newer_instruction_still_supersedes(world, monkeypatch):
    monkeypatch.setattr("jarvis.voice.desktop_tool._TRANSCRIPT_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr("jarvis.voice.desktop_tool._SETTLE_WAIT_SECONDS", 0.2)
    old = world.utter("Type abc.")
    world.conversation.begin_user_activity()  # still speaking: not settled
    first = await world.step(old, "type", 1, element="r2", text="abc")
    assert first["status"] in {"superseded", "clarification_required"}
    again = await world.step(old, "type", 1, element="r2", text="abc")
    assert again["status"] != "succeeded"
    assert world.daemon.input_count() == 0


@pytest.mark.asyncio
async def test_repeated_duplicates_are_answered_silently(world, monkeypatch):
    from livekit.agents.llm import ToolResult

    monkeypatch.setattr(
        "jarvis.voice.silent_hands._provider_supports_silence", lambda context: True
    )
    ctx = world.utter("Type abc.")
    await world.step(ctx, "observe", 1, last_step=False)
    first = await world.tools.operate_app(ctx, action="observe", step_number=1)
    assert not isinstance(first, ToolResult)  # one answered duplicate
    second = await world.tools.operate_app(ctx, action="observe", step_number=1)
    assert isinstance(second, ToolResult) and second.reply_required is False
    assert second.output["status"] == "already_handled"


def _open_only(app):
    import json

    return json.dumps([{"operation": "open_app", "parameters": {"app": app}}])


async def _goal(world, text, actions_json):
    world.utter(text)
    result = await world.tools.execute_goal(
        operation_hint="open_app",
        parameters_json="{}",
        evidence="",
        reference="none",
        actions_json=actions_json,
    )
    return getattr(result, "output", result)


@pytest.mark.asyncio
async def test_open_then_in_app_steps_hand_back_to_live_without_planner(world):
    # Owner run 19 Dec: "Open WhatsApp. Then search for ... and then open the
    # chat." went to the planner and timed out.
    result = await _goal(
        world,
        "Open Fictional Chat. Then search for Akash and then open the chat.",
        _open_only("Fictional Chat"),
    )
    assert result["ok"] is True, result
    assert result["completion_mode"] == "in_app_handoff"
    assert result["request_complete"] is False
    assert result["remaining_steps"] == ["search for akash", "open the chat"]
    assert "operate_app" in result["guidance"]
    assert world.planner.calls == 0
    # Live continues inside the app it just opened, without naming it again.
    ctx = _new_request(world)
    observed = await world.step(ctx, "observe", 1, app="Fictional Chat")
    assert observed["status"] == "succeeded", observed
    assert "next" in observed


@pytest.mark.asyncio
async def test_a_second_app_action_is_not_handed_to_live(world):
    # "... then open Calculator" names an installed app: an app-level action
    # the model did not propose, so nothing runs on a partial proposal.
    result = await _goal(
        world, "Open Fictional Chat then open Calculator", _open_only("Fictional Chat")
    )
    assert result.get("completion_mode") != "in_app_handoff"
    assert world.planner.calls >= 1


@pytest.mark.asyncio
async def test_a_system_action_after_the_app_is_not_handed_to_live(world):
    result = await _goal(world, "Open Notepad and mute", _open_only("Notepad"))
    assert result.get("completion_mode") != "in_app_handoff"
    assert world.planner.calls >= 1


class _FakeRealtime:
    def __init__(self):
        from livekit.agents import llm

        self.chat_ctx = llm.ChatContext.empty()
        self.updates = []

    async def update_chat_ctx(self, chat_ctx):
        self.updates.append(chat_ctx)
        self.chat_ctx = chat_ctx


def _seeing(world, text, tmp_path):
    picture = tmp_path / "window.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    world.daemon.picture_path = str(picture)
    ctx = world.utter(text)
    rt = _FakeRealtime()
    ctx.session = types.SimpleNamespace(
        current_agent=types.SimpleNamespace(realtime_llm_session=rt)
    )
    return ctx, rt


@pytest.mark.asyncio
async def test_look_shows_only_the_window_then_zoom_and_point_clicks_precisely(
    world, tmp_path
):
    ctx, rt = _seeing(world, "Open the first chat in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    await world.step(ctx, "observe", 1, app="Fictional Chat", last_step=False)
    looked = await world.step(ctx, "look", 2, app="Fictional Chat", last_step=False)
    assert looked["status"] == "succeeded", looked
    assert "image" not in looked  # the file path is never handed to the model
    # Exactly the window region was zoomed, and the picture went to the model.
    zooms = [args for mode, args in world.daemon.calls if mode == "gui:zoom"]
    assert zooms[-1]["actions"][0]["region"] == [100, 50, 700, 450]
    from livekit.agents import llm

    sent = rt.updates[-1].items[-1]
    assert sent.role == "user"
    assert any(isinstance(part, llm.ImageContent) for part in sent.content)
    # No readable label: nothing is clicked; an enlarged view comes back.
    again = await world.step(
        ctx, "click_point", 3, app="Fictional Chat", point="500,500", label="First chat"
    )
    assert again["status"] == "point_again", again
    assert world.daemon.inputs == []
    zooms = [args for mode, args in world.daemon.calls if mode == "gui:zoom"]
    region = zooms[-1]["actions"][0]["region"]
    assert region[2] - region[0] < 600  # a part of the window, enlarged
    # Nothing identifies that spot (no text, no control): not clicked on the
    # label's word alone (review 25 Dec) ...
    refused = await world.step(
        ctx, "click_point", 4, app="Fictional Chat", point="500,500", label="First chat"
    )
    assert refused["ok"] is False and refused["code"] == "unverified_target", refused
    assert world.daemon.inputs == []
    # ... only as an unverified click (which needs the owner's yes where
    # confirmations are enforced; see test_an_unidentified_point_needs_the_owners_yes).
    await world.step(ctx, "look", 5, app="Fictional Chat", last_step=False)
    await world.step(
        ctx, "click_point", 6, app="Fictional Chat", point="500,500", label="First chat"
    )
    clicked = await world.step(
        ctx,
        "click_point",
        7,
        app="Fictional Chat",
        point="500,500",
        label="First chat",
        unverified=True,
    )
    assert clicked["status"] == "succeeded", clicked
    assert clicked["verification"] == "delivered"
    (click,) = world.daemon.inputs
    # Center of the enlarged view is the center of the original point.
    assert abs(click["x"] - 400) < 1.5 and abs(click["y"] - 250) < 1.5
    # The check: a picture of the window after the click was shown too.
    assert len(rt.updates) >= 3


@pytest.mark.asyncio
async def test_a_labelled_target_is_clicked_at_its_exact_text(world, tmp_path):
    from jarvis.computer.screen_ocr import OcrLine, OcrWord

    # The model points far off (row above); the label's text decides.
    world.ocr.lines = [
        OcrLine(
            "Another Contact",
            (OcrWord("Another", 40, 100, 70, 20), OcrWord("Contact", 115, 100, 70, 20)),
        ),
        OcrLine(
            "Akash Singh Thakur",
            (
                OcrWord("Akash", 40, 300, 60, 20),
                OcrWord("Singh", 105, 300, 55, 20),
                OcrWord("Thakur", 165, 300, 70, 20),
            ),
        ),
    ]
    ctx, _ = _seeing(
        world, "Open Akash Singh Thakur's chat in Fictional Chat.", tmp_path
    )
    world.daemon.active = "w3"
    looked = await world.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    assert "100%" not in " ".join(looked["text_lines"])
    assert looked["text_lines"][0].endswith("Another Contact")
    clicked = await world.step(
        ctx,
        "click_point",
        2,
        app="Fictional Chat",
        point="130,90",
        label="Akash Singh Thakur",
    )
    assert clicked["status"] == "succeeded", clicked
    assert clicked["snapped_to_text"] is True
    (click,) = world.daemon.inputs
    # Word box centre (137.5, 310) in the 2x picture -> frame (168.75, 205).
    assert abs(click["x"] - 168.75) < 0.01 and abs(click["y"] - 205) < 0.01
    assert clicked["text_lines"]  # the after-click check carries text too


@pytest.mark.asyncio
async def test_a_point_outside_the_window_sends_nothing(world, tmp_path):
    ctx, _ = _seeing(world, "Click the corner in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    await world.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    first = await world.step(
        ctx, "click_point", 2, app="Fictional Chat", point="0,0", label="Corner"
    )
    assert first["status"] == "point_again"
    result = await world.step(
        ctx, "click_point", 3, app="Fictional Chat", point="0,0", label="Corner"
    )
    assert result["ok"] is False and result["code"] == "outside_window"
    assert world.daemon.inputs == []


@pytest.mark.asyncio
async def test_each_click_is_answered_by_its_own_picture(world, tmp_path):
    from jarvis.computer.screen_ocr import OcrLine, OcrWord

    world.ocr.lines = [OcrLine("A", (OcrWord("A", 100, 100, 20, 20),))]
    ctx, _ = _seeing(world, "Click A in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    await world.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    first_look = world.tools._desktop.context.last_look
    await world.step(
        ctx, "click_point", 2, app="Fictional Chat", point="500,500", label="A"
    )
    assert len(world.daemon.inputs) == 1
    # The after-click picture replaced the one that was clicked from.
    assert world.tools._desktop.context.last_look not in {"", first_look}


@pytest.mark.asyncio
async def test_no_point_click_without_a_look_or_a_label(world, tmp_path):
    ctx, _ = _seeing(world, "Click something in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    first = await world.step(
        ctx, "click_point", 1, app="Fictional Chat", point="500,500", label="X"
    )
    assert first["ok"] is False and "Look at the window first" in first["reason"]
    await world.step(ctx, "look", 2, app="Fictional Chat", last_step=False)
    unlabeled = await world.step(
        ctx, "click_point", 3, app="Fictional Chat", point="5,5"
    )
    assert unlabeled["ok"] is False
    assert world.daemon.inputs == []


@pytest.mark.asyncio
async def test_unknown_geometry_means_no_pictures(world, tmp_path):
    ctx, rt = _seeing(world, "Look at Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    world.geometry.value = None
    result = await world.step(ctx, "look", 1, app="Fictional Chat")
    assert result["ok"] is False and result["code"] == "geometry_unknown"
    assert rt.updates == []


@pytest.mark.asyncio
async def test_a_window_behind_others_is_not_pictured_or_clicked(world, tmp_path):
    ctx, rt = _seeing(world, "Look at Fictional Chat.", tmp_path)
    world.daemon.active = "w1"  # Notepad is in front
    result = await world.step(ctx, "look", 1, app="Fictional Chat")
    assert result["ok"] is False and result["code"] == "not_in_front"
    assert "activate" in result["guidance"]
    assert rt.updates == []


@pytest.mark.asyncio
async def test_a_failed_picture_delivery_is_reported_not_hidden(world, tmp_path):
    ctx = world.utter("Look at Fictional Chat.")  # no realtime session to show it
    world.daemon.picture_path = str(tmp_path / "missing.png")
    world.daemon.active = "w3"
    result = await world.step(ctx, "look", 1, app="Fictional Chat")
    assert (
        result["ok"] is False and result["reason"] == "the picture could not be shown"
    )


@pytest.mark.asyncio
async def test_point_click_on_send_needs_a_spoken_yes(spoken, tmp_path):
    ctx, _ = _seeing(spoken, "Click send in Fictional Chat.", tmp_path)
    spoken.daemon.active = "w3"
    await spoken.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    asked = await spoken.step(
        ctx, "click_point", 2, app="Fictional Chat", point="500,500", label="Send"
    )
    assert asked["status"] == "confirmation_required", asked
    assert spoken.daemon.inputs == []


@pytest.mark.asyncio
async def test_point_click_on_sign_in_is_refused(spoken, tmp_path):
    ctx, _ = _seeing(spoken, "Click sign in in Fictional Chat.", tmp_path)
    spoken.daemon.active = "w3"
    await spoken.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    refused = await spoken.step(
        ctx, "click_point", 2, app="Fictional Chat", point="500,500", label="Sign in"
    )
    assert refused["ok"] is False
    assert spoken.daemon.inputs == []


async def _goal_raw(world, text, *, hint="", parameters="{}", actions=""):
    world.utter(text)
    result = await world.tools.execute_goal(
        operation_hint=hint,
        parameters_json=parameters,
        evidence="",
        reference="none",
        actions_json=actions,
    )
    return getattr(result, "output", result)


@pytest.mark.asyncio
async def test_open_a_thing_that_is_not_an_app_goes_back_to_live_at_once(world):
    # Owner run 19 Dec: "Open first chat." / "Open chat D." became open_app with
    # a non-app target and waited 8 s on the planner.
    result = await _goal_raw(
        world, "Open first chat.", hint="open_app", parameters='{"app": "first chat"}'
    )
    assert result["status"] == "use_operate_app", result
    assert result["execution_outcome"] == "not_started"
    assert "operate_app" in result["guidance"]
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_invented_in_app_operations_go_back_to_live_at_once(world):
    import json

    actions = json.dumps(
        [
            {"operation": "open_app", "parameters": {"app": "Fictional Chat"}},
            {"operation": "search_contacts", "parameters": {"name": "Akash"}},
            {"operation": "open_chat", "parameters": {"name": "Akash"}},
        ]
    )
    result = await _goal_raw(world, "Open chat of Akash Singh Thakur.", actions=actions)
    assert result["status"] == "use_operate_app", result
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_a_request_while_an_app_is_in_use_goes_to_live(world):
    ctx = world.utter("Look at Notepad.")
    await world.step(ctx, "observe", 1, app="Notepad")
    result = await _goal_raw(world, "Scroll down a little.")
    assert result["status"] == "use_operate_app", result
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_opening_a_real_app_still_opens_it(world):
    result = await _goal_raw(
        world, "Open Calculator.", hint="open_app", parameters='{"app": "Calculator"}'
    )
    assert result.get("ok") is True, result
    assert result.get("status") != "use_operate_app"


async def _pending_enter(world):
    ctx = world.utter("Type hi in Notepad and send it.")
    await world.step(ctx, "observe", 1, app="Notepad", last_step=False)
    asked = await world.step(ctx, "press_keys", 2, app="Notepad", keys="ENTER")
    assert asked["status"] == "confirmation_required", asked
    return world.tools._desktop


@pytest.mark.asyncio
async def test_jarvis_carries_out_send_it_when_the_model_cannot(spoken):
    desktop = await _pending_enter(spoken)
    assert desktop.pending_question()
    spoken.utter("Send it.")
    outcome = await desktop.answer_pending(spoken.conversation.turns[-1])
    assert outcome is not None and outcome["declined"] is False
    assert outcome["result"]["ok"] is True, outcome
    assert any(i.get("type") == "keypress" for i in spoken.daemon.inputs)
    assert desktop.pending_question() is None


@pytest.mark.asyncio
async def test_hindi_yes_counts(spoken):
    desktop = await _pending_enter(spoken)
    spoken.utter("भेज दो")
    outcome = await desktop.answer_pending(spoken.conversation.turns[-1])
    assert outcome["result"]["ok"] is True, outcome


@pytest.mark.asyncio
async def test_a_no_drops_the_pending_step(spoken):
    desktop = await _pending_enter(spoken)
    spoken.utter("No, don't send.")
    outcome = await desktop.answer_pending(spoken.conversation.turns[-1])
    assert outcome == {"declined": True, "summary": outcome["summary"]}
    assert spoken.daemon.input_count() == 0
    assert desktop.pending_question() is None


@pytest.mark.asyncio
async def test_other_words_are_not_an_answer(spoken):
    desktop = await _pending_enter(spoken)
    spoken.utter("Hello bhai, good morning.")
    assert await desktop.answer_pending(spoken.conversation.turns[-1]) is None
    assert spoken.daemon.input_count() == 0


@pytest.mark.asyncio
async def test_an_app_named_with_a_generic_word_still_opens(world):
    # Owner run 20 Dec: "Now open Brave browser." was refused because the
    # installed app is "Brave" and "browser" was an extra word.
    result = await _goal_raw(
        world,
        "Now open Calculator program.",
        hint="open_app",
        parameters='{"app": "Calculator program"}',
    )
    assert result.get("status") != "use_operate_app", result
    assert result.get("ok") is True, result


@pytest.mark.asyncio
async def test_a_remark_before_one_command_still_runs_the_command(world):
    # Owner run 20 Dec: "Wrong profile was selected. Close Chrome." went to
    # the planner (count rule) and timed out.
    await _goal_raw(
        world, "Open Calculator.", hint="open_app", parameters='{"app": "Calculator"}'
    )
    result = await _goal_raw(
        world,
        "That was the wrong window. Close Calculator.",
        hint="close_app",
        parameters='{"app": "Calculator"}',
    )
    assert result.get("ok") is True, result
    assert result["completion_mode"] == "remark_then_command"
    assert result["not_acted_on"] == ["that was the wrong window"]
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_a_negation_next_to_the_command_never_runs_it(world):
    await _goal_raw(
        world, "Open Calculator.", hint="open_app", parameters='{"app": "Calculator"}'
    )
    result = await _goal_raw(
        world,
        "Wait, not yet. Close Calculator.",
        hint="close_app",
        parameters='{"app": "Calculator"}',
    )
    assert result.get("completion_mode") != "remark_then_command", result
    assert result.get("ok") is not True, result


@pytest.mark.asyncio
async def test_hindi_remark_then_hindi_script_close_runs_the_close(world):
    await _goal_raw(
        world, "Open Calculator.", hint="open_app", parameters='{"app": "Calculator"}'
    )
    result = await _goal_raw(
        world,
        "गलत विंडो सेलेक्ट करी है। क्लोज Calculator",
        hint="close_app",
        parameters='{"app": "Calculator"}',
    )
    assert result.get("ok") is True, result
    assert result["completion_mode"] == "remark_then_command"
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_two_commands_with_one_proposed_never_drop_the_other(world):
    await _goal_raw(
        world, "Open Calculator.", hint="open_app", parameters='{"app": "Calculator"}'
    )
    result = await _goal_raw(
        world,
        "Notepad खोलो। Close Calculator.",
        hint="close_app",
        parameters='{"app": "Calculator"}',
    )
    assert result.get("completion_mode") != "remark_then_command", result


@pytest.mark.asyncio
async def test_right_click_and_hover_reveal_options_without_acting(world, tmp_path):
    # Owner run 20 Dec: "react thumbs up to the latest message" became a typed
    # and sent message. Reacting needs the message's own menu or hover button.
    from jarvis.computer.screen_ocr import OcrLine, OcrWord

    world.ocr.lines = [OcrLine("Send", (OcrWord("Send", 100, 100, 40, 20),))]
    ctx, _ = _seeing(world, "React to the last message in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    await world.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    right = await world.step(
        ctx,
        "click_point",
        2,
        app="Fictional Chat",
        point="500,500",
        label="Send",
        mouse="right_click",
        last_step=False,
    )
    # A context menu on a 'Send'-labelled item sends nothing: no yes needed.
    assert right["status"] == "succeeded", right
    assert world.daemon.inputs[-1]["button"] == "right"
    await world.step(ctx, "look", 3, app="Fictional Chat", last_step=False)
    hovered = await world.step(
        ctx,
        "click_point",
        4,
        app="Fictional Chat",
        point="500,500",
        label="Send",
        mouse="hover",
    )
    assert hovered["status"] == "succeeded", hovered
    assert world.daemon.inputs[-1]["gui"] == "move"


@pytest.mark.asyncio
async def test_the_send_question_says_what_will_be_sent(spoken):
    world = spoken
    ctx = world.utter("Type hello there in Fictional Chat.")
    world.daemon.active = "w3"
    await world.step(ctx, "observe", 1, app="Fictional Chat", last_step=False)
    typed = await world.step(
        ctx,
        "type",
        2,
        app="Fictional Chat",
        element="r20",
        text="hello there",
        last_step=False,
    )
    assert typed["ok"] is True, typed
    asked = await world.step(ctx, "press_keys", 3, app="Fictional Chat", keys="ENTER")
    assert asked["status"] == "confirmation_required", asked
    assert '"hello there"' in asked["confirm"]
    assert "hello there" in world.tools._desktop.pending_question()


@pytest.mark.asyncio
async def test_a_picture_click_is_judged_by_what_is_really_there(world, tmp_path):
    """Review 25 Dec: the model's label alone never decides the consequence.
    A send button under the point, called "arrow icon", is not clicked."""
    from hcu_fake_daemon import el

    world.daemon.windows["w3"].elements.append(
        el("r22", "button", "Send", bounds=[300, 150, 200, 200])
    )
    ctx, _ = _seeing(world, "Click the arrow in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    await world.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    first = await world.step(
        ctx, "click_point", 2, app="Fictional Chat", point="500,500", label="arrow icon"
    )
    assert first["status"] == "point_again"
    second = await world.step(
        ctx, "click_point", 3, app="Fictional Chat", point="500,500", label="arrow icon"
    )
    assert second["ok"] is False and second["code"] == "target_mismatch", second
    assert "Send" in second["reason"]
    assert [i for i in world.daemon.inputs if i.get("gui")] == []


@pytest.mark.asyncio
async def test_an_unidentified_point_needs_the_owners_yes(spoken, tmp_path):
    ctx, _ = _seeing(spoken, "Click the icon in Fictional Chat.", tmp_path)
    spoken.daemon.active = "w3"
    await spoken.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    await spoken.step(
        ctx, "click_point", 2, app="Fictional Chat", point="500,500", label="icon"
    )
    plain = await spoken.step(
        ctx, "click_point", 3, app="Fictional Chat", point="500,500", label="icon"
    )
    assert plain["ok"] is False and plain["code"] == "unverified_target", plain
    await spoken.step(ctx, "look", 4, app="Fictional Chat", last_step=False)
    flagged = await spoken.step(
        ctx,
        "click_point",
        5,
        app="Fictional Chat",
        point="500,500",
        label="icon",
        unverified="true",
    )
    assert flagged["status"] == "confirmation_required", flagged
    assert [i for i in spoken.daemon.inputs if i.get("gui")] == []


@pytest.mark.asyncio
async def test_a_harmless_label_snapped_inside_a_dangerous_line_is_not_clicked(
    world, tmp_path
):
    """Review 25 Dec (second round): "account" snapped onto "Delete account"
    took the label's (harmless) consequence. The whole line decides."""
    from jarvis.computer.screen_ocr import OcrLine, OcrWord

    world.ocr.lines = [
        OcrLine(
            "Delete account",
            (OcrWord("Delete", 100, 300, 70, 20), OcrWord("account", 175, 300, 80, 20)),
        )
    ]
    ctx, _ = _seeing(world, "Open the account page in Fictional Chat.", tmp_path)
    world.daemon.active = "w3"
    await world.step(ctx, "look", 1, app="Fictional Chat", last_step=False)
    result = await world.step(
        ctx, "click_point", 2, app="Fictional Chat", point="150,300", label="account"
    )
    assert result["ok"] is False and result["code"] == "target_mismatch", result
    assert "Delete account" in result["reason"]
    assert [i for i in world.daemon.inputs if i.get("gui")] == []
