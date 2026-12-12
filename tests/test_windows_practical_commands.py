"""W1/W2/W5/W7: canonical-transcript commands, contextual close, stops, duplicates.

These tests run the real governed Hands path (``HandsGoalAgentTools`` building
``GenericGroundedVoiceHandsOrchestrator`` over ``LeaseAwareCapabilityRuntime``),
the real app entity resolver, real executors with injected native backends, and a
recording Authority. The cloud planner is a fake that fails the test if called.
"""

from __future__ import annotations

import json

import pytest

from jarvis.capabilities.discovery import CapabilityResolver
from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.capabilities.windows_native import (
    AppLifecycleExecutor,
    SystemAudioExecutor,
)
from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.hands.app_catalog import AppCatalogError, InstalledApp
from jarvis.voice import hands_goal_tools
from jarvis.voice.hands_canonical_commands import (
    command_agrees,
    parse_canonical_command,
)
from jarvis.voice.hands_goal_tools import HandsGoalAgentTools, _compact_voice_result

APPS = (
    InstalledApp(display_name="Calculator", app_id="Microsoft.WindowsCalculator!App"),
    InstalledApp(display_name="Notepad", app_id="Microsoft.WindowsNotepad!App"),
    InstalledApp(display_name="Paint", app_id="Microsoft.Paint!App"),
)


class FakeCatalog:
    def entries(self):
        return APPS

    def resolve(self, query: str) -> InstalledApp:
        for app in APPS:
            if app.display_name.casefold() == str(query).casefold().strip():
                return app
        raise AppCatalogError(f"installed application was not found: {query}")

    def launch(self, app):  # pragma: no cover - backend is injected
        raise AssertionError("launch is performed by the injected backend")


class FakeLifecycle:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def open(self, app):
        self.calls.append(("open", app.display_name))
        return {"app": app.payload(), "launched": True, "running": True}

    def close(self, app):
        self.calls.append(("close", app.display_name))
        return {"app": app.payload(), "closed": True}


class FakeAudio:
    def __init__(self) -> None:
        self.volume = 20.0
        self.muted = False
        self.calls: list[tuple[str, object]] = []

    def set_volume(self, percent: float) -> None:
        self.calls.append(("set_volume", percent))
        self.volume = percent

    def set_mute(self, muted: bool) -> None:
        self.calls.append(("set_mute", muted))
        self.muted = muted

    def state(self):
        return {"volume_percent": self.volume, "muted": self.muted}


class RecordingAuthority:
    def __init__(self) -> None:
        self.events: list[str] = []

    def authorize(self, prepared):
        self.events.append(f"authorize:{prepared.request.operation}")
        return object()

    def consume(self, authorized) -> None:
        self.events.append("consume")

    def audit_result(self, *, session_id, authorized, result) -> None:
        self.events.append(f"audit:{result.status.value}")

    def close(self) -> None:
        pass


class ForbiddenPlanner:
    provider_name = "test"
    model_name = "test-model"

    def __init__(self) -> None:
        self.calls = 0

    async def route(self, **kwargs):
        self.calls += 1
        raise AssertionError("the cloud planner must not be called")

    async def next_action(self, **kwargs):
        self.calls += 1
        raise AssertionError("the cloud planner must not be called")


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(
        "jarvis.hands.orchestrator.WindowsAppsFolderCatalog", FakeCatalog
    )
    lifecycle = FakeLifecycle()
    audio = FakeAudio()
    app_executor = AppLifecycleExecutor(lifecycle, catalog=FakeCatalog())
    audio_executor = SystemAudioExecutor(audio)
    authority = RecordingAuthority()
    planner = ForbiddenPlanner()
    runtime = CapabilityRuntime(
        executors=(app_executor, audio_executor),
        resolver=CapabilityResolver(
            (), builtins=(app_executor.descriptor, audio_executor.descriptor)
        ),
        authority=authority,
        hands_planner=planner,
    )
    conversation = ConversationSession(session_id="practical")
    conversation.start()
    tools = HandsGoalAgentTools(runtime, conversation)

    class World:
        pass

    w = World()
    w.lifecycle, w.audio, w.authority, w.planner = lifecycle, audio, authority, planner
    w.conversation, w.tools = conversation, tools

    async def say(text, hint="", params="{}"):
        conversation.begin_user_activity()
        conversation.accept_turn(ConversationRole.USER, text)
        return await tools.execute_goal(operation_hint=hint, parameters_json=params)

    w.say = say
    return w


