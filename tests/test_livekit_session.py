from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from livekit.agents import (
    CloseEvent,
    CloseReason,
    ConversationItemAddedEvent,
    ErrorEvent,
    UserInputTranscribedEvent,
)
from livekit.agents.llm import ChatMessage

from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationSession, ConversationStatus
from jarvis.logging_config import configure_logging
from jarvis.memory.live_context import LiveContext
from jarvis.voice.agent import INSTRUCTIONS
from jarvis.voice.livekit_session import (
    LiveKitConversationBridge,
    _create_realtime_model,
    create_voice_session,
)


class FakeAgentSession:
    def __init__(self) -> None:
        self.handlers: dict[str, Callable[[Any], None]] = {}

    def on(self, event: str, callback: Callable[[Any], None]) -> Callable[[Any], None]:
        self.handlers[event] = callback
        return callback

    def emit(self, event: str, value: Any) -> None:
        self.handlers[event](value)


class RejectingConversation(ConversationSession):
    def accept_turn(self, *args: Any, **kwargs: Any):
        del args, kwargs
        raise RuntimeError("controlled canonical rejection")


@dataclass
class FakeError:
    recoverable: bool

    def __str__(self) -> str:
        return "controlled test error"


def message(
    item_id: str,
    role: str,
    text: str,
    *,
    interrupted: bool = False,
) -> ChatMessage:
    return ChatMessage(
        id=item_id,
        role=role,
        content=[text],
        interrupted=interrupted,
    )


def active_bridge() -> tuple[FakeAgentSession, LiveKitConversationBridge]:
    livekit = FakeAgentSession()
    conversation = ConversationSession()
    conversation.start()
    bridge = LiveKitConversationBridge(
        livekit,  # type: ignore[arg-type]
        conversation,
        LiveContext(max_recent_turns=8),
        show_transcript=False,
    )
    return livekit, bridge


def test_committed_items_write_once_and_preserve_repeated_text() -> None:
    livekit, bridge = active_bridge()
    first = ConversationItemAddedEvent(item=message("one", "user", "repeat"))
    second = ConversationItemAddedEvent(item=message("two", "user", "repeat"))

    livekit.emit("conversation_item_added", first)
    livekit.emit("conversation_item_added", first)
    livekit.emit("conversation_item_added", second)

    turns = bridge.conversation.turns
    assert [turn.text for turn in turns] == ["repeat", "repeat"]
    assert [turn.external_item_id for turn in turns] == ["one", "two"]
    assert all(turn.turn_id != turn.external_item_id for turn in turns)
    assert turns[0].turn_id != turns[1].turn_id
    assert bridge.live_context.recent_turns == turns


@pytest.mark.parametrize("advance_activity", [True, False])
def test_identical_transcript_first_utterances_keep_distinct_item_identities(
    advance_activity,
):
    livekit, bridge = active_bridge()
    observed = []
    bridge.add_accepted_turn_observer(observed.append)
    for item_id in ("one", "two"):
        if advance_activity:
            bridge.conversation.begin_user_activity()
        transcript = UserInputTranscribedEvent(
            transcript="Open calculator",
            is_final=True,
            item_id=item_id,
        )
        committed = ConversationItemAddedEvent(
            item=message(item_id, "user", "Open calculator")
        )
        for event, value in (
            ("user_input_transcribed", transcript),
            ("user_input_transcribed", transcript),
            ("conversation_item_added", committed),
            ("conversation_item_added", committed),
        ):
            livekit.emit(event, value)

    assert [turn.external_item_id for turn in bridge.conversation.turns] == [
        "one",
        "two",
    ]
    assert [turn.user_utterance_generation for turn in observed] == [1, 2]
    assert bridge.live_context.recent_turns == bridge.conversation.turns


def test_identical_transcripts_without_item_ids_keep_distinct_activity_epochs():
    livekit, bridge = active_bridge()
    for index, item_id in enumerate(("one", "two"), start=1):
        bridge.conversation.begin_user_activity()
        transcript = UserInputTranscribedEvent(
            transcript="Open calculator", is_final=True
        )
        livekit.emit("user_input_transcribed", transcript)
        livekit.emit("user_input_transcribed", transcript)
        assert bridge.conversation.user_utterance_generation == index
        livekit.emit(
            "conversation_item_added",
            ConversationItemAddedEvent(
                item=message(item_id, "user", "Open calculator")
            ),
        )
    assert [turn.user_activity_epoch for turn in bridge.conversation.turns] == [1, 2]


