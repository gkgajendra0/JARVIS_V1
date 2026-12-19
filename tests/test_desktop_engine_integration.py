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


def _world(monkeypatch, daemon, authority):
    monkeypatch.setattr("jarvis.hands.app_catalog.WindowsAppsFolderCatalog", Catalog)
    monkeypatch.setattr("jarvis.hands.orchestrator.WindowsAppsFolderCatalog", Catalog)
    engines: list[HcuDesktopEngine] = []

    def engine_factory():
        engine = HcuDesktopEngine(transport_factory=lambda: daemon)
        engines.append(engine)
        return engine

    executors = (
        AppLifecycleExecutor(FakeLifecycle(), catalog=Catalog()),
        DesktopInteractExecutor(engine_factory, identity_lookup=daemon.identity),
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
    blocked = await world.step(ctx, "press_keys", 2, element="r2", keys="ENTER")
    assert blocked["execution_outcome"] == "not_started", blocked
    assert world.tools._desktop.context.binding is not None
    ctx = world.utter("Type b.")
    typed = await world.step(ctx, "type", 1, element="r2", text="b")
    assert typed["status"] == "succeeded", typed


@pytest.mark.asyncio
async def test_send_controls_and_line_breaks_in_chat_are_refused(world):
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
    send = await world.step(ctx, "click", 4, app="Fictional Chat", element="r21")
    assert send["code"] == "blocked_control", send
    assert send["execution_outcome"] == "no_effect"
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
    for n, keys in enumerate(["CTRL+S", "ALT+F4", "WIN+R", "ENTER"], start=2):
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
    assert "could not verify" in typed["reason"]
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