# -- W1: canonical recognition -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "operation", "parameters"),
    [
        ("Jalves, open Notepad.", "open_app", {"app": "notepad"}),
        ("Jervis mute.", "mute_master_volume", {}),
        ("Jalvesh, set audio to 80%.", "set_master_volume", {"percent": 80.0}),
        ("jueves close Notepad", "close_app", {"app": "notepad"}),
        ("jardín open Paint", "open_app", {"app": "paint"}),
        (
            "Okay Jarvis, set the volume to fifty percent",
            "set_master_volume",
            {"percent": 50.0},
        ),
        ("Jarvis, volume 30 percent kar do", "set_master_volume", {"percent": 30.0}),
        ("volume ko 40 pe kar do", "set_master_volume", {"percent": 40.0}),
        ("Achha, Notepad kholo", "open_app", {"app": "notepad"}),
        ("theek hai, calculator band kar do", "close_app", {"app": "calculator"}),
        ("Jarvis volume mute karo", "mute_master_volume", {}),
        ("set brightness to seventy five", "set_display_brightness", {"percent": 75}),
        ("close Microsoft Edge please", "close_app", {"app": "microsoft edge"}),
        ("set volume to 2.5", "set_master_volume", {"percent": 2.5}),
    ],
)
def test_w1_bounded_normalisation_recognises_whole_commands(
    text, operation, parameters
):
    command = parse_canonical_command(text)
    assert command is not None and command.kind == "action"
    assert command.operation == operation
    assert command.parameters == parameters


@pytest.mark.parametrize(
    "text",
    [
        "don't close Notepad",
        "Do not set volume to 30 percent.",
        "Notepad band mat karo",
        "open Notepad and Calculator",
        "close Notepad, then open Paint",
        "set volume to 30 percent and open Calculator",
        "what is the capital of Japan",
        "turn the volume up",
        "open it",
        "jueves",
        "jueves es mi día favorito",
        "el jardín es bonito",
        "Travis, open Notepad",  # not a bounded wake transcription
        "please tell me about Jarvis open source",
    ],
)
def test_w1_negation_compounds_and_unknown_leading_words_are_not_recognised(text):
    command = parse_canonical_command(text)
    assert command is None or command.kind not in {"action", "contextual_close"}


def test_w1_wake_variants_are_not_replaced_inside_a_command():
    # "jueves"/"jardín" are only stripped as a leading vocative, never rewritten or
    # removed elsewhere: inside a target they leave the utterance to the planner.
    assert parse_canonical_command("open jardín planner") is None
    assert parse_canonical_command("close the jueves notes") is None


@pytest.mark.parametrize(
    "text",
    [
        "Set volume to 250 percent",
        "Jarvis set audio to 250%",
        "Okay, now sit back. 250%.",
    ],
)
def test_w1_out_of_range_percent_requests_clarification_never_fifty(text):
    command = parse_canonical_command(text)
    assert command is not None and command.kind == "clarify"
    assert "0 and 100" in command.question
    assert command.parameters == {}


def test_w1_missing_number_is_never_invented():
    command = parse_canonical_command("set the volume")
    assert command is not None and command.kind == "clarify"


def test_w1_hint_must_agree_with_the_transcript():
    command = parse_canonical_command("Jarvis, set my volume to 30 percent.")
    assert command_agrees(command, "set_master_volume", {"percent": 30})
    assert not command_agrees(command, "set_master_volume", {"percent": 50})
    assert not command_agrees(command, "set_display_brightness", {"percent": 30})


@pytest.mark.asyncio
async def test_w1_misheard_wake_name_executes_without_any_planner_call(world):
    result = await world.say("Jalves, open Notepad.")
    assert result["ok"] is True and result["completion_mode"] == "canonical_transcript"
    assert world.lifecycle.calls == [("open", "Notepad")]
    assert world.planner.calls == 0
    assert world.authority.events == [
        "authorize:open_app",
        "consume",
        "audit:succeeded",
    ]


@pytest.mark.asyncio
async def test_w1_canonical_command_does_not_depend_on_the_model_hint(world):
    # No hint at all, then a wrong hint: the transcript decides both times.
    first = await world.say("Jalvesh, set audio to 80%.")
    second = await world.say(
        "Jervis mute.", hint="set_master_volume", params=json.dumps({"percent": 50})
    )
    assert first["ok"] is True and second["ok"] is True
    assert world.audio.calls == [("set_volume", 80.0), ("set_mute", True)]
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_w1_out_of_range_clarifies_without_execution_or_planner(world):
    result = await world.say(
        "Set volume to 250 percent",
        hint="set_master_volume",
        params=json.dumps({"percent": 50}),
    )
    assert result["status"] == "clarification_required"
    assert result["execution_outcome"] == "not_started"
    assert world.audio.calls == [] and world.planner.calls == 0


@pytest.mark.asyncio
async def test_w1_ungrounded_app_falls_back_to_planner_before_execution(world):
    # "Spotify" is not installed in this catalogue: grounding rejects the derived
    # command before execution, so the existing planner path decides (here: fails).
    result = await world.say("open Spotify")
    assert world.lifecycle.calls == []
    assert world.planner.calls == 1
    assert result["ok"] is False