def test_unrelated_committed_item_cannot_consume_same_text_pending_transcript():
    livekit, bridge = active_bridge()
    livekit.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(transcript="repeat", is_final=True, item_id="one"),
    )
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("two", "user", "repeat")),
    )
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("one", "user", "repeat")),
    )
    assert [turn.external_item_id for turn in bridge.conversation.turns] == [
        "one",
        "two",
    ]


def test_old_unidentified_transcript_cannot_consume_new_activity_committed_turn():
    livekit, bridge = active_bridge()
    bridge.conversation.begin_user_activity()
    livekit.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(transcript="repeat", is_final=True),
    )
    bridge.conversation.begin_user_activity()
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("new-utterance", "user", "repeat")),
    )
    assert [turn.user_activity_epoch for turn in bridge.conversation.turns] == [1, 2]


@pytest.mark.parametrize("configuration", ["constructor", "environment"])
def test_default_voice_logs_keep_operations_without_retaining_transcripts(
    tmp_path, monkeypatch, configuration
):
    monkeypatch.setenv("JARVIS_MACHINE_CONFIG", str(tmp_path / "missing-machine.json"))
    monkeypatch.delenv("JARVIS_SHOW_TRANSCRIPT", raising=False)
    config = (
        JarvisConfig()
        if configuration == "constructor"
        else JarvisConfig.from_environment()
    )
    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level
    target = tmp_path / "synthetic.jsonl"
    try:
        configure_logging("INFO", jsonl_path=target)
        livekit, bridge = active_bridge()
        bridge._show_transcript = config.show_transcript
        livekit.emit(
            "conversation_item_added",
            ConversationItemAddedEvent(
                item=message(
                    "one", "user", "Fictional private favorite food is plum waffles"
                )
            ),
        )
        livekit.emit(
            "conversation_item_added",
            ConversationItemAddedEvent(
                item=message(
                    "reply", "assistant", "Fictional assistant private response"
                )
            ),
        )
        logging.getLogger("jarvis.test").info("operational health is available")
        for handler in root.handlers:
            handler.flush()
        content = target.read_text(encoding="utf-8")
        assert "operational health is available" in content
        assert "plum waffles" not in content
        assert "assistant private response" not in content
        assert len(bridge.conversation.turns) == 2
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers = previous_handlers
        root.setLevel(previous_level)


def test_final_empty_transcript_does_not_create_canonical_user_turn() -> None:
    livekit, bridge = active_bridge()
    empty_activity = bridge.conversation.begin_user_activity()

    livekit.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(transcript="", is_final=True, item_id="empty-one"),
    )

    assert empty_activity == 1
    assert bridge.conversation.user_activity_epoch == 1
    assert bridge.conversation.user_utterance_generation == 0
    assert bridge.conversation.turns == ()

    real_activity = bridge.conversation.begin_user_activity()
    livekit.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(
            transcript="Set volume to 30 percent",
            is_final=True,
            item_id="real-one",
        ),
    )
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=message("real-one", "user", "Set volume to 30 percent")
        ),
    )

    assert real_activity == 2
    assert len(bridge.conversation.turns) == 1
    turn = bridge.conversation.turns[0]
    assert turn.user_utterance_generation == 1
    assert turn.user_activity_epoch == real_activity


def test_interim_empty_transcript_does_not_create_canonical_user_turn() -> None:
    livekit, bridge = active_bridge()
    activity_epoch = bridge.conversation.begin_user_activity()

    livekit.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(transcript="", is_final=False),
    )

    assert bridge.conversation.user_utterance_generation == 0
    assert bridge.conversation.turns == ()

    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("real-one", "user", "Open calculator")),
    )

    turn = bridge.conversation.turns[0]
    assert turn.user_utterance_generation == 1
    assert turn.user_activity_epoch == activity_epoch


def test_nonempty_final_transcript_commits_once_before_conversation_item() -> None:
    livekit, bridge = active_bridge()
    activity_epoch = bridge.conversation.begin_user_activity()

    livekit.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(
            transcript="Open calculator", is_final=True, item_id="real-one"
        ),
    )

    assert len(bridge.conversation.turns) == 1
    turn = bridge.conversation.turns[0]
    assert turn.user_utterance_generation == 1
    assert turn.user_activity_epoch == activity_epoch

    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("real-one", "user", "Open calculator")),
    )

    assert bridge.conversation.turns == (turn,)
    assert bridge.live_context.recent_turns == (turn,)


