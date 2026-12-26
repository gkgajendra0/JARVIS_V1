"""Roomless Step-2 wake-to-conversation runtime."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from functools import partial
from pathlib import Path

from livekit.agents import (
    AgentSession,
    AgentStateChangedEvent,
    CloseEvent,
    CloseReason,
    ConversationItemAddedEvent,
    UserInputTranscribedEvent,
    UserStateChangedEvent,
)
from livekit.agents.llm import ChatMessage
from livekit.agents.voice.io import PlaybackFinishedEvent

from jarvis.config import JarvisConfig
from jarvis.conversation import (
    ConversationRole,
    ConversationSession,
    ConversationStatus,
)
from jarvis.dev_control import DevControlClient, parse_explicit_update_decision
from jarvis.identity.active_speaker import (
    ActiveSpeakerVisualBuffer,
    LrAsdActiveSpeakerProvider,
)
from jarvis.identity.owner_context import (
    OwnerContextState,
    build_default_owner_context_observer,
)
from jarvis.identity.speaker_identity import assess_speaker_segment
from jarvis.identity.speaker_turn import InMemorySpeakerTurnCapture, SpeakerTurnAudio
from jarvis.identity.speech_region import (
    LiveKitSileroSpeechRegionDetector,
    SpeechRegionDetector,
)
from jarvis.logging_config import configure_logging
from jarvis.performance import stages as perf_timing
from jarvis.sensors.gstreamer_av import (
    GStreamerPairedAVConfig,
    GStreamerPairedAVSource,
)
from jarvis.sensors.windows_discovery import discover_windows_av_sources
from jarvis.vision.service import VisionService, build_default_vision_service
from jarvis.voice.agent import JarvisVoiceAgent
from jarvis.voice.audio import LocalAudioRuntime, SessionAudioInput
from jarvis.voice.livekit_session import (
    LiveKitConversationBridge,
    create_voice_session,
)
from jarvis.voice.observed_audio import ObservedSessionAudioInput
from jarvis.voice.own_voice import OUTAGE, OwnVoice, StatusSpeech
from jarvis.voice.paired_audio import PairedAudioRuntime
from jarvis.voice.personality import WAKE_REPLIES, Personality
from jarvis.voice.scripted_speech import ScriptedSpeech
from jarvis.voice.standby_tools import StandbyAgentTools
from jarvis.voice.startup_greeting import select_startup_greeting
from jarvis.voice.vision_tools import VisionAgentTools
from jarvis.voice.voice_output_safety import register_internal_text
from jarvis.voice.wakeword import LiveKitWakeDetector, load_livekit_predictor

LOGGER = logging.getLogger(__name__)

SessionFactory = Callable[
    [JarvisConfig], tuple[AgentSession, LiveKitConversationBridge]
]
StartupGreetingFactory = Callable[[], str]
StartupReadinessWaiter = Callable[[float], bool]
VoiceBehaviorObserver = Callable[[str, str, str, dict[str, object]], None]
ConversationSuccessObserver = Callable[[], None]

_UPDATE_APPROVAL_PROMPT = (
    "A JARVIS software update is available. Shall I install it and restart now? "
    "Please answer yes or no."
)
_REALTIME_LIFECYCLE_TIMEOUT_SECONDS = 12.0
_STANDBY_ACK_TIMEOUT_SECONDS = 8.0
_WAKE_ACK_GRACE_SECONDS = 0.85
# Local VAD speech shorter than this does not cancel the wake acknowledgement.
# The end of the word "Jarvis" itself lasted 0.26 s and cost the owner the reply
# (26 Dec 2026).
_OWNER_SPEECH_CONFIRM_SECONDS = 0.45
_WAKE_ZERO_TURN_DEGRADED_THRESHOLD = 3
_WAKE_ACK_INSTRUCTIONS = (
    "The owner invoked you and then paused without giving a request. "
    "Respond with exactly one very short, natural acknowledgement consistent with "
    "your established JARVIS personality and the current conversational context. "
    "Choose the wording naturally; do not use or imitate a fixed phrase list. "
    "Use one short sentence only. Do not mention prompts, models, tools, wake-word "
    "mechanics, or internal implementation."
)


def _log_prepared(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    if task.exception() is not None:
        LOGGER.warning("Fixed sentences could not be prepared | %s", task.exception())
    else:
        LOGGER.info("Fixed sentences ready | count=%s", task.result())


def _nothing_said() -> bool:
    return False


def _system_reply(bridge):
    """Context marking a Jarvis-initiated utterance (tolerates test doubles)."""

    import contextlib

    marker = getattr(bridge, "system_reply", None)
    return marker() if callable(marker) else contextlib.nullcontext()


class VoiceRuntimeState(str, Enum):
    STOPPED = "stopped"
    IDLE = "idle"
    ACTIVATING = "activating"
    ACTIVE = "active"
    RECOVERING = "recovering"


@dataclass(slots=True)
class _UpdateApprovalRequest:
    local_sha: str
    remote_sha: str
    response: asyncio.Future[bool]


def restrict_tools(tools: list, allowlist: frozenset[str] | None) -> list:
    """Keep only allowlisted tools (by declared id); None means unrestricted.

    Enforced in code at the single point where a session's tools are handed to
    the realtime agent (Gemini handoff copies that agent's tools), so a
    withheld tool is never declared to, or callable by, the model.
    """
    if allowlist is None:
        return tools
    kept = [tool for tool in tools if getattr(tool, "id", None) in allowlist]
    withheld = len(tools) - len(kept)
    LOGGER.info(
        "Session tools restricted | exposed=%s | withheld=%s",
        sorted(getattr(tool, "id", "") for tool in kept),
        withheld,
    )
    return kept


class VoiceRuntimeController:
    """Own wake, activation, active-session, recovery, and shutdown truth."""

    # Whether one of JARVIS's own sentences is on its way or playing.
    _sentence_in_progress: Callable[[], bool] = staticmethod(_nothing_said)

    def __init__(
        self,
        config: JarvisConfig,
        audio: LocalAudioRuntime | PairedAudioRuntime,
        *,
        session_factory: SessionFactory = create_voice_session,
        vision_service: VisionService | None = None,
        owner_context_state: OwnerContextState | None = None,
        active_speaker_visual_buffer: ActiveSpeakerVisualBuffer | None = None,
        active_speaker_provider: LrAsdActiveSpeakerProvider | None = None,
        active_speaker_audio_capture: InMemorySpeakerTurnCapture | None = None,
        active_speaker_av_source: GStreamerPairedAVSource | None = None,
        speech_region_detector: SpeechRegionDetector | None = None,
        scripted_speech: ScriptedSpeech | None = None,
        local_status_speech: StatusSpeech | None = None,
        startup_greeting_factory: StartupGreetingFactory = select_startup_greeting,
        startup_readiness_waiter: StartupReadinessWaiter | None = None,
        startup_readiness_timeout_seconds: float = 30.0,
        voice_behavior_observer: VoiceBehaviorObserver | None = None,
        conversation_success_observer: ConversationSuccessObserver | None = None,
        tool_allowlist: frozenset[str] | None = None,
        session_audio_tap: Callable | None = None,
        own_voice: OwnVoice | None = None,
        personality: Personality | None = None,
        auto_pause_vision: bool = False,
    ) -> None:
        self._auto_pause_vision = auto_pause_vision
        # JARVIS's own sentences in JARVIS's own voice; None: only the
        # conversation's model (and the Windows voice) can speak them.
        self._own_voice = own_voice
        self._personality = personality or Personality()
        self._prepare_task: asyncio.Task[int] | None = None
        self._prepare_tries = 0
        if session_audio_tap is not None and not callable(session_audio_tap):
            raise TypeError("session_audio_tap must be callable")
        # Isolated lab diagnostics only; None (normal Jarvis) adds no audio observer.
        self._session_audio_tap = session_audio_tap
        if tool_allowlist is not None and (
            not isinstance(tool_allowlist, frozenset)
            or not all(isinstance(name, str) and name for name in tool_allowlist)
        ):
            raise TypeError("tool_allowlist must be a frozenset of tool names")
        # None keeps normal Jarvis unchanged. Isolated labs pass an exact set:
        # every other tool is removed before the model can see or call it.
        self._tool_allowlist = tool_allowlist
        self.config = config
        self.audio = audio
        self._session_factory = session_factory
        # "conversation" for owner wake/proactive sessions; "system" while a
        # one-off system utterance or update-approval session is created.
        self._session_purpose = "conversation"
        self._vision_service = vision_service
        self._owner_context_state = owner_context_state
        self._active_speaker_visual_buffer = active_speaker_visual_buffer
        self._active_speaker_provider = active_speaker_provider
        self._active_speaker_audio_capture = active_speaker_audio_capture
        self._active_speaker_av_source = active_speaker_av_source
        self._speech_region_detector = speech_region_detector
        self._vision_tools = (
            VisionAgentTools(vision_service) if vision_service is not None else None
        )
        self._state = VoiceRuntimeState.STOPPED
        self._shutdown = asyncio.Event()
        self._active_end: asyncio.Event | None = None
        self._follow_up_requested_after: float | None = None
        self._follow_up_listening = False
        self._standby_requested = False
        self._timeout_handle: asyncio.TimerHandle | None = None
        self._dev_control = DevControlClient.from_environment()
        self._update_approval_requests: asyncio.Queue[_UpdateApprovalRequest] = (
            asyncio.Queue()
        )
        # One owner may drive the physical JARVIS speaker at a time. Realtime
        # sessions hold this lease for their full lifetime; background lifecycle
        # speech acquires the same lease only while no session is active.
        self._speech_ownership = asyncio.Lock()
        self._scripted_speech = scripted_speech
        self._owns_scripted_speech = False
        self._local_status_speech = local_status_speech
        self._startup_greeting_factory = startup_greeting_factory
        if startup_readiness_timeout_seconds <= 0:
            raise ValueError("startup_readiness_timeout_seconds must be positive")
        self._startup_readiness_waiter = startup_readiness_waiter
        self._startup_readiness_timeout_seconds = startup_readiness_timeout_seconds
        self._voice_behavior_observer = voice_behavior_observer
        self._conversation_success_observer = conversation_success_observer
        self._consecutive_wake_sessions_without_user_turn = 0
        self._voice_behavior_degraded = False

    def _publish_voice_behavior(
        self,
        state: str,
        reason_code: str,
        summary: str,
        *,
        metadata: dict[str, object] | None = None,
    ) -> None:
        observer = self._voice_behavior_observer
        if observer is None:
            return
        try:
            observer(state, reason_code, summary, metadata or {})
        except Exception:
            LOGGER.debug("Voice behavior health observer failed", exc_info=True)

    def _note_successful_conversation(self) -> None:
        observer = self._conversation_success_observer
        if observer is None:
            return
        try:
            observer()
        except Exception:
            LOGGER.debug("Conversation success observer failed", exc_info=True)

    def _note_committed_user_turn(self) -> None:
        had_zero_turn_streak = self._consecutive_wake_sessions_without_user_turn > 0
        self._consecutive_wake_sessions_without_user_turn = 0
        if self._voice_behavior_degraded:
            self._voice_behavior_degraded = False
            self._publish_voice_behavior(
                "healthy",
                "voice_user_turn_recovered",
                "Realtime voice is committing owner turns again",
            )
        elif had_zero_turn_streak:
            LOGGER.info("Wake-to-user-turn voice behavior recovered before degradation")

    def _note_wake_session_without_user_turn(self) -> None:
        self._consecutive_wake_sessions_without_user_turn += 1
        streak = self._consecutive_wake_sessions_without_user_turn
        LOGGER.warning(
            "Wake-triggered realtime session ended without a committed user turn | "
            "consecutive=%s threshold=%s",
            streak,
            _WAKE_ZERO_TURN_DEGRADED_THRESHOLD,
        )
        if (
            streak >= _WAKE_ZERO_TURN_DEGRADED_THRESHOLD
            and not self._voice_behavior_degraded
        ):
            self._voice_behavior_degraded = True
            self._publish_voice_behavior(
                "degraded",
                "voice_repeated_wake_without_user_turn",
                "Repeated wake-triggered realtime sessions committed no owner turn",
                metadata={
                    "consecutive_zero_turn_sessions": streak,
                    "threshold": _WAKE_ZERO_TURN_DEGRADED_THRESHOLD,
                    "provider": self.config.ai_provider,
                    "realtime_model": (
                        self.config.gemini_realtime_model
                        if self.config.ai_provider == "gemini"
                        else self.config.realtime_model
                    ),
                },
            )

    @property
    def state(self) -> VoiceRuntimeState:
        return self._state

    @property
    def vision_service(self) -> VisionService | None:
        return self._vision_service

    def request_shutdown(self) -> None:
        self._shutdown.set()
        if self._active_end is not None:
            self._active_end.set()

    async def _queue_update_approval(self, local_sha: str, remote_sha: str) -> bool:
        response = asyncio.get_running_loop().create_future()
        await self._update_approval_requests.put(
            _UpdateApprovalRequest(
                local_sha=local_sha,
                remote_sha=remote_sha,
                response=response,
            )
        )
        return await response

    async def _wait_for_realtime_speech(
        self,
        handle,
        *,
        label: str,
        timeout_seconds: float = _REALTIME_LIFECYCLE_TIMEOUT_SECONDS,
    ) -> None:
        """Wait for one realtime-model utterance and surface provider failure."""

        await asyncio.wait_for(
            handle.wait_for_playout(),
            timeout=timeout_seconds,
        )
        error = handle.exception()
        if error is not None:
            raise error
        LOGGER.info(
            "JARVIS %s finished playing via realtime conversation voice",
            label,
        )

    async def _speak_ephemeral_realtime_message(
        self,
        output,
        *,
        instructions: str,
        label: str,
    ) -> None:
        """Speak one system message through the normal realtime model/voice lane."""

        session, bridge = self._system_session()
        session.output.audio = output
        try:
            session.input.set_audio_enabled(False)
        except Exception:
            LOGGER.debug(
                "Ephemeral realtime lifecycle session has no mutable input gate",
                exc_info=True,
            )
        bridge.conversation.start()
        try:
            await session.start(
                agent=JarvisVoiceAgent(
                    tools=[],
                    default_media_target=self.config.default_media_target,
                )
            )
            handle = session.generate_reply(
                instructions=instructions,
                allow_interruptions=(self.config.ai_provider == "gemini"),
                input_modality="text",
            )
            await self._wait_for_realtime_speech(
                handle,
                label=label,
                timeout_seconds=_REALTIME_LIFECYCLE_TIMEOUT_SECONDS,
            )
        finally:
            await session.aclose()

    async def _wait_for_startup_readiness(self) -> bool:
        if self._startup_readiness_waiter is None:
            return True
        timeout = self._startup_readiness_timeout_seconds
        LOGGER.info(
            "JARVIS startup waiting up to %.1fs for trusted camera tracking lock",
            timeout,
        )
        ready = await asyncio.to_thread(self._startup_readiness_waiter, timeout)
        if ready:
            LOGGER.info("JARVIS startup camera tracking lock is ready")
            return True
        LOGGER.warning(
            "JARVIS startup camera tracking lock was not confirmed within %.1fs; "
            "entering wake mode silently",
            timeout,
        )
        return False

    async def _speak_startup_greeting(self) -> None:
        if not self.config.startup_greeting_enabled:
            return
        output = self.audio.output
        if output is None:
            LOGGER.warning(
                "JARVIS startup greeting skipped because audio output is unavailable"
            )
            return
        greeting = self._startup_greeting_factory().strip()
        if not greeting:
            LOGGER.warning(
                "JARVIS startup greeting skipped because no greeting was selected"
            )
            return
        instructions = (
            "JARVIS has just completed startup successfully. Give the owner exactly one "
            "brief, natural greeting in your established JARVIS voice and style. Vary "
            "the wording naturally from previous greetings and do not mention prompts, "
            "models, tools, or internal implementation. Use this machine-selected "
            f"time-of-day cue only as context, not as a script to repeat verbatim: {greeting}"
        )
        try:
            await self._speak_ephemeral_realtime_message(
                output,
                instructions=instructions,
                label="startup greeting",
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception(
                "JARVIS startup realtime greeting failed; entering wake mode silently"
            )

    def _on_audio_overflow(self) -> None:
        LOGGER.error("Voice session stopped because its microphone queue overflowed")
        if self._active_end is not None:
            self._active_end.set()

    def _prepare_sentences(self) -> None:
        """Have the fixed sentences ready (recorded once, then kept on disk)."""

        from jarvis.voice.contested_recovery import FIXED_SENTENCES
        from jarvis.voice.turn_guard import PHRASES

        voice, wanted = (
            self._own_voice,
            (*PHRASES, *FIXED_SENTENCES, OUTAGE, *WAKE_REPLIES),
        )
        if (
            voice is None
            or self._prepare_tries >= 3
            or (self._prepare_task is not None and not self._prepare_task.done())
            or not voice.missing(wanted)
        ):
            return
        self._prepare_tries += 1
        self._prepare_task = asyncio.create_task(
            voice.prepare(wanted), name="jarvis-prepare-sentences"
        )
        self._prepare_task.add_done_callback(_log_prepared)

    def _build_turn_guard(
        self,
        *,
        session,
        conversation,
        output,
        played,
        closing,
        speaking,
        restart,
        speak_system,
        session_input,
    ):
        """Watch that every request in this conversation gets some answer."""

        from jarvis.operator.service import operator_service
        from jarvis.voice.own_voice import play
        from jarvis.voice.turn_guard import NO_ANSWER, NOT_HEARD, TurnGuard

        async def say(sentence: str) -> None:
            recording = self._own_voice.ready(sentence)
            if recording is None:
                # Not recorded yet. Progress can go unsaid (never another
                # voice); a request without any answer cannot.
                if sentence in {NO_ANSWER, NOT_HEARD}:
                    await speak_system(sentence)
                return
            speaking(True)
            try:
                with session_input.deaf():
                    await play(output, recording)
            finally:
                speaking(False)
                if not closing() and getattr(session, "agent_state", "") == "listening":
                    # Nothing is running: the normal end-of-conversation timer
                    # applies (a sentence of the guard never keeps the mic open).
                    self._arm_timeout(self.config.follow_up_timeout_seconds)

        def background() -> bool:
            service = operator_service()
            return (
                service is not None
                and service.busy()
                and not service.pending_question()
            )

        def question_open() -> bool:
            service = operator_service()
            return service is not None and bool(service.pending_question())

        return TurnGuard(
            say=say,
            played=played,
            thinking=lambda: getattr(session, "agent_state", "") == "thinking",
            speaking=lambda: (
                getattr(session, "agent_state", "") == "speaking" or speak_system.active
            ),
            background=background,
            paused=lambda: (
                closing() or getattr(conversation, "contested", False) is True
            ),
            no_answer=restart,
            question_open=question_open,
        )

    @staticmethod
    def _guard_turn(guard, turn, closing: bool) -> None:
        if closing or turn.role is not ConversationRole.USER:
            return
        from jarvis.voice.hands_canonical_commands import parse_canonical_command

        command = parse_canonical_command(turn.text)
        # "Stop", "ruko": JARVIS is meant to go quiet.
        guard.owner_said(
            turn.text,
            reply_expected=command is None or command.kind != "stop",
        )

    def _cancel_timeout(self) -> None:
        if self._timeout_handle is not None:
            self._timeout_handle.cancel()
            self._timeout_handle = None

    def _arm_timeout(self, seconds: float) -> None:
        self._cancel_timeout()
        active_end = self._active_end
        if active_end is None:
            return
        loop = asyncio.get_running_loop()

        def expire() -> None:
            from jarvis.operator.service import operator_service

            service = operator_service()
            if self._sentence_in_progress() and not active_end.is_set():
                self._timeout_handle = loop.call_later(seconds, expire)
                return
            if service is not None and service.busy() and not active_end.is_set():
                # The operator is still working: keep the conversation open so
                # its question or result can be spoken (owner decision 24 Dec).
                self._timeout_handle = loop.call_later(seconds, expire)
                return
            active_end.set()

        self._timeout_handle = loop.call_later(seconds, expire)

    async def _inspect_active_speaker_turn(
        self,
        turn: SpeakerTurnAudio,
        *,
        audio_turn_id: str,
        quality_accepted: bool,
    ) -> None:
        provider = self._active_speaker_provider
        visual_buffer = self._active_speaker_visual_buffer
        if provider is None or visual_buffer is None:
            return
        if not quality_accepted:
            LOGGER.info(
                "Active speaker shadow turn %s | state=insufficient | "
                "active_speaker_confirmed=False | prototype_admission=False | "
                "reasons=speaker_quality_rejected",
                audio_turn_id,
            )
            return
        if turn.start_monotonic is None or turn.end_monotonic is None:
            LOGGER.info(
                "Active speaker shadow turn %s | state=insufficient | "
                "active_speaker_confirmed=False | prototype_admission=False | "
                "reasons=audio_timestamps_missing",
                audio_turn_id,
            )
            return

        context = self._owner_context_state
        snapshot = context.snapshot() if context is not None else None
        assessment = snapshot.assessment if snapshot is not None else None
        owner_context_live = bool(
            context is not None
            and assessment is not None
            and context.has_fresh_live_owner_candidate()
        )
        if not owner_context_live or assessment is None:
            LOGGER.info(
                "Active speaker shadow turn %s | state=insufficient | "
                "active_speaker_confirmed=False | prototype_admission=False | "
                "reasons=no_fresh_live_owner_context",
                audio_turn_id,
            )
            return

        visual = visual_buffer.build_window(
            visual_track_id=assessment.visual_track_id,
            start_monotonic=turn.start_monotonic,
            end_monotonic=turn.end_monotonic,
        )
        if visual is None:
            LOGGER.info(
                "Active speaker shadow turn %s | state=insufficient | track=%s | "
                "active_speaker_confirmed=False | prototype_admission=False | "
                "reasons=visual_window_insufficient",
                audio_turn_id,
                assessment.visual_track_id,
            )
            return

        result = await asyncio.to_thread(
            provider.assess,
            turn,
            visual,
            audio_turn_id=audio_turn_id,
            windows_session_id=assessment.session_id,
        )
        LOGGER.info(
            "Active speaker shadow turn %s | state=%s | session=%s | track=%s | "
            "window=%.2fs | visual=%s/%s@%.2ffps | audio_features=%s | "
            "score mean=%s median=%s min=%s max=%s | "
            "active_speaker_confirmed=False | prototype_admission=False | reasons=%s",
            audio_turn_id,
            result.state.value,
            result.windows_session_id,
            result.visual_track_id,
            result.end_monotonic - result.start_monotonic,
            result.unique_visual_frames,
            result.visual_frames,
            visual.source_fps,
            result.audio_feature_frames,
            f"{result.mean_score:.4f}" if result.mean_score is not None else "n/a",
            f"{result.median_score:.4f}" if result.median_score is not None else "n/a",
            f"{result.minimum_score:.4f}"
            if result.minimum_score is not None
            else "n/a",
            f"{result.maximum_score:.4f}"
            if result.maximum_score is not None
            else "n/a",
            ",".join(result.reason_codes) if result.reason_codes else "none",
        )

    async def _inspect_paired_active_speaker_turn(
        self,
        turn: SpeakerTurnAudio | None,
        *,
        audio_turn_id: str,
    ) -> None:
        if self._active_speaker_provider is None:
            return
        if turn is None:
            LOGGER.info(
                "Active speaker shadow turn %s | state=insufficient | "
                "active_speaker_confirmed=False | prototype_admission=False | "
                "reasons=paired_audio_window_missing",
                audio_turn_id,
            )
            return

        analysis_turn = turn
        speech_detector = self._speech_region_detector
        if speech_detector is not None:
            region = await speech_detector.extract(turn)
            if region.turn is None:
                LOGGER.info(
                    "Active speaker shadow turn %s | state=insufficient | "
                    "paired_captured=%.2fs | active_speaker_confirmed=False | "
                    "prototype_admission=False | reasons=%s",
                    audio_turn_id,
                    turn.duration_seconds,
                    region.reason,
                )
                return
            analysis_turn = region.turn

        quality = await asyncio.to_thread(
            assess_speaker_segment,
            analysis_turn.samples,
            sample_rate=analysis_turn.sample_rate,
        )
        LOGGER.info(
            "Active speaker paired-audio turn %s | captured=%.2fs | speech=%.2fs | "
            "rms %.1f dBFS | accepted=%s | source=paired_gstreamer_av | reasons=%s",
            audio_turn_id,
            turn.duration_seconds,
            analysis_turn.duration_seconds,
            quality.rms_dbfs,
            quality.accepted,
            ",".join(quality.reason_codes) if quality.reason_codes else "none",
        )
        await self._inspect_active_speaker_turn(
            analysis_turn,
            audio_turn_id=audio_turn_id,
            quality_accepted=quality.accepted,
        )

    async def _inspect_shadow_turn(
        self,
        turn: SpeakerTurnAudio,
        *,
        audio_turn_id: str,
        active_speaker_turn: SpeakerTurnAudio | None = None,
    ) -> None:
        analysis_turn = turn
        speech_segments = 0
        speaker_region_available = True
        if self._speech_region_detector is not None:
            region = await self._speech_region_detector.extract(turn)
            speech_segments = region.segment_count
            if region.turn is None:
                speaker_region_available = False
                owner_context_live = bool(
                    self._owner_context_state is not None
                    and self._owner_context_state.has_fresh_live_owner_candidate()
                )
                LOGGER.info(
                    "Speaker shadow turn %s | captured=%.2fs | speech=none | "
                    "accepted=False | live_owner_context=%s | "
                    "active_speaker_confirmed=False | prototype_admission=False | "
                    "reasons=%s",
                    audio_turn_id,
                    turn.duration_seconds,
                    owner_context_live,
                    region.reason,
                )
            else:
                analysis_turn = region.turn

        if speaker_region_available:
            quality = await asyncio.to_thread(
                assess_speaker_segment,
                analysis_turn.samples,
                sample_rate=analysis_turn.sample_rate,
            )
            owner_context_live = bool(
                self._owner_context_state is not None
                and self._owner_context_state.has_fresh_live_owner_candidate()
            )
            LOGGER.info(
                "Speaker shadow turn %s | captured=%.2fs | speech=%.2fs | segments=%s | "
                "rms %.1f dBFS | accepted=%s | live_owner_context=%s | "
                "active_speaker_confirmed=False | prototype_admission=False | reasons=%s",
                audio_turn_id,
                turn.duration_seconds,
                analysis_turn.duration_seconds,
                speech_segments,
                quality.rms_dbfs,
                quality.accepted,
                owner_context_live,
                ",".join(quality.reason_codes) if quality.reason_codes else "none",
            )

        await self._inspect_paired_active_speaker_turn(
            active_speaker_turn,
            audio_turn_id=audio_turn_id,
        )

    async def run(self) -> None:
        self.audio.set_overflow_handler(self._on_audio_overflow)
        vision_started = False
        load_guard = None
        control_task: asyncio.Task[None] | None = None
        try:
            if self._dev_control is not None:
                control_task = asyncio.create_task(
                    self._dev_control.run(
                        approval_handler=self._queue_update_approval,
                        shutdown_handler=self.request_shutdown,
                    ),
                    name="jarvis-dev-control",
                )
                LOGGER.info(
                    "JARVIS development voice-control channel is connecting during startup"
                )

            if self._vision_service is not None:
                await asyncio.to_thread(self._vision_service.start)
                vision_started = True
                LOGGER.info("JARVIS integrated vision is active in SAFE mode")
                if self._auto_pause_vision:
                    from jarvis.performance.load_guard import build_load_guard

                    load_guard = await asyncio.to_thread(
                        build_load_guard, self._vision_service
                    )
                    if load_guard is not None:
                        load_guard.start()
                        LOGGER.info(
                            "The camera pauses while the PC is under heavy load"
                        )
                paired_source = self._active_speaker_av_source
                if paired_source is not None:
                    if paired_source.pipeline_clock_name != "GstAudioSrcClock":
                        raise RuntimeError(
                            "active-speaker paired AV source did not select GstAudioSrcClock"
                        )
                    LOGGER.info(
                        "Paired active-speaker AV source is active: %s (%s) on %s",
                        paired_source.source.display_name,
                        paired_source.source.source_id,
                        paired_source.pipeline_clock_name,
                    )

            await self.audio.start()
            if isinstance(self.audio, PairedAudioRuntime):
                LOGGER.info(
                    "Canonical microphone source is GStreamer WebRTC-AEC-cleaned DJI PCM; "
                    "no PortAudio or Voicemeeter input device is open"
                )
                LOGGER.info(
                    "Full-duplex GStreamer AEC is active: JARVIS playback feeds "
                    "webrtcechoprobe before physical render resampling, while raw paired "
                    "DJI PCM remains available only for synchronized LR-ASD evidence"
                )
            if self._dev_control is not None:
                self._dev_control.mark_ready()
                LOGGER.info(
                    "JARVIS development supervisor readiness published after "
                    "vision/audio initialization"
                )

            startup_ready = await self._wait_for_startup_readiness()
            if startup_ready:
                await self._speak_startup_greeting()
            else:
                LOGGER.info(
                    "JARVIS startup greeting skipped until a trusted camera lock exists"
                )
            self._state = VoiceRuntimeState.IDLE
            LOGGER.info("JARVIS is idle; local wake detection is active")
            while not self._shutdown.is_set():
                self._prepare_sentences()
                detection_task = asyncio.create_task(
                    self.audio.detector.wait_for_detection()
                )
                shutdown_task = asyncio.create_task(self._shutdown.wait())
                waiters: set[asyncio.Task[object]] = {
                    detection_task,
                    shutdown_task,
                }
                approval_task: asyncio.Task[_UpdateApprovalRequest] | None = None
                if control_task is not None and not control_task.done():
                    approval_task = asyncio.create_task(
                        self._update_approval_requests.get()
                    )
                    waiters.add(approval_task)

                done, pending = await asyncio.wait(
                    waiters,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

                if shutdown_task in done:
                    break

                if approval_task is not None and approval_task in done:
                    request = approval_task.result()
                    approved = False
                    self._state = VoiceRuntimeState.ACTIVATING
                    try:
                        approved = await self._run_update_approval_session(
                            request.local_sha,
                            request.remote_sha,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        LOGGER.exception(
                            "Spoken update approval failed; treating the decision as No"
                        )
                    finally:
                        if not request.response.done():
                            request.response.set_result(approved)
                        self._cancel_timeout()
                        self._active_end = None
                        if not self._shutdown.is_set():
                            await self.audio.resume_wake(
                                cooldown_seconds=self.config.wake_cooldown_seconds
                            )
                            self._state = VoiceRuntimeState.IDLE
                            LOGGER.info("JARVIS returned to local wake detection")
                    continue

                detection = detection_task.result()
                LOGGER.info(
                    "Wake detected: %s (confidence %.3f)",
                    detection.name,
                    detection.confidence,
                )
                # Claim the lifecycle before awaiting the speech lease so a
                # queued background notification cannot race a just-detected wake.
                self._state = VoiceRuntimeState.ACTIVATING
                try:
                    await self._run_one_session(
                        pre_roll_after_monotonic=detection.audio_end_at
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._state = VoiceRuntimeState.RECOVERING
                    LOGGER.exception("Voice activation failed; returning to local idle")
                finally:
                    self._cancel_timeout()
                    self._active_end = None
                    if not self._shutdown.is_set():
                        await self.audio.resume_wake(
                            cooldown_seconds=self.config.wake_cooldown_seconds
                        )
                        self._state = VoiceRuntimeState.IDLE
                        LOGGER.info("JARVIS returned to local wake detection")
        finally:
            self._cancel_timeout()
            self._state = VoiceRuntimeState.STOPPED
            if control_task is not None:
                control_task.cancel()
                await asyncio.gather(control_task, return_exceptions=True)
            if self._owns_scripted_speech and self._scripted_speech is not None:
                try:
                    await self._scripted_speech.aclose()
                except Exception:
                    LOGGER.exception("JARVIS scripted speech did not shut down cleanly")
            await self.audio.aclose()
            if load_guard is not None:
                await asyncio.to_thread(load_guard.stop)
            if vision_started and self._vision_service is not None:
                try:
                    await asyncio.to_thread(self._vision_service.stop)
                except Exception:
                    LOGGER.exception(
                        "JARVIS integrated vision did not shut down cleanly"
                    )
            if self._active_speaker_visual_buffer is not None:
                self._active_speaker_visual_buffer.clear()
            if self._active_speaker_audio_capture is not None:
                self._active_speaker_audio_capture.clear()

    async def _run_update_approval_session(
        self,
        local_sha: str,
        remote_sha: str,
    ) -> bool:
        async with self._speech_ownership:
            return await self._run_update_approval_session_owned(
                local_sha,
                remote_sha,
            )

    async def _run_update_approval_session_owned(
        self,
        local_sha: str,
        remote_sha: str,
    ) -> bool:
        output = self.audio.output
        if output is None:
            raise RuntimeError("local audio output is not available")

        self._state = VoiceRuntimeState.ACTIVATING
        self._standby_requested = False
        active_end = asyncio.Event()
        self._active_end = active_end
        decision = asyncio.get_running_loop().create_future()
        accepting_decision = False
        session, bridge = self._system_session()
        session_input = SessionAudioInput()
        session.input.audio = session_input

        def on_transcript(event: UserInputTranscribedEvent) -> None:
            if (
                not accepting_decision
                or not event.is_final
                or not event.transcript.strip()
                or decision.done()
            ):
                return
            parsed = parse_explicit_update_decision(event.transcript)
            if parsed is None:
                LOGGER.info(
                    "Spoken update response was not an explicit Yes/No; treating as No"
                )
                parsed = False
            decision.set_result(parsed)
            active_end.set()

        session.on("user_input_transcribed", on_transcript)
        bridge.conversation.start()
        self.audio.activate_session(session_input)
        try:
            try:
                await session.start(
                    agent=JarvisVoiceAgent(
                        tools=[],
                        default_media_target=self.config.default_media_target,
                    )
                )
            except Exception:
                bridge.conversation.fail()
                raise
            self._state = VoiceRuntimeState.ACTIVE
            session.output.audio = output
            LOGGER.info("JARVIS is requesting spoken approval for a software update")
            prompt_handle = session.generate_reply(
                instructions=(
                    "Say exactly the following update-approval prompt and nothing else: "
                    + _UPDATE_APPROVAL_PROMPT
                ),
                allow_interruptions=False,
                input_modality="text",
            )
            await self._wait_for_realtime_speech(
                prompt_handle,
                label="update approval prompt",
            )
            accepting_decision = True
            LOGGER.info(
                "Spoken update approval prompt finished playing; awaiting owner Yes/No "
                "for %s -> %s",
                local_sha[:10],
                remote_sha[:10],
            )
            try:
                approved = await asyncio.wait_for(decision, timeout=20.0)
            except TimeoutError:
                LOGGER.info("Spoken update approval timed out; treating as No")
                approved = False
            return bool(approved)
        finally:
            active_end.set()
            self.audio.deactivate_session()
            await session.aclose()

    async def _run_one_session(
        self,
        *,
        pre_roll_after_monotonic: float | None = None,
        initial_instructions: str | None = None,
        initial_prompt_label: str = "proactive prompt",
        session_tool_factory: Callable[[ConversationSession], list] | None = None,
        completion_predicate: Callable[[], bool] | None = None,
        completion_label: str = "proactive interaction",
    ) -> None:
        async with self._speech_ownership:
            self._follow_up_listening = False
            try:
                while not self._shutdown.is_set():
                    self._follow_up_requested_after = None
                    await self._run_one_session_owned(
                        pre_roll_after_monotonic=pre_roll_after_monotonic,
                        initial_instructions=initial_instructions,
                        initial_prompt_label=initial_prompt_label,
                        session_tool_factory=session_tool_factory,
                        completion_predicate=completion_predicate,
                        completion_label=completion_label,
                    )
                    requested = self._follow_up_requested_after
                    if (
                        requested is None
                        or self._standby_requested
                        or initial_instructions is not None
                        or completion_predicate is not None
                    ):
                        break
                    self._follow_up_listening = True
                    pre_roll_after_monotonic = requested
                    LOGGER.info(
                        "Protected response completed; old context cleared; "
                        "follow-up listening continues without another wake word"
                    )
            finally:
                self._follow_up_requested_after = None
                self._follow_up_listening = False

    def _session_audio_output(self, bridge, output):
        return output

    async def _before_conversation_session(self) -> str | None:
        """Hook before an owner conversation session; returns a notice to speak."""
        return None

    def _system_session(self):
        """A session for a system utterance or decision, not owner conversation."""
        self._session_purpose = "system"
        try:
            return self._session_factory(self.config)
        finally:
            self._session_purpose = "conversation"

    async def _validate_gemini_handoff(self, bridge):
        return (
            not self._shutdown.is_set()
            and self._active_end is not None
            and not self._active_end.is_set()
            and bridge.conversation.status is ConversationStatus.ACTIVE
        )

    async def _run_one_session_owned(
        self,
        *,
        pre_roll_after_monotonic: float | None = None,
        initial_instructions: str | None = None,
        initial_prompt_label: str = "proactive prompt",
        session_tool_factory: Callable[[ConversationSession], list] | None = None,
        completion_predicate: Callable[[], bool] | None = None,
        completion_label: str = "proactive interaction",
    ) -> None:
        output = self.audio.output
        if output is None:
            raise RuntimeError("local audio output is not available")

        self._state = VoiceRuntimeState.ACTIVATING
        self._standby_requested = False
        startup_timer = perf_timing.StageTimer(
            "voice_session_startup",
            follow_up=self._follow_up_listening,
            wake=pre_roll_after_monotonic is not None,
        )
        active_end = asyncio.Event()
        self._active_end = active_end
        contested_watch: asyncio.Task | None = None
        contested_recovery = None
        guard_task: asyncio.Task[None] | None = None
        operator = None
        with perf_timing.bound(startup_timer), perf_timing.stage("before_session_hook"):
            notice = await self._before_conversation_session()
        if notice is not None and initial_instructions is None:
            initial_instructions = notice
            initial_prompt_label = "status notice"
        with perf_timing.bound(startup_timer), perf_timing.stage("session_factory"):
            session, bridge = self._session_factory(self.config)
        turn_capture = (
            InMemorySpeakerTurnCapture(
                max_turn_seconds=self.config.max_utterance_seconds
            )
            if self.config.speaker_shadow_enabled
            else None
        )
        paired_turn_capture = self._active_speaker_audio_capture
        if paired_turn_capture is not None:
            paired_turn_capture.clear()
        shadow_tasks: set[asyncio.Task[None]] = set()
        exit_in_progress = False
        audio_tap = (
            self._session_audio_tap(bridge)
            if self._session_audio_tap is not None
            else None
        )

        def on_audio_frame(
            frame,
            observed_at_monotonic: float,
        ) -> None:
            if audio_tap is not None:
                audio_tap(frame, observed_at_monotonic)
            if turn_capture is None:
                return

            turn_capture.push_frame(
                frame.data,
                sample_rate=frame.sample_rate,
                num_channels=frame.num_channels,
                samples_per_channel=frame.samples_per_channel,
                observed_at_monotonic=observed_at_monotonic,
            )

        session_input = (
            ObservedSessionAudioInput(on_audio_frame)
            if turn_capture is not None or audio_tap is not None
            else SessionAudioInput()
        )
        session.input.audio = session_input
        handoff = getattr(bridge, "gemini_handoff", None)
        epoch_output = None
        if handoff is not None:
            from jarvis.voice.gemini_transport import GeminiEpochAudioOutput

            epoch_output = GeminiEpochAudioOutput(
                output, lambda: bridge.transport_epoch
            )
        session_output = self._session_audio_output(bridge, epoch_output or output)
        session.output.audio = session_output
        has_user_turn = False

        def submit_shadow_turn() -> None:
            if turn_capture is None:
                return
            turn = turn_capture.snapshot_recent_audio()
            if turn is None:
                return
            active_speaker_turn = (
                paired_turn_capture.snapshot_recent_audio()
                if paired_turn_capture is not None
                else None
            )
            audio_turn_id = str(uuid.uuid4())
            if paired_turn_capture is None:
                task = asyncio.create_task(
                    self._inspect_shadow_turn(turn, audio_turn_id=audio_turn_id),
                    name=f"jarvis-speaker-shadow-{audio_turn_id[:8]}",
                )
            else:
                task = asyncio.create_task(
                    self._inspect_shadow_turn(
                        turn,
                        audio_turn_id=audio_turn_id,
                        active_speaker_turn=active_speaker_turn,
                    ),
                    name=f"jarvis-speaker-shadow-{audio_turn_id[:8]}",
                )
            shadow_tasks.add(task)
            task.add_done_callback(shadow_tasks.discard)

        standby_ack_observed = False
        standby_playback_finished = False
        owner_activity = asyncio.Event()
        wake_ack_task: asyncio.Task[None] | None = None
        wake_ack_started = False
        wake_ack_handle = None
        wake_ack_audio_before = None
        session_success_observed = False

        def played_segments():
            # Physical playback segments started so far (None: not observable).
            value = getattr(self.audio.output, "started_segment_sequence", None)
            return value if isinstance(value, int) else None

        def heard_segments():
            # Segments that really made a sound: the model sometimes opens and
            # closes one without speaking (owner PC, 26 Dec: a question).
            value = getattr(self.audio.output, "audible_segment_count", None)
            return value if isinstance(value, int) else played_segments()

        async def maybe_acknowledge_wake() -> None:
            nonlocal wake_ack_started, wake_ack_handle, wake_ack_audio_before
            try:
                await asyncio.sleep(_WAKE_ACK_GRACE_SECONDS)
                pending = speech_confirm_task
                if pending is not None and not pending.done():
                    # Local speech is in progress but not yet confirmed: wait
                    # for it. Sustained speech cancels this task through
                    # note_owner_activity(); a blip ends and the ack proceeds.
                    await asyncio.wait({pending})
                if (
                    owner_activity.is_set()
                    or exit_in_progress
                    or active_end.is_set()
                    or self._shutdown.is_set()
                ):
                    return
                wake_ack_started = True
                recording = (
                    self._personality.wake_reply(self._own_voice.ready)
                    if self._own_voice is not None
                    else None
                )
                if recording is not None:
                    # Asked for this, the model once read its notes, called a
                    # tool by itself and lost the owner's first request (26 Dec
                    # 2026). The stored sentence cannot, and plays at once.
                    from jarvis.voice.own_voice import play

                    await play(output, recording)
                    LOGGER.info("JARVIS wake reply played")
                    return
                LOGGER.info(
                    "Wake acknowledgement grace expired with no owner speech; "
                    "requesting one brief realtime acknowledgement"
                )
                wake_ack_audio_before = played_segments()
                # A system utterance: no tool authority, no outstanding cause,
                # so owner speech racing it never contests the conversation.
                with _system_reply(bridge):
                    handle = session.generate_reply(
                        instructions=_WAKE_ACK_INSTRUCTIONS,
                        allow_interruptions=True,
                        input_modality="text",
                    )
                wake_ack_handle = handle
                await handle.wait_for_playout()
                if getattr(handle, "interrupted", False) is True:
                    LOGGER.info(
                        "JARVIS wake acknowledgement cancelled: owner speech has priority"
                    )
                    return
                error = handle.exception()
                if error is not None:
                    raise error
                after = played_segments()
                if (
                    after is not None
                    and wake_ack_audio_before is not None
                    and after <= wake_ack_audio_before
                ):
                    # A transcript without audio is not a played acknowledgement
                    # (and is never replayed: it is a system generation).
                    LOGGER.warning(
                        "JARVIS wake acknowledgement produced no audio; not reported "
                        "as played"
                    )
                else:
                    LOGGER.info("JARVIS wake acknowledgement finished playing")
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception(
                    "JARVIS wake acknowledgement failed; continuing conversation silently"
                )
            finally:
                wake_ack_started = False
                wake_ack_handle = None

        def note_owner_activity() -> None:
            nonlocal wake_ack_task
            owner_activity.set()
            task = wake_ack_task
            if task is None or task.done():
                return
            if not wake_ack_started:
                task.cancel()
                wake_ack_task = None
                return
            handle = wake_ack_handle
            current = played_segments()
            done = getattr(handle, "done", None)
            if (
                handle is not None
                and callable(getattr(handle, "interrupt", None))
                and not (callable(done) and done())
                and current is not None
                and wake_ack_audio_before is not None
                and current <= wake_ack_audio_before
            ):
                # The acknowledgement has not produced audio yet: cancel only its
                # own speech handle. That also releases its pending
                # generate_reply, so the owner's real response is not bound to
                # the acknowledgement (it timed out waiting for
                # generation_created in live qualification at 8155df0d).
                try:
                    handle.interrupt()
                    LOGGER.info(
                        "Owner speech arrived before the wake acknowledgement "
                        "played; acknowledgement cancelled"
                    )
                    return
                except Exception:  # noqa: BLE001 - uninterruptible: fall through
                    LOGGER.debug("Wake acknowledgement handle not interruptible")
            # Audio is already playing: Gemini Live server-side activity detection
            # owns barge-in. Calling AgentSession.interrupt() here races the
            # provider's new user turn and can cancel the response generated for
            # the real utterance.
            LOGGER.info(
                "Owner speech arrived during wake acknowledgement; "
                "provider-native barge-in owns interruption"
            )

        def request_standby() -> bool:
            nonlocal exit_in_progress
            if exit_in_progress:
                return False
            exit_in_progress = True
            self._standby_requested = True
            bridge.conversation.invalidate_response_requests(suspend=True)
            recovery = getattr(bridge, "silent_audio_recovery", None)
            if recovery is not None:
                recovery.close()
            self._cancel_timeout()
            LOGGER.info(
                "Semantic voice-session standby accepted; realtime JARVIS will "
                "acknowledge before returning to wake mode"
            )
            try:
                session.input.set_audio_enabled(False)
            except Exception:
                LOGGER.exception(
                    "Voice input could not be disabled during standby transition"
                )
            # Stop routing physical microphone PCM immediately. Disabling the
            # LiveKit session input alone can still leave a small buffered/in-flight
            # window where a follow-up utterance reaches the realtime model.
            self.audio.deactivate_session()
            # Keep the existing realtime output attached. The tool result asks the
            # same Gemini Live session to generate one natural acknowledgement in
            # the established JARVIS voice. If no acknowledgement arrives, fail
            # closed to silent standby after a short timeout.
            self._arm_timeout(_STANDBY_ACK_TIMEOUT_SECONDS)
            return True

        speech_confirm_task: asyncio.Task[None] | None = None
        system_speaker = None
        turn_guard = None
        guard_speaking = False

        async def confirm_owner_speech() -> None:
            # A VAD "speaking" blip of a few ms (12 Dec: 9 ms right after the wake
            # word) is not owner speech: cancelling the wake acknowledgement for it
            # left the owner with silence until the 8 s timeout. Only sustained
            # speech counts; a committed user turn also counts (on_conversation_item).
            await asyncio.sleep(_OWNER_SPEECH_CONFIRM_SECONDS)
            note_owner_activity()

        def on_user_state(event: UserStateChangedEvent) -> None:
            nonlocal speech_confirm_task
            if exit_in_progress:
                return
            if event.new_state == "speaking":
                if system_speaker is not None:
                    system_speaker.owner_spoke()
                if turn_guard is not None:
                    turn_guard.owner_started()
                if owner_activity.is_set() or wake_ack_started:
                    # Once the acknowledgement was requested, owner speech wins
                    # at once (it must never talk over the owner).
                    note_owner_activity()
                elif speech_confirm_task is None or speech_confirm_task.done():
                    speech_confirm_task = asyncio.get_running_loop().create_task(
                        confirm_owner_speech(), name="jarvis-owner-speech-confirm"
                    )
                self._arm_timeout(self.config.max_utterance_seconds)
            elif event.new_state == "listening":
                if system_speaker is not None:
                    system_speaker.owner_stopped()
                if turn_guard is not None:
                    turn_guard.owner_stopped()
                if speech_confirm_task is not None and not speech_confirm_task.done():
                    speech_confirm_task.cancel()
                    speech_confirm_task = None
                timeout = (
                    self.config.follow_up_timeout_seconds
                    if has_user_turn or self._follow_up_listening
                    else self.config.initial_request_timeout_seconds
                )
                self._arm_timeout(timeout)

        def on_agent_state(event: AgentStateChangedEvent) -> None:
            if (
                not exit_in_progress
                and has_user_turn
                and event.new_state in {"thinking", "speaking"}
            ):
                self._cancel_timeout()
            if (
                not exit_in_progress
                and has_user_turn
                and event.new_state == "listening"
                and completion_predicate is not None
            ):
                try:
                    completed = completion_predicate()
                except Exception:
                    LOGGER.exception(
                        "JARVIS %s completion predicate failed",
                        completion_label,
                    )
                else:
                    if completed:
                        LOGGER.info(
                            "JARVIS %s completed; closing interactive voice session",
                            completion_label,
                        )
                        active_end.set()

        def on_conversation_item(event: ConversationItemAddedEvent) -> None:
            nonlocal has_user_turn, session_success_observed, standby_ack_observed
            item = event.item
            if not isinstance(item, ChatMessage):
                return
            text = item.text_content.strip()
            if not text:
                return
            if item.role == "assistant" and exit_in_progress:
                standby_ack_observed = True
                if standby_playback_finished:
                    LOGGER.info(
                        "JARVIS realtime standby acknowledgement finished playing"
                    )
                    active_end.set()
                return
            if item.role == "assistant":
                return
            if item.role != "user":
                return
            if exit_in_progress:
                LOGGER.info("Late user turn ignored during standby transition")
                return
            note_owner_activity()
            has_user_turn = True
            self._note_committed_user_turn()
            self._cancel_timeout()
            submit_shadow_turn()

        def on_playback_finished(event: PlaybackFinishedEvent) -> None:
            nonlocal standby_playback_finished, session_success_observed
            if guard_speaking and not exit_in_progress:
                # "One moment." is not the answer: the work goes on, so the
                # end-of-conversation timer must not start here.
                return
            if exit_in_progress:
                standby_playback_finished = True
                if standby_ack_observed:
                    LOGGER.info(
                        "JARVIS realtime standby acknowledgement finished playing"
                    )
                    active_end.set()
                return
            if (
                has_user_turn
                and not session_success_observed
                and not event.interrupted
                and (wake_ack_task is None or wake_ack_task.done())
            ):
                session_success_observed = True
                self._note_successful_conversation()
            if self._state is VoiceRuntimeState.ACTIVE:
                self._arm_timeout(self.config.follow_up_timeout_seconds)

        def on_close(event: CloseEvent) -> None:
            if self._active_end is active_end and (
                getattr(event, "error", None) is not None
                or getattr(event, "reason", None) is CloseReason.ERROR
            ):
                self._follow_up_requested_after = None
            active_end.set()

        session.on("user_state_changed", on_user_state)
        session.on("agent_state_changed", on_agent_state)
        session.on("conversation_item_added", on_conversation_item)
        session.on("close", on_close)
        output.on("playback_finished", on_playback_finished)

        # A contested conversation (owner spoke while a tool result was still
        # owed to the model) must not end in silence: JARVIS answers a pending
        # confirmation itself, asks a swallowed one aloud, or apologises and
        # restarts the session so the owner can say it again.
        from jarvis.voice.contested_recovery import ContestedRecovery
        from jarvis.voice.desktop_tool import desktop_session_for
        from jarvis.voice.hands_goal_tools import plain_command_for
        from jarvis.voice.system_speech import SystemSpeaker

        def request_sentence(text: str):
            with _system_reply(bridge):
                return session.generate_reply(
                    instructions=(
                        "Say exactly this, briefly, in the language the user "
                        f"is speaking, and nothing else: {text}"
                    ),
                    allow_interruptions=True,
                    input_modality="text",
                )

        async def play_own(recording: bytes) -> bool:
            from jarvis.voice.own_voice import play

            with session_input.deaf():
                return await play(output, recording)

        speak_system = SystemSpeaker(
            own=self._own_voice.sentence if self._own_voice is not None else None,
            play=play_own,
            request=request_sentence,
            played=heard_segments,
            busy=lambda: (
                guard_speaking
                or getattr(bridge.conversation, "user_speaking", False) is True
                or getattr(session, "agent_state", "") in {"thinking", "speaking"}
            ),
            user_turns=lambda: sum(
                turn.role is ConversationRole.USER
                for turn in getattr(bridge.conversation, "turns", ())
            ),
            awaiting_reply=lambda: turn_guard is not None and turn_guard.unanswered,
        )
        system_speaker = speak_system
        self._sentence_in_progress = lambda: guard_speaking or speak_system.active

        def restart_session() -> None:
            if self._active_end is active_end and not active_end.is_set():
                self._follow_up_requested_after = time.monotonic()
                LOGGER.info(
                    "Contested conversation: restarting the session; listening "
                    "continues without another wake word"
                )
                active_end.set()

        def set_guard_speaking(value: bool) -> None:
            nonlocal guard_speaking
            guard_speaking = value

        contested_recovery = ContestedRecovery(
            conversation=bridge.conversation,
            speak=speak_system,
            restart=restart_session,
            answerer=desktop_session_for,
            command=plain_command_for,
            settled=speak_system.settled,
            unanswered=lambda: turn_guard is not None and turn_guard.unanswered,
        )
        add_turn_observer = getattr(bridge, "add_accepted_turn_observer", None)
        if callable(add_turn_observer):
            add_turn_observer(contested_recovery.observe_turn)
        from jarvis.operator.service import operator_service

        operator = operator_service()
        if operator is not None:
            # The background operator speaks through this conversation, and an
            # answer to its question reaches it directly from the transcript.
            operator_speaker = partial(speak_system, patient=True)
            operator.attach_speaker(operator_speaker)
            if callable(add_turn_observer):
                add_turn_observer(operator.observe_turn)
        if self._own_voice is not None and callable(add_turn_observer):
            turn_guard = self._build_turn_guard(
                session=session,
                conversation=bridge.conversation,
                output=output,
                played=heard_segments,
                speak_system=speak_system,
                closing=lambda: exit_in_progress or active_end.is_set(),
                speaking=set_guard_speaking,
                session_input=session_input,
                restart=restart_session,
            )
            add_turn_observer(
                lambda turn: self._guard_turn(turn_guard, turn, exit_in_progress)
            )
            guard_task = asyncio.create_task(turn_guard.run(), name="jarvis-turn-guard")
        contested_watch = asyncio.create_task(
            contested_recovery.watch(), name="jarvis-contested-watch"
        )

        def on_transport_playback_started(event):
            if handoff is not None:
                handoff.note_output_delivered()

        if handoff is not None:
            output.on("playback_started", on_transport_playback_started)

        bridge.conversation.start()
        if pre_roll_after_monotonic is None:
            self.audio.activate_session(session_input)
        elif self._follow_up_listening:
            self.audio.activate_session(
                session_input,
                pre_roll_after_monotonic=pre_roll_after_monotonic,
                retain_since_boundary=True,
            )
        else:
            self.audio.activate_session(
                session_input,
                pre_roll_after_monotonic=pre_roll_after_monotonic,
            )
            LOGGER.info(
                "Wake handoff trimmed realtime pre-roll through %.6f; "
                "post-wake speech is preserved",
                pre_roll_after_monotonic,
            )
        self._arm_timeout(
            self.config.follow_up_timeout_seconds
            if self._follow_up_listening
            else self.config.initial_request_timeout_seconds
        )
        tools_started = time.perf_counter()
        if session_tool_factory is not None:
            tools = list(session_tool_factory(bridge.conversation))
        else:
            tools = (
                list(self._vision_tools.tools) if self._vision_tools is not None else []
            )
            standby_tools = StandbyAgentTools(request_standby, bridge.conversation)
            tools.extend(standby_tools.tools)
            tools.extend(self._personality.tools)
        tools = restrict_tools(tools, self._tool_allowlist)
        startup_timer.add("session_tools", perf_timing.elapsed_ms(tools_started))
        try:
            try:
                agent = JarvisVoiceAgent(
                    tools=tools,
                    default_media_target=self.config.default_media_target,
                    personal_learning_mode=self.config.personal_learning_mode,
                    humour=self._personality.instructions,
                )
                if handoff is not None:
                    handoff.guard = lambda: self._validate_gemini_handoff(bridge)
                    handoff.current_model.state.authorize = handoff._authorized
                    handoff.bind_agent(agent)
                    handoff.bind_io(session_input, session_output)
                session_start = time.perf_counter()
                await session.start(
                    agent=agent,
                    **(
                        {"record": False}
                        if self.config.personal_context_mode == "apply"
                        else {}
                    ),
                )
                startup_timer.add(
                    "realtime_session_start", perf_timing.elapsed_ms(session_start)
                )
            except Exception:
                bridge.conversation.fail()
                startup_timer.emit("failed")
                raise
            self._state = VoiceRuntimeState.ACTIVE
            startup_timer.emit("active")
            LOGGER.info("JARVIS realtime conversation is active")
            from jarvis.voice.runtime_prewarm import warm_desktop_engine_at_wake

            warm_desktop_engine_at_wake()
            if initial_instructions is not None:
                # A proactive question can itself take longer than the normal
                # initial-request window. Do not let the wake-flow timer expire
                # while JARVIS is still asking the question. Playback completion
                # will arm the ordinary follow-up window for the owner's reply.
                self._cancel_timeout()
                with _system_reply(bridge):
                    prompt_handle = session.generate_reply(
                        instructions=initial_instructions,
                        allow_interruptions=True,
                        input_modality="text",
                    )
                await self._wait_for_realtime_speech(
                    prompt_handle,
                    label=initial_prompt_label,
                )
            if pre_roll_after_monotonic is not None and not self._follow_up_listening:
                wake_ack_task = asyncio.create_task(
                    maybe_acknowledge_wake(),
                    name="jarvis-wake-acknowledgement",
                )
            if turn_capture is not None:
                LOGGER.info(
                    "Speaker shadow bridge active: committed user turns snapshot a bounded "
                    "memory-only canonical conversation-audio window + live-owner context; "
                    "prototype admission remains disabled"
                )
            if self._active_speaker_provider is not None:
                if paired_turn_capture is None:
                    LOGGER.info(
                        "LR-ASD active-speaker shadow is active: canonical LiveKit user PCM + "
                        "timestamped selected-camera Vision owner/head frames are reused; scores remain "
                        "diagnostic only; active-speaker confirmation and prototype admission "
                        "remain disabled"
                    )
                else:
                    LOGGER.info(
                        "LR-ASD active-speaker shadow is active in historical paired-A/V mode: "
                        "synchronized Pocket3 video + raw paired DJI PCM are captured once by "
                        "GStreamer; scores remain diagnostic only; active-speaker confirmation "
                        "and prototype admission remain disabled"
                    )
            await active_end.wait()
        finally:
            self._cancel_timeout()
            self._sentence_in_progress = _nothing_said
            if operator is not None:
                operator.detach_speaker(operator_speaker)
            if guard_task is not None:
                guard_task.cancel()
            if contested_watch is not None:
                contested_watch.cancel()
            if contested_recovery is not None:
                contested_recovery.close()
            if (
                pre_roll_after_monotonic is not None
                and not has_user_turn
                and not self._follow_up_listening
                and not exit_in_progress
                and not self._shutdown.is_set()
            ):
                self._note_wake_session_without_user_turn()
            if speech_confirm_task is not None and not speech_confirm_task.done():
                # An unconfirmed speech window must not outlive its session.
                speech_confirm_task.cancel()
                await asyncio.gather(speech_confirm_task, return_exceptions=True)
            if wake_ack_task is not None and not wake_ack_task.done():
                wake_ack_task.cancel()
                await asyncio.gather(wake_ack_task, return_exceptions=True)
            output.off("playback_finished", on_playback_finished)
            if handoff is not None:
                output.off("playback_started", on_transport_playback_started)
                handoff.close()
            self.audio.deactivate_session()
            await session.aclose()
            if bridge.conversation.status is ConversationStatus.FAILED:
                self._follow_up_requested_after = None
            if session_output is not output:
                session_output.detach()
            if epoch_output is not None:
                epoch_output.detach()
            if shadow_tasks:
                await asyncio.gather(*tuple(shadow_tasks), return_exceptions=True)
            if turn_capture is not None:
                turn_capture.clear()
            if paired_turn_capture is not None:
                paired_turn_capture.clear()


# System-generation instructions must never be spoken back as a reply.
register_internal_text(_WAKE_ACK_INSTRUCTIONS)


def build_voice_runtime(config: JarvisConfig) -> VoiceRuntimeController:
    if config.wake_model_path is None:
        raise RuntimeError("JARVIS_WAKE_MODEL_PATH is required for Step-2 wake mode")
    if config.speaker_shadow_enabled and not config.vision_enabled:
        raise RuntimeError(
            "JARVIS_SPEAKER_SHADOW_ENABLED requires JARVIS_VISION_ENABLED because "
            "speaker prototype admission must be bound to independent live-owner context"
        )
    if config.active_speaker_shadow_enabled and not config.speaker_shadow_enabled:
        raise RuntimeError(
            "JARVIS_ACTIVE_SPEAKER_SHADOW_ENABLED requires "
            "JARVIS_SPEAKER_SHADOW_ENABLED"
        )
    if (
        config.active_speaker_shadow_enabled
        and config.active_speaker_model_path is None
    ):
        raise RuntimeError(
            "JARVIS_LR_ASD_MODEL_PATH is required when active-speaker shadow is enabled"
        )
    if (
        config.active_speaker_shadow_enabled
        and config.audio_output_wasapi_device is None
    ):
        raise RuntimeError(
            "JARVIS_AUDIO_OUTPUT_WASAPI_DEVICE is required when active-speaker paired "
            "A/V is enabled so the GStreamer AEC graph has an explicit physical render "
            "endpoint"
        )

    predictor = load_livekit_predictor(Path(config.wake_model_path))
    detector = LiveKitWakeDetector(
        predictor,
        threshold=config.wake_threshold,
        debounce_seconds=config.wake_debounce_seconds,
    )

    owner_context_state: OwnerContextState | None = None
    evidence_observer = None
    if config.speaker_shadow_enabled:
        evidence_observer = build_default_owner_context_observer()
        owner_context_state = evidence_observer.state

    active_speaker_visual_buffer: ActiveSpeakerVisualBuffer | None = None
    active_speaker_provider: LrAsdActiveSpeakerProvider | None = None
    active_speaker_audio_capture: InMemorySpeakerTurnCapture | None = None
    active_speaker_av_source: GStreamerPairedAVSource | None = None
    speech_region_detector: SpeechRegionDetector | None = None

    if config.active_speaker_shadow_enabled:
        assert config.active_speaker_model_path is not None
        assert config.audio_output_wasapi_device is not None
        discovered_sources = discover_windows_av_sources()
        if len(discovered_sources) != 1:
            raise RuntimeError(
                "active-speaker shadow requires exactly one physically paired Windows AV "
                f"source; discovered {len(discovered_sources)}"
            )
        active_speaker_audio_capture = InMemorySpeakerTurnCapture(
            max_turn_seconds=config.max_utterance_seconds
        )
        active_speaker_av_source = GStreamerPairedAVSource(
            discovered_sources[0],
            GStreamerPairedAVConfig(
                audio_rate=48_000,
                playback_device_id=config.audio_output_wasapi_device,
            ),
        )
        audio: LocalAudioRuntime | PairedAudioRuntime = PairedAudioRuntime(
            detector,
            av_source=active_speaker_av_source,
            pre_roll_seconds=config.audio_pre_roll_seconds,
            ring_buffer_seconds=config.audio_ring_buffer_seconds,
        )
        if config.audio_input_device is not None:
            LOGGER.info(
                "JARVIS_AUDIO_INPUT_DEVICE is ignored because paired GStreamer DJI PCM "
                "is the canonical microphone source"
            )
        if config.audio_output_device is not None:
            LOGGER.info(
                "JARVIS_AUDIO_OUTPUT_DEVICE is ignored in paired full-duplex mode; "
                "JARVIS_AUDIO_OUTPUT_WASAPI_DEVICE is the canonical render endpoint"
            )

        def on_paired_raw_audio(
            data: bytes,
            sample_rate: int,
            num_channels: int,
            samples_per_channel: int,
            observed_at_monotonic: float,
        ) -> None:
            assert active_speaker_audio_capture is not None
            active_speaker_audio_capture.push_frame(
                data,
                sample_rate=sample_rate,
                num_channels=num_channels,
                samples_per_channel=samples_per_channel,
                observed_at_monotonic=observed_at_monotonic,
            )

        def on_paired_clean_audio(
            data: bytes,
            sample_rate: int,
            num_channels: int,
            samples_per_channel: int,
            observed_at_monotonic: float,
        ) -> None:
            assert isinstance(audio, PairedAudioRuntime)
            audio.feed_clean_pcm(
                data,
                sample_rate=sample_rate,
                num_channels=num_channels,
                samples_per_channel=samples_per_channel,
                observed_at_monotonic=observed_at_monotonic,
            )

        active_speaker_av_source.set_audio_frame_tap(on_paired_raw_audio)
        active_speaker_av_source.set_clean_audio_frame_tap(on_paired_clean_audio)
        active_speaker_visual_buffer = ActiveSpeakerVisualBuffer(
            max_seconds=config.max_utterance_seconds + 1.0
        )
        active_speaker_provider = LrAsdActiveSpeakerProvider(
            config.active_speaker_model_path
        )
        speech_region_detector = LiveKitSileroSpeechRegionDetector()
    else:
        audio = LocalAudioRuntime(
            detector,
            input_device_name=config.audio_input_device,
            output_device_name=config.audio_output_device,
            pre_roll_seconds=config.audio_pre_roll_seconds,
            ring_buffer_seconds=config.audio_ring_buffer_seconds,
        )

    vision_service = (
        build_default_vision_service(
            head_model_path=config.vision_head_model_path,
            evidence_observer=evidence_observer,
            frame_pair_tap=(
                active_speaker_visual_buffer.observe
                if active_speaker_visual_buffer is not None
                else None
            ),
            camera_source=active_speaker_av_source,
        )
        if config.vision_enabled
        else None
    )
    return VoiceRuntimeController(
        config,
        audio,
        vision_service=vision_service,
        owner_context_state=owner_context_state,
        active_speaker_visual_buffer=active_speaker_visual_buffer,
        active_speaker_provider=active_speaker_provider,
        active_speaker_audio_capture=active_speaker_audio_capture,
        active_speaker_av_source=active_speaker_av_source,
        speech_region_detector=speech_region_detector,
    )


async def _run_from_environment() -> None:
    config = JarvisConfig.from_environment()
    configure_logging(config.log_level)
    runtime = build_voice_runtime(config)
    await runtime.run()


def main() -> None:
    try:
        asyncio.run(_run_from_environment())
    except KeyboardInterrupt:
        LOGGER.info("JARVIS voice runtime stopped")


if __name__ == "__main__":
    main()