# -- W2: contextual close ------------------------------------------------------------


@pytest.mark.asyncio
async def test_w2_close_it_after_open_closes_the_verified_app(world):
    await world.say("open Calculator")
    result = await world.say("Okay. Close it.")
    assert result["ok"] is True and result["completion_mode"] == "canonical_context"
    assert world.lifecycle.calls == [("open", "Calculator"), ("close", "Calculator")]
    assert world.planner.calls == 0


@pytest.mark.asyncio
async def test_w2_hinglish_contextual_close(world):
    await world.say("Notepad kholo")
    result = await world.say("isko band karo")
    assert result["ok"] is True
    assert world.lifecycle.calls[-1] == ("close", "Notepad")


@pytest.mark.asyncio
async def test_w2_close_it_without_a_verified_open_asks_which_app(world):
    result = await world.say("close it")
    assert result["status"] == "clarification_required"
    assert result["clarification_question"] == "Which app would you like me to close?"
    assert world.lifecycle.calls == [] and world.planner.calls == 0


@pytest.mark.asyncio
async def test_w2_close_it_after_a_close_is_ambiguous_not_foreground(world):
    await world.say("open Calculator")
    await world.say("open Paint")
    await world.say("close Paint")
    result = await world.say("close it")
    assert result["status"] == "clarification_required"
    assert world.lifecycle.calls[-1] == ("close", "Paint")


@pytest.mark.asyncio
async def test_w2_stale_open_is_not_a_contextual_target(world):
    await world.say("open Calculator")
    for _ in range(4):
        await world.say("mute")
    result = await world.say("close it")
    assert result["status"] == "clarification_required"
    assert ("close", "Calculator") not in world.lifecycle.calls


@pytest.mark.asyncio
async def test_w2_failed_open_is_not_a_contextual_target(world):
    world.lifecycle.open = lambda app: {"app": app.payload(), "running": False}
    await world.say("open Calculator")
    result = await world.say("close it")
    assert result["status"] == "clarification_required"


# -- W5: conversational stop ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Jarvis stop.", "speech"),
        ("ruko", "speech"),
        ("bas karo", "speech"),
        ("never mind", "cancel"),
        ("Jervis, cancel that", "cancel"),
    ],
)
async def test_w5_pure_stop_executes_nothing_and_skips_the_planner(world, text, kind):
    result = await world.say(text, hint="stop_media")
    assert result["status"] == "conversational_stop"
    assert result["stop_kind"] == kind
    assert result["execution_outcome"] == "not_started"
    assert world.authority.events == [] and world.planner.calls == 0


@pytest.mark.asyncio
async def test_w5_stop_the_music_is_a_media_command_not_a_speech_stop(world):
    command = parse_canonical_command("Jarvis, stop the music")
    assert command is not None and command.operation == "stop_media"


@pytest.mark.asyncio
async def test_w5_compound_stop_then_command_runs_only_the_command(world):
    result = await world.say("Jarvis stop. Open calculator.")
    assert result["ok"] is True
    assert world.lifecycle.calls == [("open", "Calculator")]
    assert world.planner.calls == 0
    also = await world.say("stop and close calculator")
    assert also["ok"] is True and world.lifecycle.calls[-1] == ("close", "Calculator")


# -- W7: duplicate calls -------------------------------------------------------------


@pytest.mark.asyncio
async def test_w7_duplicate_call_returns_the_terminal_earlier_outcome(world):
    first = await world.say("open Notepad")
    duplicate = await world.tools.execute_goal(operation_hint="open_app")
    assert first["ok"] is True
    assert duplicate["status"] == "already_handled"
    assert duplicate["earlier_result"]["ok"] is True
    assert world.lifecycle.calls == [("open", "Notepad")]


def test_w7_terminal_results_carry_do_not_repeat_guidance():
    success = _compact_voice_result({"ok": True, "status": "succeeded"})
    failure = _compact_voice_result({"ok": False, "status": "failed"})
    assert "Do not call use_computer again" in success["guidance"]
    assert "Do not call use_computer again" in failure["guidance"]
    superseded = _compact_voice_result(
        {"ok": False, "status": "superseded", "guidance": "kept"}
    )
    assert superseded["guidance"] == "kept"


def test_w7_duplicate_while_first_is_running_is_in_progress():
    conversation = ConversationSession(session_id="dup")
    conversation.start()
    tools = HandsGoalAgentTools.__new__(HandsGoalAgentTools)
    tools._generation_outcomes = hands_goal_tools.OrderedDict({7: None})
    result = tools._duplicate_result(7)
    assert result["status"] == "already_in_progress"
    assert result["execution_outcome"] == "not_started"