def test_accepted_turn_observer_receives_exact_canonical_turn() -> None:
    livekit, bridge = active_bridge()
    observed = []
    bridge.add_accepted_turn_observer(observed.append)

    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("one", "user", "canonical text")),
    )

    assert len(observed) == 1
    assert observed[0] is bridge.conversation.turns[0]
    assert observed[0] is bridge.live_context.recent_turns[0]


def test_observer_failure_cannot_reject_a_canonical_turn() -> None:
    livekit, bridge = active_bridge()

    def fail_observer(_turn) -> None:
        raise RuntimeError("controlled observer failure")

    bridge.add_accepted_turn_observer(fail_observer)

    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("one", "user", "still accepted")),
    )

    assert [turn.text for turn in bridge.conversation.turns] == ["still accepted"]


def test_live_context_updates_only_after_canonical_acceptance_succeeds() -> None:
    livekit = FakeAgentSession()
    conversation = RejectingConversation()
    conversation.start()
    live_context = LiveContext(max_recent_turns=4)
    LiveKitConversationBridge(
        livekit,  # type: ignore[arg-type]
        conversation,
        live_context,
        show_transcript=False,
    )
    event = ConversationItemAddedEvent(item=message("rejected", "user", "do not add"))

    with pytest.raises(RuntimeError, match="controlled canonical rejection"):
        livekit.emit("conversation_item_added", event)
    with pytest.raises(RuntimeError, match="controlled canonical rejection"):
        livekit.emit("conversation_item_added", event)

    assert live_context.recent_turns == ()


def test_interrupted_assistant_item_is_marked_partial() -> None:
    livekit, bridge = active_bridge()
    event = ConversationItemAddedEvent(
        item=message("assistant-one", "assistant", "Partial answer", interrupted=True)
    )

    livekit.emit("conversation_item_added", event)

    assert bridge.conversation.turns[0].interrupted is True
    assert bridge.live_context.recent_turns[0].interrupted is True


def test_empty_and_unsupported_items_do_not_write_turns() -> None:
    livekit, bridge = active_bridge()
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("empty", "user", "   ")),
    )
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("system", "system", "ignored")),
    )

    assert bridge.conversation.turns == ()
    assert bridge.live_context.recent_turns == ()


def test_recoverable_error_keeps_session_active() -> None:
    livekit, bridge = active_bridge()
    livekit.emit("error", ErrorEvent(error=FakeError(True), source=object()))
    assert bridge.conversation.status is ConversationStatus.ACTIVE


def test_terminal_error_fails_and_close_preserves_failure() -> None:
    livekit, bridge = active_bridge()
    livekit.emit("error", ErrorEvent(error=FakeError(False), source=object()))
    livekit.emit("close", CloseEvent(reason=CloseReason.ERROR))
    assert bridge.conversation.status is ConversationStatus.FAILED
    assert bridge.live_context.recent_turns == ()


def test_close_without_error_closes_session_and_disposes_live_context() -> None:
    livekit, bridge = active_bridge()
    closed: list[bool] = []
    bridge.add_close_observer(lambda: closed.append(True))
    livekit.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(item=message("one", "user", "temporary context")),
    )
    assert len(bridge.live_context.recent_turns) == 1

    livekit.emit("close", CloseEvent(reason=CloseReason.USER_INITIATED))

    assert bridge.conversation.status is ConversationStatus.CLOSED
    assert bridge.live_context.recent_turns == ()
    assert closed == [True]


def test_api_key_is_required_before_session_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        create_voice_session(JarvisConfig())


def test_gemini_api_key_is_required_only_for_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        _create_realtime_model(JarvisConfig(ai_provider="gemini"))


