"""LiveKit/provider integration boundary for the Step-1 voice session."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as google_types
from livekit.agents import (
    DEFAULT_API_CONNECT_OPTIONS,
    AgentSession,
    CloseEvent,
    CloseReason,
    ConversationItemAddedEvent,
    ErrorEvent,
    TurnHandlingOptions,
    UserInputTranscribedEvent,
    inference,
)
from livekit.agents.llm import ChatMessage
from livekit.plugins import google, openai
from livekit.plugins.google.realtime import realtime_api as google_realtime_api
from openai.types.beta.realtime.session import TurnDetection
from openai.types.realtime import RealtimeTruncationRetentionRatio
from openai.types.realtime.realtime_truncation_retention_ratio import TokenLimits

from jarvis.ai_provider import (
    gemini_credential_ref,
    require_provider_api_key,
    resolve_target_api_key,
)
from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationRole, ConversationSession, ConversationTurn
from jarvis.memory.learning_diagnostics import content_for_log
from jarvis.memory.live_context import LiveContext
from jarvis.voice.agent import build_instructions
from jarvis.voice.voice_output_safety import (
    note_generation_instructions,
    sanitize_assistant_transcript,
)

LOGGER = logging.getLogger(__name__)

_RESPONSE_HANDLE_LIMIT = 64

AcceptedTurnObserver = Callable[[ConversationTurn], None]
ConversationCloseObserver = Callable[[], None]

_OPENAI_REALTIME_POST_INSTRUCTION_TOKEN_LIMIT = 12_000
_OPENAI_REALTIME_RETENTION_RATIO = 0.75


class GeminiLiveProbeError(RuntimeError):
    """Provider-adapter failure while validating a Gemini Live model."""


async def probe_gemini_live_model(
    api_key: str,
    model: str,
    timeout_seconds: float,
) -> None:
    """Require a candidate model to complete a real Gemini Live setup handshake."""

    async def connect_once() -> None:
        client = genai.Client(api_key=api_key)
        try:
            async with client.aio.live.connect(
                model=model,
                config={"response_modalities": ["AUDIO"]},
            ):
                return
        except (genai_errors.APIError, OSError, RuntimeError, ValueError) as exc:
            raise GeminiLiveProbeError(type(exc).__name__) from exc
        finally:
            await client.aio.aclose()

    try:
        await asyncio.wait_for(connect_once(), timeout=timeout_seconds)
    except TimeoutError as exc:
        raise GeminiLiveProbeError("timeout") from exc


def _create_realtime_model(config: JarvisConfig, *, target=None, transport_state=None):
    automatic_paid = False
    if target is not None and target.credential_ref == gemini_credential_ref("paid"):
        from jarvis.voice.gemini_automatic_fallback import AutomaticLiveAdmission

        admission = getattr(transport_state, "automatic_admission", None)
        if type(admission) is AutomaticLiveAdmission:
            if (
                config.gemini_fallback.budget_enforced
                or not config.gemini_fallback.enabled
                or not transport_state.current
                or transport_state.budget is not None
                or target.provider_id != config.ai_provider
                or target.model_id != config.gemini_realtime_model
                or target.model_id != admission.model_id
            ):
                raise ValueError("Automatic Paid Live target/configuration mismatch")
            admission.validate_target(target)
            automatic_paid = True
    if (
        target is not None
        and target.credential_ref == gemini_credential_ref("paid")
        and not automatic_paid
    ):
        from jarvis.model_routing.budget import PaidBudgetDenied
        from jarvis.voice.gemini_live_budget import ControlledLiveAdmission
        from jarvis.voice.gemini_live_model import ControlledGeminiLiveModel
        from jarvis.voice.gemini_transport import GuardedGeminiRealtimeModel

        admission = getattr(transport_state, "controlled_admission", None)
        if (
            not isinstance(admission, ControlledLiveAdmission)
            or not transport_state.current
            or target.provider_id != "gemini"
            or config.ai_provider != "gemini"
            or target.model_id != config.gemini_realtime_model
            or target.model_id != admission.model_id
            or transport_state.budget is not None
        ):
            raise PaidBudgetDenied(
                "Paid Live requires current qualified controlled admission"
            )
        # Resolving the exact target key and constructing the public client are
        # delayed until the transport has its durable shared-governor hold.
        model = ControlledGeminiLiveModel(
            target=target,
            voice=config.gemini_realtime_voice,
            state=transport_state,
            admission=admission,
            client_factory=lambda: genai.Client(
                api_key=resolve_target_api_key(target),
                http_options=gemini_http_options(),
            ),
        )
        return GuardedGeminiRealtimeModel(model, transport_state)
    if target is not None and target.provider_id != config.ai_provider:
        raise ValueError("Realtime target provider must match configured provider")
    api_key = (
        require_provider_api_key(config.ai_provider, purpose="realtime voice")
        if target is None
        else resolve_target_api_key(target)
    )
    if config.ai_provider == "gemini":
        # Gemini 3.8 Live permanently enables proactive audio. Keep provider-native
        # activity/turn completion and explicit start-of-activity barge-in. The
        # JARVIS wake boundary removes already-consumed wake audio before this model
        # sees the conversation stream; Gemini then owns normal conversational VAD.
        options = {}
        if transport_state is not None:
            from livekit.agents import APIConnectOptions

            options["conn_options"] = APIConnectOptions(max_retry=0)
            # A fresh model starts with no resumption handle from another project.
            options["session_resumption"] = google_types.SessionResumptionConfig()
        from jarvis.computer.hcu_engine import engine_selected

        if engine_selected():
            # Desktop control may show the model pictures of a window; without
            # compression a Live session with images ends after about 2 minutes.
            options["context_window_compression"] = (
                google_types.ContextWindowCompressionConfig(
                    sliding_window=google_types.SlidingWindow()
                )
            )
        options["http_options"] = gemini_http_options(
            options.get("conn_options", DEFAULT_API_CONNECT_OPTIONS).timeout
        )
        # Model-initiated generations must not cancel executing tools
        # (livekit/agents#8003); see JarvisGeminiRealtimeSession below.
        model = realtime_model_class(google.realtime.RealtimeModel)(
            model=config.gemini_realtime_model if target is None else target.model_id,
            voice=config.gemini_realtime_voice,
            api_key=api_key,
            instructions=build_instructions(
                default_media_target=config.default_media_target
            ),
            input_audio_transcription=(
                google_types.AudioTranscriptionConfig(language_codes=languages)
                if (languages := spoken_languages())
                else {}
            ),
            output_audio_transcription={},
            **options,
            realtime_input_config=google_types.RealtimeInputConfig(
                automatic_activity_detection=google_types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=(
                        google_types.StartSensitivity.START_SENSITIVITY_LOW
                    ),
                    end_of_speech_sensitivity=(
                        google_types.EndSensitivity.END_SENSITIVITY_LOW
                    ),
                    prefix_padding_ms=300,
                    silence_duration_ms=realtime_silence_duration_ms(),
                ),
                activity_handling=(
                    google_types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS
                ),
            ),
        )
        if transport_state is not None:
            from jarvis.voice.gemini_transport import GuardedGeminiRealtimeModel

            return GuardedGeminiRealtimeModel(model, transport_state)
        return model

    return openai.realtime.RealtimeModel(
        model=config.realtime_model,
        voice=config.realtime_voice,
        api_key=api_key,
        input_audio_noise_reduction="far_field",
        truncation=RealtimeTruncationRetentionRatio(
            type="retention_ratio",
            retention_ratio=_OPENAI_REALTIME_RETENTION_RATIO,
            token_limits=TokenLimits(
                post_instructions=_OPENAI_REALTIME_POST_INSTRUCTION_TOKEN_LIMIT
            ),
        ),
        turn_detection=TurnDetection(
            type="server_vad",
            threshold=0.8,
            prefix_padding_ms=300,
            silence_duration_ms=500,
            create_response=True,
            interrupt_response=True,
        ),
    )


LANGUAGES_ENV = "JARVIS_VOICE_LANGUAGES"


def spoken_languages() -> list[str]:
    """Languages the owner speaks, e.g. ``en-IN,hi-IN``; empty: detect per turn.

    Opt-in: Google documents the hint for its live transcription model, not for
    the conversational Live model, so the default request is unchanged. Without
    it a short "yes" came back as "Ouais" (owner PC, 26 Dec 2026).
    """

    codes = [c.strip() for c in os.environ.get(LANGUAGES_ENV, "").split(",")]
    codes = [c for c in codes if c]
    if len(codes) > 5 or any(
        not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", c) for c in codes
    ):
        raise ValueError(f"{LANGUAGES_ENV} must list language codes such as en-IN")
    return codes


ENDPOINT_SILENCE_ENV = "JARVIS_GEMINI_SILENCE_MS"
DEFAULT_ENDPOINT_SILENCE_MS = 800


def realtime_silence_duration_ms() -> int:
    """Gemini end-of-speech silence; default unchanged (800 ms).

    ``JARVIS_GEMINI_SILENCE_MS`` exists only for the acceptance A/B of shorter
    endpointing against Hindi/Hinglish mid-sentence pauses (bounded 400-1200 ms).
    """

    raw = os.environ.get(ENDPOINT_SILENCE_ENV, "").strip()
    if not raw:
        return DEFAULT_ENDPOINT_SILENCE_MS
    value = int(raw)
    if not 400 <= value <= 1200:
        raise ValueError("Gemini endpoint silence must be between 400 and 1200 ms")
    return value


def require_blocking_realtime_tools(llm) -> None:
    """Make a realtime model wait for tool results before continuing a turn.

    LiveKit declares Gemini 3.8 Live tools NON_BLOCKING by default, so the
    model may keep speaking, or answer, before a tool result arrives. Only the
    isolated project voice lab calls this (via VoiceProjectMemory); normal
    voice keeps its existing behaviour. Fails closed for a model that cannot
    be configured, rather than silently staying non-blocking.
    """
    update = getattr(llm, "update_options", None)
    if not callable(update):
        raise TypeError("project voice memory requires a blocking-tool model")
    update(tool_behavior=google_types.Behavior.BLOCKING)


def _note_instructions_sent(session) -> None:
    """Every generate_reply instruction Jarvis sends on this session is noted,
    so an echo of it in the generation's transcript is recognised as Jarvis's
    own text, never as something said to the owner."""
    original = getattr(session, "generate_reply", None)
    if not callable(original) or getattr(original, "_jarvis_notes_instructions", False):
        return

    def generate_reply(*args, **kwargs):
        instructions = kwargs.get("instructions")
        if isinstance(instructions, str) or instructions is not None:
            note_generation_instructions(str(instructions))
        return original(*args, **kwargs)

    generate_reply._jarvis_notes_instructions = True
    try:
        session.generate_reply = generate_reply
    except (AttributeError, TypeError):
        LOGGER.debug("Session generate_reply cannot be observed")


class LiveKitConversationBridge:
    """Translate final LiveKit USER transcripts and committed items into JARVIS turns."""

    def __init__(
        self,
        session: AgentSession,
        conversation: ConversationSession,
        live_context: LiveContext,
        *,
        show_transcript: bool,
    ) -> None:
        self.livekit_session = session
        self.conversation = conversation
        self.live_context = live_context
        self._show_transcript = show_transcript
        self.transport_epoch = 0
        self._transport_paused = False
        self._handoff_error_handler = None
        self._seen_item_ids: set[str] = set()
        self._transcript_committed_user_turn_ids: set[str] = set()
        self._accepted_turn_observers: list[AcceptedTurnObserver] = []
        self._close_observers: list[ConversationCloseObserver] = []
        # Bounded view of recent response handles, used only to map a tool call
        # back to the response that issued it. Handles hold their own items.
        self._response_handles: OrderedDict[str, Any] = OrderedDict()
        self._explicit_causes: dict[str, int] = {}
        # >0 while Jarvis itself requests a system utterance (speech_created is
        # emitted synchronously inside generate_reply).
        self._system_replies = 0
        # Owner run 20 Dec: a stale tool result sent SILENT while Gemini was
        # still holding the owner's newer utterance left that utterance
        # unanswered. Any generation or tool execution after the silencing
        # counts as an answer; otherwise one explicit reply is requested.
        self.unanswered_reply_after = 2.5
        self._reply_activity = 0
        self._unanswered_task: asyncio.Task | None = None
        session.on("user_input_transcribed", self._on_user_input_transcribed)
        session.on("conversation_item_added", self._on_conversation_item_added)
        session.on("speech_created", self._on_speech_created)
        session.on("function_tools_executed", self._on_function_tools_executed)
        session.on("agent_state_changed", self._on_agent_state_changed)
        session.on("error", self._on_error)
        session.on("close", self._on_close)
        _note_instructions_sent(session)

    def _on_speech_created(self, event) -> None:
        self._reply_activity += 1
        # ``say`` (scripted/system audio) never acquires request authority, and
        # nothing created while the transport is being replaced is bound.
        if self._transport_paused or getattr(event, "source", None) != "generate_reply":
            return
        handle = event.speech_handle
        speech_id = getattr(handle, "id", None)
        if not isinstance(speech_id, str):
            return
        self._response_handles[speech_id] = handle
        while len(self._response_handles) > _RESPONSE_HANDLE_LIMIT:
            self._response_handles.popitem(last=False)
        # Provider-initiated handles may be continuations of earlier tool
        # results; Jarvis's own generate_reply requests receive whichever
        # generation the plugin gets next. Both are bound by the conversation's
        # outstanding-cause rule, never by arrival order.
        # Only an event that says it was requested through generate_reply is an
        # explicit reply; anything else is treated as provider-initiated.
        explicit = getattr(event, "user_initiated", False) is True
        if explicit and self._system_replies > 0:
            self.conversation.bind_system_reply(speech_id)
            return
        cause_id = self.conversation.bind_response_request(
            speech_id, provider_initiated=not explicit, explicit_reply=explicit
        )
        if cause_id is not None:
            self._explicit_causes[speech_id] = cause_id
            while len(self._explicit_causes) > _RESPONSE_HANDLE_LIMIT:
                # Forgetting the handle only loses an early retirement; the
                # conversation still holds the cause (fails closed).
                self._explicit_causes.pop(next(iter(self._explicit_causes)))
            add_done_callback = getattr(handle, "add_done_callback", None)
            if callable(add_done_callback):
                add_done_callback(self._explicit_reply_done)

    @contextlib.contextmanager
    def system_reply(self):
        """Mark the generate_reply issued inside as a system utterance."""

        self._system_replies += 1
        try:
            yield
        finally:
            self._system_replies -= 1

    def _explicit_reply_received(self, speech_id: str) -> None:
        cause_id = self._explicit_causes.pop(speech_id, None)
        if cause_id is not None:
            self.conversation.retire_cause(cause_id)

    def _explicit_reply_done(self, handle) -> None:
        # Completed without error and uninterrupted: it received and finished
        # its generation. Otherwise a generation may still be on its way.
        speech_id = getattr(handle, "id", None)
        exception = getattr(handle, "exception", lambda: None)()
        if exception is None and getattr(handle, "interrupted", True) is False:
            self._explicit_reply_received(speech_id)

    def _on_agent_state_changed(self, event) -> None:
        # Audio of an explicit reply is playing: it has its generation.
        if getattr(event, "new_state", None) != "speaking":
            return
        current = getattr(self.livekit_session, "current_speech", None)
        speech_id = getattr(current, "id", None)
        if isinstance(speech_id, str):
            self._explicit_reply_received(speech_id)

    def _origin_speech_id(self, call_id: str) -> str | None:
        for speech_id, handle in reversed(self._response_handles.items()):
            for item in getattr(handle, "chat_items", ()):
                if (
                    getattr(item, "type", None) == "function_call"
                    and getattr(item, "call_id", None) == call_id
                ):
                    return speech_id
        return None

    def _realtime_model(self):
        try:
            agent = self.livekit_session.current_agent
        except (AttributeError, RuntimeError):
            agent = None
        return getattr(agent, "llm", None) or getattr(self.livekit_session, "llm", None)

    def _realtime_session(self):
        try:
            return self.livekit_session.current_agent.realtime_llm_session
        except (AttributeError, RuntimeError):
            return None

    def _tool_options(self):
        """Plugin options, through Jarvis's model wrappers (bounded depth)."""
        model = self._realtime_model()
        options = getattr(model, "_opts", None)
        for _ in range(4):  # Jarvis wraps the plugin model (GuardedGeminiRealtimeModel)
            if options is not None:
                break
            model = getattr(model, "inner", None)
            options = getattr(model, "_opts", None)
        return options

    def _results_sent_silent_when_unreplied(self) -> bool:
        """Gemini receives no-reply results as SILENT (documented: no generation).

        Mirrors the installed plugin: SILENT is used only for NON_BLOCKING tools
        outside Vertex AI; BLOCKING results are always answered.
        """
        options = self._tool_options()
        behavior = getattr(options, "tool_behavior", None)
        behavior = str(getattr(behavior, "value", behavior)).upper()
        return (
            options is not None
            and getattr(options, "vertexai", True) is False
            and behavior == "NON_BLOCKING"
        )

    def _provider_continues(self, event) -> bool:
        """Whether the provider will generate a new response for these results.

        LiveKit reuses the original handle when it requests the tool reply
        itself (no automatic reply generation), so identity is already exact.
        Gemini answers every BLOCKING result, and NON_BLOCKING results unless
        they asked for no reply (sent SILENT). Unknown configuration: assume it
        continues, which only withholds authority.
        """
        capabilities = getattr(self._realtime_model(), "capabilities", None)
        if getattr(capabilities, "auto_tool_reply_generation", True) is False:
            return False
        if getattr(event, "has_tool_reply", True):
            return True
        return not self._results_sent_silent_when_unreplied()

    def _results_not_yet_sent(self, outputs) -> bool:
        """True only when the provider demonstrably has not received them.

        The plugin reads ``reply_required`` and adopts the items into the
        session's chat context in one synchronous step when it sends them, so
        their absence from that context means a change now still applies.
        Unknown session state counts as sent.
        """
        rt_session = self._realtime_session()
        if rt_session is None:
            return False
        try:
            items = rt_session.chat_ctx.items
        except Exception:  # noqa: BLE001 - unknown provider state counts as sent
            return False
        ids = {getattr(item, "id", None) for item in items}
        return not any(getattr(output, "id", None) in ids for output in outputs)

    def _on_function_tools_executed(self, event) -> None:
        self._reply_activity += 1
        if self._transport_paused:
            return
        calls = tuple(getattr(event, "function_calls", ()) or ())
        if not calls:
            return
        origins = tuple(
            self._origin_speech_id(call_id)
            if isinstance(call_id := getattr(call, "call_id", None), str)
            else None
            for call in calls
        )
        for origin in origins:
            if origin is not None:
                # An explicit reply that issued tool calls has its generation.
                self._explicit_reply_received(origin)
        if not self._provider_continues(event):
            return
        outputs = tuple(getattr(event, "function_call_outputs", ()) or ())

        def silence() -> bool:
            if not (
                self._results_sent_silent_when_unreplied()
                and self._results_not_yet_sent(outputs)
            ):
                return False
            for output in outputs:
                output.reply_required = False
            LOGGER.info(
                "Stale tool results will be sent SILENT | calls=%s", len(outputs)
            )
            self._watch_unanswered_turn()
            return True

        self.conversation.note_tool_results(origins, silence=silence)

    def _latest_user_turn_id(self) -> str | None:
        turns = self.conversation.turns
        if not turns or turns[-1].role is not ConversationRole.USER:
            return None
        return turns[-1].turn_id

    def _watch_unanswered_turn(self) -> None:
        """Ask for one reply if the owner's newest turn gets none at all."""

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._unanswered_task is not None and not self._unanswered_task.done():
            self._unanswered_task.cancel()
        self._unanswered_task = loop.create_task(
            self._answer_if_unanswered(self._reply_activity),
            name="jarvis-unanswered-turn",
        )

    async def _answer_if_unanswered(self, baseline: int) -> None:
        from jarvis.conversation import ConversationStatus

        await asyncio.sleep(self.unanswered_reply_after)
        turn_id = self._latest_user_turn_id()
        if (
            turn_id is None
            or self._transport_paused
            or self._reply_activity != baseline
            or self.conversation.status is not ConversationStatus.ACTIVE
            or self.conversation.contested
        ):
            return
        LOGGER.info(
            "Owner turn unanswered after stale results were silenced; requesting a reply"
        )
        try:
            self.livekit_session.generate_reply()
        except Exception:
            LOGGER.exception("Could not request a reply for the unanswered turn")

    def project_accepted_context(self):
        from livekit.agents import ChatContext

        context = ChatContext.empty()
        for turn in self.live_context.recent_turns:
            if turn.role not in {ConversationRole.USER, ConversationRole.ASSISTANT}:
                continue
            item_id = f"jarvis:{turn.turn_id}"
            context.items.append(
                ChatMessage(
                    id=item_id,
                    role=turn.role.value,
                    content=[turn.text],
                    interrupted=turn.interrupted,
                )
            )
            self._seen_item_ids.add(item_id)
        return context

    def register_restored_context(self, context):
        if any(not isinstance(item, ChatMessage) for item in context.items):
            raise ValueError("Only inert accepted context may be restored")
        self._seen_item_ids.update(item.id for item in context.items)

    def begin_transport_handoff(self):
        from jarvis.conversation import ConversationStatus

        if self.conversation.status is not ConversationStatus.ACTIVE:
            raise RuntimeError("Canonical conversation is no longer active")
        self.transport_epoch += 1
        self.conversation.invalidate_response_requests()
        self._explicit_causes.clear()
        recovery = getattr(self, "silent_audio_recovery", None)
        if recovery is not None:
            recovery.invalidate()
        self._transport_paused = True
        return self.transport_epoch

    def finish_transport_handoff(self, epoch):
        from jarvis.conversation import ConversationStatus

        if (
            epoch != self.transport_epoch
            or self.conversation.status is not ConversationStatus.ACTIVE
        ):
            raise RuntimeError("Obsolete transport handoff")
        self._transport_paused = False

    def bind_transport_error_handler(self, handler):
        self._handoff_error_handler = handler

    def add_accepted_turn_observer(self, observer: AcceptedTurnObserver) -> None:
        if not callable(observer):
            raise TypeError("accepted-turn observer must be callable")
        self._accepted_turn_observers.append(observer)

    def add_close_observer(self, observer: ConversationCloseObserver) -> None:
        if not callable(observer):
            raise TypeError("close observer must be callable")
        self._close_observers.append(observer)

    def _notify_accepted_turn(self, turn: ConversationTurn) -> None:
        for observer in tuple(self._accepted_turn_observers):
            try:
                observer(turn)
            except Exception:
                LOGGER.exception(
                    "Accepted-turn observer failed; canonical conversation is unaffected"
                )

    def _notify_close(self) -> None:
        for observer in tuple(self._close_observers):
            try:
                observer()
            except Exception:
                LOGGER.exception(
                    "Conversation-close observer failed; session shutdown is unaffected"
                )

    @staticmethod
    def _normalized_item_id(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip()
        return normalized or None

    def _accept_canonical_turn(
        self,
        role: ConversationRole,
        text: str,
        *,
        interrupted: bool = False,
        external_item_id: str | None = None,
    ) -> ConversationTurn:
        turn = self.conversation.accept_turn(
            role,
            text,
            interrupted=interrupted,
            external_item_id=external_item_id,
        )
        if not self.live_context.observe_turn(turn):
            raise RuntimeError(
                "canonical accepted turn was already present in LiveContext"
            )
        if external_item_id is not None:
            self._seen_item_ids.add(external_item_id)
        if self._show_transcript:
            suffix = " [interrupted]" if turn.interrupted else ""
            LOGGER.info(
                "%s: %s%s | turn_id=%s | session_id=%s",
                turn.role.value,
                json.dumps(content_for_log(turn.text), ensure_ascii=False),
                suffix,
                turn.turn_id,
                self.conversation.session_id,
            )
        self._notify_accepted_turn(turn)
        return turn

    def _current_generation_user_turn(
        self, text: str, item_id: str | None
    ) -> ConversationTurn | None:
        generation = self.conversation.user_utterance_generation
        if generation <= 0:
            return None
        return next(
            (
                turn
                for turn in reversed(self.conversation.turns)
                if turn.role is ConversationRole.USER
                and turn.user_utterance_generation == generation
                and turn.text == text
                and (
                    turn.external_item_id == item_id
                    if turn.external_item_id is not None and item_id is not None
                    else turn.user_activity_epoch
                    == (self.conversation.user_activity_epoch or None)
                )
            ),
            None,
        )

    def _consume_transcript_committed_turn(
        self, text: str, item_id: str | None
    ) -> bool:
        for turn in reversed(self.conversation.turns):
            if turn.turn_id not in self._transcript_committed_user_turn_ids:
                continue
            if turn.text != text:
                continue
            if (
                turn.external_item_id is not None
                and item_id is not None
                and turn.external_item_id != item_id
            ):
                continue
            if (
                turn.external_item_id is None or item_id is None
            ) and turn.user_activity_epoch != (
                self.conversation.user_activity_epoch or None
            ):
                continue
            self._transcript_committed_user_turn_ids.remove(turn.turn_id)
            return True
        return False

    def _confirm_seen_item(self, item_id: str) -> None:
        for turn in reversed(self.conversation.turns):
            if turn.external_item_id != item_id:
                continue
            self._transcript_committed_user_turn_ids.discard(turn.turn_id)
            break

    def _on_user_input_transcribed(self, event: UserInputTranscribedEvent) -> None:
        if self._transport_paused:
            return
        if not event.is_final:
            return

        text = event.transcript.strip()
        if not text:
            return

        item_id = self._normalized_item_id(getattr(event, "item_id", None))
        if item_id is not None and item_id in self._seen_item_ids:
            return
        if self._current_generation_user_turn(text, item_id) is not None:
            if item_id is not None:
                self._seen_item_ids.add(item_id)
            return

        turn = self._accept_canonical_turn(
            ConversationRole.USER,
            text,
            external_item_id=item_id,
        )
        self._transcript_committed_user_turn_ids.add(turn.turn_id)
        LOGGER.debug(
            "Committed canonical USER turn from final transcript | generation=%s | "
            "activity_epoch=%s | item_id=%s",
            turn.user_utterance_generation,
            turn.user_activity_epoch,
            item_id or "unavailable",
        )

    def _on_conversation_item_added(self, event: ConversationItemAddedEvent) -> None:
        if self._transport_paused:
            return
        item = event.item
        if not isinstance(item, ChatMessage):
            return
        item_id = self._normalized_item_id(item.id)
        if item_id is not None and item_id in self._seen_item_ids:
            self._confirm_seen_item(item_id)
            return
        try:
            role = ConversationRole(item.role)
        except ValueError:
            return
        text = item.text_content.strip()
        if not text:
            return

        if role is ConversationRole.USER and self._consume_transcript_committed_turn(
            text, item_id
        ):
            if item_id is not None:
                self._seen_item_ids.add(item_id)
            return

        if role is ConversationRole.ASSISTANT:
            spoken, reason = sanitize_assistant_transcript(text)
            if reason is not None:
                # Gemini transcribed Jarvis's own instructions as part of its
                # turn (they reach it as model-role text), or produced internal
                # reasoning. None of it was meant for the owner: it never
                # becomes conversation, a log line or saved history.
                LOGGER.warning(
                    "Assistant transcript contained internal text; %s | "
                    "reason=%s | kept_chars=%s",
                    "removed" if spoken else "turn dropped",
                    reason,
                    len(spoken),
                )
            if not spoken:
                if item_id is not None:
                    self._seen_item_ids.add(item_id)
                return
            text = spoken
        interrupted = bool(item.interrupted and role is ConversationRole.ASSISTANT)
        self._accept_canonical_turn(
            role,
            text,
            interrupted=interrupted,
            external_item_id=item_id,
        )

    def _on_error(self, event: ErrorEvent) -> None:
        if self._handoff_error_handler is not None and self._handoff_error_handler(
            event
        ):
            return
        summary = getattr(event.error, "label", type(event.error).__name__)
        if getattr(event.error, "recoverable", False):
            LOGGER.warning("Recoverable voice-session error: %s", summary)
            return
        LOGGER.error("Voice session failed: %s", summary)
        self.conversation.fail()

    def _on_close(self, event: CloseEvent) -> None:
        if self._unanswered_task is not None:
            self._unanswered_task.cancel()
        if event.error is not None or event.reason is CloseReason.ERROR:
            self.conversation.fail()
        else:
            self.conversation.close()
        self.live_context.clear()
        self._notify_close()


def create_user_activity_vad():
    """Reject brief speech-like bursts before they advance request authority."""
    return inference.VAD(
        model="silero",
        min_speech_duration=0.25,
        prefix_padding_duration=0.5,
    )


def create_voice_session(
    config: JarvisConfig,
    *,
    routing_runtime=None,
) -> tuple[AgentSession, LiveKitConversationBridge]:
    conversation = ConversationSession()
    live_context = LiveContext(max_recent_turns=config.live_context_recent_turns)
    transport_state = None
    if (
        config.ai_provider == "gemini"
        and routing_runtime is not None
        and routing_runtime.config.enabled
        # Paid Hands planning (scope "hands") never changes the Live session.
        and routing_runtime.config.paid_scope == "all"
    ):
        from jarvis.voice.gemini_transport import (
            GeminiTransportState,
        )

        transport_state = GeminiTransportState(epoch=0, current_epoch=lambda: 0)
    model = (
        _create_realtime_model(config)
        if transport_state is None
        else _create_realtime_model(config, transport_state=transport_state)
    )
    # Explicit local VAD keeps physical user activity separate from provider-generated
    # speech events in every mode. Provider-native detection still owns turn completion.
    livekit_session = AgentSession(
        llm=model,
        vad=create_user_activity_vad(),
        turn_handling=TurnHandlingOptions(
            turn_detection=None,
            # resume_false_interruption needs an output that can pause; the
            # MediaDevices renderer cannot, so LiveKit ignored it with a warning
            # on every session start. Disabled explicitly (same behaviour).
            interruption={"enabled": True, "resume_false_interruption": False},
            preemptive_generation={"enabled": False},
        ),
    )
    from jarvis.voice import reply_diagnostics

    if reply_diagnostics.enabled():
        # Opt-in investigation of the reply/turn_complete stall: IDs and
        # timestamps only, never conversation text, audio or memory.
        reply_diagnostics.ReplyDiagnostics().attach(livekit_session)
    bridge = LiveKitConversationBridge(
        livekit_session,
        conversation,
        live_context,
        show_transcript=config.show_transcript,
    )
    if transport_state is not None:
        from jarvis.voice.gemini_handoff import GeminiLiveHandoff
        from jarvis.voice.gemini_live_budget import ControlledLiveAdmission
        from jarvis.voice.gemini_live_contract import (
            LiveContractUnavailable,
            reviewed_live_contract,
        )

        transport_state.current_epoch = lambda: bridge.transport_epoch
        handoff = GeminiLiveHandoff(
            config=config,
            routing_runtime=routing_runtime,
            session=livekit_session,
            bridge=bridge,
            current_model=model,
            guard=lambda: False,
        )
        try:
            if not routing_runtime.config.budget_enforced:
                from jarvis.voice.gemini_automatic_fallback import (
                    AutomaticLiveAdmission,
                )

                handoff.paid_admission = AutomaticLiveAdmission(
                    routing_runtime,
                    model_id=config.gemini_realtime_model,
                    authorize=handoff._authorized,
                )
            elif routing_runtime.config.live_policy_mode == "operational_v1":
                from jarvis.voice.gemini_operational_budget import (
                    build_operational_live_admission,
                )

                handoff.paid_admission = build_operational_live_admission(
                    routing_runtime,
                    session_id=conversation.session_id,
                    authorize=handoff._authorized,
                )
            else:
                contract = reviewed_live_contract(config.gemini_realtime_model)
                handoff.paid_admission = ControlledLiveAdmission(
                    routing_runtime,
                    session_id=conversation.session_id,
                    authorize=handoff._authorized,
                    contract=contract,
                )
        except (LiveContractUnavailable, RuntimeError, ValueError):
            # Public protocol support is not a reviewed production billing bound.
            # No fabricated auxiliary envelope or test fixture enters production.
            handoff.last_reason = "paid_live_billing_contract_unqualified"
        bridge.gemini_handoff = handoff
        diagnostic_plan = getattr(routing_runtime, "live_diagnostic_plan", None)
        if diagnostic_plan is not None:
            from jarvis.voice.gemini_live_diagnostics import (
                configure_handoff_diagnostics,
            )

            configure_handoff_diagnostics(handoff, diagnostic_plan)
        bridge.add_close_observer(handoff.close)
    return livekit_session, bridge


# ---- Model-initiated Gemini generations are not user barge-ins ---------------
# Gemini Live generations started by the model are not user barge-ins.
#
# livekit-plugins-google 1.8.3 (``RealtimeSession._start_new_generation``) emits a
# synthetic ``input_speech_started`` whenever the server starts a generation that
# ``generate_reply`` did not request, "to interrupt the previous audio playout".
# The plugin ends a generation as soon as the model calls a tool, so any later model
# output (speech, a transcript, another tool call) arrives as such a generation.
# ``AgentActivity`` treats the synthetic event as user speech and calls
# ``interrupt()``, which also interrupts *background* speeches, i.e. handles whose
# tools are still executing. The executing tool's handle is marked interrupted,
# its result is never returned to Gemini, and JARVIS's request lease (which
# requires a non-interrupted handle) reports the current request as superseded.
#
# Physical evidence (7bcfc770, 15 Dec 2026): a model reply started while the
# current Hands request was planning, ``clear_buffer`` ran with no user speech,
# and the request was "superseded during orchestration". Reproduced with the real
# ``AgentSession`` and the real plugin session (tests/test_gemini_generation.py).
# Upstream: livekit/agents#8003 (open; "a model-initiated generation is not a user
# barge-in"), #8925, PR #8265 (open; skips the event for tool continuations).
#
# This correction keeps every *user* signal:
# * a server ``interrupted`` (Gemini's own VAD heard the user) still emits it;
# * a generation the server starts for new user input transcription still emits it;
# * ``generate_reply`` generations are unchanged (the plugin never emits there);
# * JARVIS's local activity epoch and local barge-in are untouched.
# Only a generation triggered by model output or a tool call skips the synthetic
# event, so its speech is queued behind the current one instead of cancelling it.

# The override relies on these private plugin members; the version is pinned in
# pyproject.toml and asserted by the regression test.
VALIDATED_PLUGIN_VERSION = "1.8.3"


def _user_input_evidence(response: google_types.LiveServerMessage) -> bool:
    """True when the message that starts a generation carries only user input."""

    if response.tool_call:
        return False
    content = response.server_content
    if content is None:
        return False
    if content.model_turn:
        return False
    if content.output_transcription and content.output_transcription.text:
        return False
    return bool(content.input_transcription and content.input_transcription.text)


class JarvisGeminiRealtimeSession(google_realtime_api.RealtimeSession):
    _jarvis_generation_from_user_input = False

    def _is_new_generation(self, resp: google_types.LiveServerMessage) -> bool:
        new = super()._is_new_generation(resp)
        if new:
            self._jarvis_generation_from_user_input = _user_input_evidence(resp)
        return new

    def _start_new_generation(self) -> None:
        requested = (
            self._pending_generation_fut is not None
            and not self._pending_generation_fut.done()
        )
        if requested or self._jarvis_generation_from_user_input:
            super()._start_new_generation()
            return
        # Shadow the bound method for this one call only: the plugin's only call
        # inside _start_new_generation is the synthetic barge-in.
        self._handle_input_speech_started = _no_barge_in  # type: ignore[method-assign]
        try:
            super()._start_new_generation()
        finally:
            del self._handle_input_speech_started
        LOGGER.info(
            "Model-initiated Gemini generation queued without a synthetic barge-in"
        )


def _no_barge_in() -> None:
    return None


def gemini_http_options(timeout_s: float = DEFAULT_API_CONNECT_OPTIONS.timeout):
    """HTTP options carrying the shared TLS context (jarvis.voice.gemini_tls),
    with the plugin's own default timeout.

    google-genai builds up to three contexts per client: httpx reads
    ``verify``; aiohttp and the Live websocket read ``ssl`` from the async
    arguments. Each library keeps only the keys it accepts."""
    from jarvis.voice.gemini_tls import shared_ssl_context

    context = shared_ssl_context()
    return google_types.HttpOptions(
        timeout=int(timeout_s * 1000),
        client_args={"verify": context},
        async_client_args={"verify": context, "ssl": context},
    )


def gemini_http_client(api_key: str):
    return genai.Client(api_key=api_key, http_options=gemini_http_options())


_READ_ALOUD = (
    "You are the voice of JARVIS, a calm and friendly assistant. Every message "
    "is one sentence to read aloud. Read it aloud word for word, naturally, in "
    "its own language. Never answer it, comment on it or add a word."
)
_RECORD_CONNECT_SECONDS = 5.0
_RECORD_SENTENCE_SECONDS = 6.0  # and more for each word: about real time
_RECORD_WORD_SECONDS = 0.6


def gemini_recorder(*, model: str, voice: str, client: Callable[[], Any]) -> Callable:
    """Record sentences with the conversation's model and voice, on a connection
    of its own without tools or microphone (see jarvis.voice.own_voice)."""

    config = google_types.LiveConnectConfig(
        response_modalities=[google_types.Modality.AUDIO],
        system_instruction=google_types.Content(
            parts=[google_types.Part(text=_READ_ALOUD)]
        ),
        speech_config=google_types.SpeechConfig(
            voice_config=google_types.VoiceConfig(
                prebuilt_voice_config=google_types.PrebuiltVoiceConfig(voice_name=voice)
            )
        ),
        output_audio_transcription=google_types.AudioTranscriptionConfig(),
    )

    async def one(session: Any, text: str) -> tuple[bytes, str]:
        await session.send_client_content(
            turns=[
                google_types.Content(
                    role="user", parts=[google_types.Part(text=f"Read aloud: {text}")]
                )
            ],
            turn_complete=True,
        )
        pcm, heard = bytearray(), []
        async for message in session.receive():
            content = message.server_content
            if content is None:
                continue
            if content.model_turn is not None:
                for part in content.model_turn.parts or ():
                    if part.inline_data is not None and part.inline_data.data:
                        pcm += part.inline_data.data
            if content.output_transcription is not None:
                heard.append(content.output_transcription.text or "")
            if content.turn_complete:
                break
        return bytes(pcm), "".join(heard)

    async def record(texts: list[str]) -> list[tuple[bytes, str] | None]:
        results: list[tuple[bytes, str] | None] = []
        connection = client().aio.live.connect(model=model, config=config)
        session = await asyncio.wait_for(
            connection.__aenter__(), _RECORD_CONNECT_SECONDS
        )
        try:
            for text in texts:
                try:
                    results.append(
                        await asyncio.wait_for(
                            one(session, text),
                            _RECORD_SENTENCE_SECONDS
                            + _RECORD_WORD_SECONDS * len(text.split()),
                        )
                    )
                except TimeoutError:
                    # A late answer would be taken for the next sentence.
                    break
        finally:
            await connection.__aexit__(None, None, None)
        return results + [None] * (len(texts) - len(results))

    return record


class JarvisGeminiRealtimeModel(google.realtime.RealtimeModel):
    def session(
        self, *, turn_detection_disabled: bool = False
    ) -> JarvisGeminiRealtimeSession:
        del turn_detection_disabled  # same as the plugin: Gemini owns turn detection
        session = JarvisGeminiRealtimeSession(self)
        self._sessions.add(session)
        return session


def realtime_model_class(current: type) -> type:
    """The corrected model unless the plugin class was replaced (test seams)."""

    if current is google_realtime_api.RealtimeModel:
        return JarvisGeminiRealtimeModel
    return current