def test_gemini_model_keeps_provider_native_activity_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    sentinel = object()

    def fake_model(**kwargs: Any) -> object:
        captured.update(kwargs)
        return sentinel

    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    monkeypatch.setattr(
        "jarvis.voice.livekit_session.google.realtime.RealtimeModel", fake_model
    )

    model = _create_realtime_model(
        JarvisConfig(
            ai_provider="gemini",
            gemini_realtime_model="gemini-test",
            gemini_realtime_voice="Gacrux",
        )
    )

    assert model is sentinel
    assert captured["model"] == "gemini-test"
    assert captured["voice"] == "Gacrux"
    assert captured["api_key"] == "test-google-key"
    assert captured["instructions"] == INSTRUCTIONS
    assert captured["input_audio_transcription"] == {}
    assert captured["output_audio_transcription"] == {}
    realtime_input = captured["realtime_input_config"]
    activity = realtime_input.automatic_activity_detection
    assert activity.disabled is not True
    assert activity.start_of_speech_sensitivity == "START_SENSITIVITY_LOW"
    assert activity.end_of_speech_sensitivity == "END_SENSITIVITY_LOW"
    assert activity.prefix_padding_ms == 300
    assert activity.silence_duration_ms == 800
    assert realtime_input.activity_handling == "START_OF_ACTIVITY_INTERRUPTS"


def test_openai_model_uses_stricter_vad_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_model(**kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    monkeypatch.setattr(
        "jarvis.voice.livekit_session.openai.realtime.RealtimeModel", fake_model
    )

    _create_realtime_model(JarvisConfig(ai_provider="openai"))

    assert captured["turn_detection"].threshold == 0.8


@pytest.mark.parametrize("enabled", [False, True])
def test_transcript_visibility_logs_canonical_words_and_masks_credentials(
    caplog, enabled
):
    livekit, bridge = active_bridge()
    bridge._show_transcript = enabled
    key = "AIza" + "x" * 35
    with caplog.at_level(logging.INFO):
        livekit.emit(
            "conversation_item_added",
            ConversationItemAddedEvent(
                item=message("visible-user", "user", "I own a City")
            ),
        )
        livekit.emit(
            "conversation_item_added",
            ConversationItemAddedEvent(
                item=message("visible-assistant", "assistant", "Understood.")
            ),
        )
        livekit.emit(
            "conversation_item_added",
            ConversationItemAddedEvent(
                item=message("secret-user", "user", "Here is " + key)
            ),
        )
    assert ("I own a City" in caplog.text) is enabled
    assert ("Understood." in caplog.text) is enabled
    assert key not in caplog.text
    if enabled:
        for turn in bridge.conversation.turns:
            assert f"turn_id={turn.turn_id}" in caplog.text
        assert f"session_id={bridge.conversation.session_id}" in caplog.text
    assert bridge.conversation.turns[0].text == "I own a City"
    assert bridge.conversation.turns[-1].text == "Here is " + key


@pytest.mark.asyncio
async def test_lab_final_waits_for_exact_local_boundary_and_deduplicates():
    import asyncio

    session, bridge = active_bridge()
    bridge.conversation.begin_user_activity()
    ready = [False]
    rejected = []
    bridge.user_turn_activity_for_input = lambda identity: (
        1 if identity == "bound" else None
    )
    bridge.lab_input_ready = lambda identity: ready[0]
    bridge.lab_input_waiting = lambda identity: not ready[0]
    bridge.lab_input_grace = 0.2
    bridge.lab_input_rejected = lambda: rejected.append(True)
    event = UserInputTranscribedEvent(
        transcript="A complete question", is_final=True, item_id="bound"
    )
    session.emit("user_input_transcribed", event)
    session.emit("user_input_transcribed", event)
    assert not bridge.conversation.turns
    assert bridge.has_deferred_lab_input("bound")
    ready[0] = True
    bridge.flush_lab_input()
    session.emit(
        "conversation_item_added",
        ConversationItemAddedEvent(
            item=message("bound", "user", "A complete question")
        ),
    )
    await asyncio.sleep(0)
    assert len(bridge.conversation.turns) == 1
    assert not rejected and not bridge.has_deferred_lab_input("bound")


@pytest.mark.asyncio
async def test_lab_deferred_final_times_out_without_accepting_or_borrowing_audio():
    import asyncio

    session, bridge = active_bridge()
    bridge.conversation.begin_user_activity()
    rejected = asyncio.Event()
    bridge.user_turn_activity_for_input = lambda identity: (
        1 if identity == "bound" else None
    )
    bridge.lab_input_ready = lambda identity: False
    bridge.lab_input_waiting = lambda identity: True
    bridge.lab_input_grace = 0.01
    bridge.lab_input_rejected = rejected.set
    session.emit(
        "user_input_transcribed",
        UserInputTranscribedEvent(
            transcript="A complete question", is_final=True, item_id="bound"
        ),
    )
    await asyncio.wait_for(rejected.wait(), 1)
    assert not bridge.conversation.turns
    assert not bridge.has_deferred_lab_input("bound")
