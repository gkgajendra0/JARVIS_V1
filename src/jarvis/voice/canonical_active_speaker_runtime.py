"""Canonical user-PCM speaker and active-speaker shadow diagnostics.

The controller keeps speaker identity off the conversation critical path. Each
committed user turn is already submitted as a background task by VoiceRuntimeController;
this specialization trims the canonical PCM once, scores an enrolled CAM++ OWNER
voice template when available, and runs LR-ASD in parallel when enabled.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Callable
from time import monotonic
from typing import Any

from livekit.agents import AgentStateChangedEvent, UserStateChangedEvent
from livekit.agents.llm import FunctionCall

from jarvis.capabilities.runtime import CapabilityRuntime
from jarvis.config import JarvisConfig
from jarvis.conversation import (
    ConversationRole,
    ConversationSession,
    ConversationStatus,
)
from jarvis.identity.speaker_identity import assess_speaker_segment
from jarvis.identity.speaker_shadow import EnrolledSpeakerShadowObserver
from jarvis.identity.speaker_turn import SpeakerTurnAudio
from jarvis.knowledge.research import CurrentResearchService
from jarvis.memory.provider_verified_query import ProviderVerifiedMemoryQueryCoordinator
from jarvis.memory.runtime import MemoryRuntime
from jarvis.voice.capability_tools import LocalReadAgentTools
from jarvis.voice.livekit_session import create_voice_session
from jarvis.voice.memory_tools import MemoryAgentTools
from jarvis.voice.personal_context import (
    PersonalContextAgentTools,
    PersonalContextSession,
)
from jarvis.voice.personal_context_audio import PersonalContextAudioOutput
from jarvis.voice.research_tools import ResearchAgentTools
from jarvis.voice.runtime import VoiceRuntimeController, VoiceRuntimeState
from jarvis.voice.speaker_turn_evidence import (
    SpeakerTurnEvidenceBook,
    UnavailableSpeakerEvidence,
    combine_grouped_speaker_scores,
)
from jarvis.voice.work_tools import WorkAgentTools
from jarvis.work.models import WorkDeliveryKind, WorkState
from jarvis.work.provider_retry import delivery_retry_delay_seconds, provider_retry_hint
from jarvis.work.runtime import WorkRuntime

LOGGER = logging.getLogger(__name__)

# A reply Gemini started for user speech whose transcript is not accepted yet.
# Gemini sends the final input transcript only with turn_complete, which it
# delays until it estimates client playback of that reply has finished (pinned
# livekit-plugins-google 1.8.3, _handle_server_content): seconds for a short
# reply, 20 s or more for a long one (live, 1 Dec 2026: 20.1 s). A reply Jarvis
# is holding (project repair, private verification) waits for it. The wait ends
# when Gemini's turn ends (with or without words, input_speech_stopped); this is
# only the cap for a provider turn that never completes (a stalled connection).
# Then the wake ends normally and nothing held is released.
FINAL_INPUT_WAIT_SECONDS = 120.0
# After held reply work clears, give the released audio this long to start
# before inactivity may end the wake.
PENDING_SETTLE_SECONDS = 1.0
_PENDING_POLL_SECONDS = 0.25

# Bounded follow-up window: time allowed after in-window speech ends for its
# final transcript (observed 0.9-1.2 s) before the wake may close.
FOLLOW_UP_TRANSCRIPT_GRACE = 2.5


class _SessionToolBundle:
    """Combine vision with per-session memory, research, and governed capabilities."""

    def __init__(
        self,
        vision_tools: Any | None,
        conversation_getter: Callable[[], ConversationSession | None],
        *,
        memory_runtime: MemoryRuntime | None,
        memory_query_coordinator: ProviderVerifiedMemoryQueryCoordinator | None,
        research_service: CurrentResearchService | None,
        research_result_observer: Callable[[dict[str, object]], None] | None = None,
        capability_runtime: CapabilityRuntime | None,
        work_runtime: WorkRuntime | None = None,
        personal_context_getter: Callable[[], PersonalContextSession | None]
        | None = None,
        project_turns_getter: Callable[[], Any] | None = None,
        memory_receipts_getter: Callable[[], Any] | None = None,
        speaker_evidence_getter: Callable[[], Any] | None = None,
        request_binding_getter: Callable[[], Any] | None = None,
    ) -> None:
        self._project_turns_getter = project_turns_getter or (lambda: None)
        self._speaker_evidence_getter = speaker_evidence_getter or (lambda: None)
        self._request_binding_getter = request_binding_getter or (lambda: None)
        self._memory_receipts_getter = memory_receipts_getter or (lambda: None)
        self._vision_tools = vision_tools
        self._conversation_getter = conversation_getter
        self._memory_runtime = memory_runtime
        self._memory_query_coordinator = memory_query_coordinator
        self._research_service = research_service
        self._research_result_observer = research_result_observer
        self._capability_runtime = capability_runtime
        self._work_runtime = work_runtime
        self._personal_context_getter = personal_context_getter or (lambda: None)

    @property
    def tools(self) -> list:
        tools = list(self._vision_tools.tools) if self._vision_tools is not None else []
        conversation = self._conversation_getter()
        if conversation is None:
            return tools
        project_turns = self._project_turns_getter()
        if project_turns is not None:
            from jarvis.voice.project_voice import VoiceProjectTools

            tools.extend(VoiceProjectTools(project_turns).tools)
        if self._memory_runtime is not None:
            personal = self._personal_context_getter()
            tools.extend(
                MemoryAgentTools(
                    self._memory_runtime.service,
                    conversation,
                    semantic_query_coordinator=self._memory_query_coordinator,
                    personal_context=personal,
                    receipts=self._memory_receipts_getter(),
                    speaker_evidence=self._speaker_evidence_getter(),
                    request_binding=self._request_binding_getter(),
                ).tools
            )
            if personal is not None:
                tools.extend(PersonalContextAgentTools(personal).tools)
        if self._research_service is not None:
            tools.extend(
                ResearchAgentTools(
                    self._research_service,
                    conversation,
                    result_observer=self._research_result_observer,
                ).tools
            )
        if self._capability_runtime is not None:
            tools.extend(
                LocalReadAgentTools(self._capability_runtime, conversation).tools
            )
        if self._work_runtime is not None:
            tools.extend(WorkAgentTools(self._work_runtime, conversation).tools)
        return tools


def _user_turn_text(conversation, turn_id) -> str | None:
    """Text of an accepted user turn (recent turns first), for echo checks."""
    for turn in reversed(conversation.turns):
        if turn.turn_id == turn_id:
            return turn.text if turn.role is ConversationRole.USER else None
    return None


def personal_speech_finished(personal, project_turns, handle, *, provider) -> None:
    """A speech handle of a personal-context session finished.

    A protected (personal facts released) session retires after its answer
    was heard, or at once when the owner barged in. A response the PROJECT gate
    withheld before any audio is neither: the project repair answers the same
    utterance under the same personal permit, so it must not retire the session.
    """
    if project_turns is not None and project_turns.response_withheld(handle):
        return
    # Gemini's automatic tool follow-up has a SEPARATE handle.
    # The completed tool/preamble handle is not the final answer.
    if provider == "gemini" and any(
        isinstance(item, FunctionCall) for item in handle.chat_items
    ):
        return
    if handle.interrupted:
        if personal.protected:
            personal.close()
        return
    personal.response_finished()


PRIVATE_RELEASE_WATCH_SECONDS = 10.0


async def _note_learning_disclosure(receipts, session_id, delivery):
    """A learning follow-up names owner facts (a clarification about a plan
    or item): once delivered it counts as private context."""
    delivered = await delivery
    if delivered and receipts is not None:
        receipts.mark_disclosed(session_id)
    return delivered


class CanonicalActiveSpeakerRuntimeController(VoiceRuntimeController):
    """Run CAM++ + LR-ASD shadow analysis on one canonical microphone timeline."""

    def __init__(
        self,
        *args: Any,
        speaker_shadow_observer: EnrolledSpeakerShadowObserver | None = None,
        memory_runtime: MemoryRuntime | None = None,
        memory_query_coordinator: ProviderVerifiedMemoryQueryCoordinator | None = None,
        research_service: CurrentResearchService | None = None,
        research_result_observer: Callable[[dict[str, object]], None] | None = None,
        capability_runtime: CapabilityRuntime | None = None,
        work_runtime: WorkRuntime | None = None,
        routing_runtime=None,
        semantic_session_factory=None,
        semantic_producer=None,
        semantic_authorization_binding=None,
        semantic_on_applied=None,
        semantic_on_applied_factory=None,
        semantic_accepted_plan_epoch=None,
        semantic_topic_resume_enabled=False,
        topic_continuity_factory=None,
        project_memory=None,
        voice_session_observer=None,
        automatic_learning: bool = True,
        **kwargs: Any,
    ) -> None:
        # Isolated opt-in only (jarvis.voice.project_voice_lab); None in normal Jarvis.
        if project_memory is not None and (
            memory_runtime is None or capability_runtime is None
        ):
            raise ValueError(
                "project voice memory requires canonical memory and authority"
            )
        if voice_session_observer is not None and not callable(voice_session_observer):
            raise TypeError("voice_session_observer must be callable")
        self._project_memory = project_memory
        self._project_turns = None
        original_session_factory = kwargs.pop("session_factory", create_voice_session)
        self._session_conversation: ConversationSession | None = None
        self._user_is_speaking = False
        self._session_ready_for_inactivity = False
        self._agent_state = "unavailable"
        self._live_session: Any | None = None
        self._personal_context: PersonalContextSession | None = None
        self._personal_learning = None
        # What memory verifiably did per owner turn (explicit tools and
        # automatic learning): the basis for every memory confirmation.
        from jarvis.memory.memory_receipts import MemoryReceipts

        self._memory_receipts = MemoryReceipts()
        self._learning_authority = None
        self._learning_grant = None
        self._learning_start_attempted = False
        # Isolated opt-in only (project_voice_lab --personal-context): keep the
        # learning session's question-bound read authority but never start the
        # automatic learning worker, so nothing is written mid-conversation.
        if type(automatic_learning) is not bool:
            raise TypeError("automatic_learning must be bool")
        self._automatic_learning = automatic_learning
        self._semantic_context_attachment = None
        if topic_continuity_factory is not None and (
            not callable(topic_continuity_factory)
            or memory_runtime is None
            or capability_runtime is None
        ):
            raise ValueError(
                "topic continuity requires canonical memory, authority and factory"
            )
        if semantic_session_factory is not None:
            if not callable(semantic_session_factory):
                raise TypeError("semantic_session_factory must be callable")
            if any(
                value is not None
                for value in (
                    semantic_producer,
                    semantic_authorization_binding,
                    semantic_on_applied,
                    semantic_on_applied_factory,
                    semantic_accepted_plan_epoch,
                )
            ):
                raise ValueError("choose semantic session factory or direct components")
            if memory_runtime is None or capability_runtime is None:
                raise ValueError(
                    "Semantic voice requires canonical memory and authority"
                )
        if type(semantic_topic_resume_enabled) is not bool:
            raise TypeError("semantic_topic_resume_enabled must be a bool")
        if semantic_topic_resume_enabled and (
            memory_runtime is None or capability_runtime is None
        ):
            raise ValueError(
                "Topic resumption requires canonical memory and capability authority"
            )
        if semantic_on_applied is not None and semantic_on_applied_factory is not None:
            raise ValueError(
                "choose one semantic commit callback or per-session factory"
            )
        if semantic_on_applied_factory is not None and not callable(
            semantic_on_applied_factory
        ):
            raise TypeError("semantic_on_applied_factory must be callable")
        if (
            semantic_on_applied is not None or semantic_on_applied_factory is not None
        ) and (semantic_producer is None or not callable(semantic_accepted_plan_epoch)):
            raise ValueError(
                "Checkpoint persistence requires authorized producer and "
                "accepted-turn plan epoch capture"
            )
        if (semantic_producer is None) != (semantic_authorization_binding is None):
            raise ValueError(
                "Semantic voice requires both an authorized producer and owner binding"
            )
        if semantic_producer is not None and (
            memory_runtime is None or capability_runtime is None
        ):
            raise ValueError(
                "Semantic voice requires canonical encrypted memory and capability authority"
            )
        if (
            args
            and args[0].personal_context_mode == "apply"
            and (memory_runtime is None or capability_runtime is None)
        ):
            raise ValueError(
                "Personal context APPLY requires canonical memory and capability authority"
            )

        def capture_session(config: JarvisConfig):
            continuity = (
                topic_continuity_factory()
                if topic_continuity_factory is not None
                else None
            )
            if continuity is not None and (
                config.personal_context_mode != "apply"
                or continuity.store is not memory_runtime.topic_checkpoints
            ):
                raise PermissionError(
                    "topic continuity requires canonical protected memory"
                )
            session, bridge = original_session_factory(config)
            self._live_session = session
            self._short_speech_recovery_pending = False
            # Speaker evidence per accepted transcript (owner/non-owner/unknown).
            # Registered before project history and learning observe the turn.
            evidence = None
            if (
                self._speaker_shadow_observer is not None
                and self._session_purpose == "conversation"
            ):
                evidence = SpeakerTurnEvidenceBook(
                    threshold=config.speaker_owner_min_cosine,
                    enforce=config.speaker_evidence_enforcement,
                    follow_up=self._follow_up_listening,
                )
                bridge.add_accepted_turn_observer(evidence.observe_turn)
                bridge.add_close_observer(evidence.close)
            self._speaker_evidence = evidence
            # What private reads and history saving check: the session's book,
            # or, with enforcement but no scores, one that authorizes nothing.
            owner_evidence = (
                evidence
                if evidence is not None or not config.speaker_evidence_enforcement
                else UnavailableSpeakerEvidence()
            )
            self._owner_evidence = owner_evidence
            # Per conversation: when the reply to an owner turn is over, and
            # which owner turn a tool chain acts for (request binding).
            from livekit.agents.voice.agent_activity import _SpeechHandleContextVar

            from jarvis.memory.reply_settlement import ReplySettlement

            settlement = ReplySettlement(
                speech_feed=True,
                activity_epoch=lambda: bridge.conversation.user_activity_epoch,
                speech_owner=lambda: _SpeechHandleContextVar.get(None),
            )
            self._reply_settlement = settlement
            bridge.add_accepted_turn_observer(settlement.observe)
            bridge.add_close_observer(settlement.close)
            awaiting_input: dict[int, float] = {}
            self._awaiting_input = awaiting_input
            self._outside_window_epochs = set()
            self._pending_cleared_at = None

            def transcribed_activity():
                # A late transcript belongs to the request Gemini answered
                # first, not to speech that began while it was delayed.
                book = getattr(self, "_request_audio", None)
                return book.next_answered() if book is not None else None

            bridge.user_turn_activity = transcribed_activity

            def final_input_arrived(turn):
                if turn.role is not ConversationRole.USER:
                    return
                epoch = getattr(turn, "user_activity_epoch", None)
                book = getattr(self, "_request_audio", None)
                pending = (
                    set(book.pending_epochs())
                    if book is not None and book.frozen
                    else None
                )
                for waiting in list(awaiting_input):
                    if (
                        pending is None
                        and (epoch is None or waiting <= epoch)
                        or pending is not None
                        and (waiting == epoch or waiting not in pending)
                    ):
                        awaiting_input.pop(waiting, None)

            def rearm_after_held_reply(turn):
                # The final transcript is in. The base runtime stops the timer
                # for an accepted user item; if the reply to it is not heard
                # (withheld, or it played before the transcript arrived), the
                # wake must still end on inactivity once held work is over.
                if turn.role is not ConversationRole.USER:
                    return
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return

                def check():
                    if self._live_session is not session or self._standby_requested:
                        return
                    if self._reply_pending():
                        self._pending_seen = True  # settle before expiry
                        loop.call_later(_PENDING_POLL_SECONDS, check)
                        return
                    if self._agent_state == "listening" and not self._user_is_speaking:
                        self._arm_timeout(config.follow_up_timeout_seconds)

                loop.call_later(PENDING_SETTLE_SECONDS, check)

            bridge.add_accepted_turn_observer(final_input_arrived)
            bridge.add_accepted_turn_observer(rearm_after_held_reply)

            attached_turn_end = weakref.WeakSet()

            def provider_turn_complete(_event=None):
                identity = None
                # Gemini's turn is over (the pinned plugin emits
                # input_speech_stopped from _mark_current_generation_done, on
                # turn_complete); the final transcript, if Gemini heard words,
                # follows at once. With none (noise answered), nothing more
                # will come: stop waiting for it after a short grace.
                book = getattr(self, "_request_audio", None)
                if book is not None and book.frozen:
                    try:
                        native = session.current_agent.realtime_llm_session
                        for _ in range(4):
                            inner = getattr(native, "inner", None)
                            if inner is None:
                                break
                            native = inner
                        generation = getattr(native, "_current_generation", None)
                        identity = getattr(generation, "input_id", None)
                    except Exception:  # noqa: BLE001 - no identity: never retire another request
                        identity = None
                    completed = book.turn_complete(input_id=identity)
                else:
                    completed = (
                        book.turn_complete()
                        if book is not None
                        else (
                            (next(iter(awaiting_input)), None)
                            if awaiting_input
                            else None
                        )
                    )
                if completed is None:
                    return
                epoch, token = completed
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return

                def expire():
                    # The final input, if any, was delivered synchronously by
                    # the pinned provider after its turn-end event. Never let
                    # this delayed cleanup touch a later request or wake.
                    if self._live_session is not session:
                        return
                    if (
                        book is not None
                        and book.frozen
                        and bridge.has_deferred_lab_input(identity)
                    ):
                        return  # the existing follow-up grace owns this final
                    if book is None or book.drop_completed(epoch, token):
                        awaiting_input.pop(epoch, None)

                loop.call_later(PENDING_SETTLE_SECONDS, expire)

            def attach_turn_end(_event=None):
                # The realtime session exists once the agent runs, and a model
                # handoff replaces it mid-wake: attach to each one once.
                try:
                    rt = session.current_agent.realtime_llm_session
                except Exception:  # noqa: BLE001 - not running yet
                    return
                if rt is None or rt in attached_turn_end:
                    return
                attached_turn_end.add(rt)
                rt.on("input_speech_stopped", provider_turn_complete)

            session.on("agent_state_changed", attach_turn_end)
            session.on("speech_created", attach_turn_end)
            bridge.add_close_observer(awaiting_input.clear)
            self._window_deadline = None
            self._window_activity_admission = {}
            self._window_grace_until = 0.0
            self._window_speech = False
            self._last_user_in_window = True
            self._last_user_turn_id = None
            if voice_session_observer is not None:
                voice_session_observer(session, bridge)
            if getattr(session, "_jarvis_integrated_lab", False):
                bridge.lab_input_grace = FOLLOW_UP_TRANSCRIPT_GRACE
            # Only owner conversation sessions use project memory. System
            # sessions (startup/status/work-delivery speech, update approval)
            # never save turns to, or receive context from, project history.
            project_memory = self._project_memory
            if (
                project_memory is not None
                and self._session_purpose == "conversation"
                and project_memory.available()
            ):
                # Blocking tool behaviour first: fails closed before any audio.
                project_memory.configure_realtime_model(session.llm)
                project_turns = project_memory.session(bridge.conversation)
                project_turns.bind_session(session)
                project_turns.bind_injection_registry(bridge.register_restored_context)

                def retire_after_forget():
                    # The live model context still holds forgotten words; end
                    # this wake so the next one starts from the cleaned archive.
                    if self._live_session is session and self._active_end is not None:
                        LOGGER.info("Wake session ended after a project-history forget")
                        self._active_end.set()

                project_turns.bind_retire(retire_after_forget)
                bind_evidence = getattr(project_turns, "bind_speaker_evidence", None)
                if callable(bind_evidence):
                    bind_evidence(owner_evidence)
                bind_binding = getattr(project_turns, "bind_request_binding", None)
                if callable(bind_binding):
                    bind_binding(settlement)
                # A reply Gemini transcribed but never voiced is replayed once
                # through scripted TTS, only if this gate approves it.
                recovery = getattr(bridge, "silent_audio_recovery", None)
                bind_unplayed = getattr(recovery, "bind_unplayed_turn_policy", None)
                if callable(bind_unplayed):
                    bind_unplayed(
                        allow=project_turns.allow_unplayed_reply,
                        replayed=project_turns.observe_replayed,
                        fallback=project_turns.speak_text,
                    )
                session.on("speech_created", project_turns.observe_speech)
                # Gemini paid fallback / free recovery / fresh-session recovery
                # replace the model mid-wake: the new model gets the same
                # blocking tools and the project context this session holds.
                handoff = getattr(bridge, "gemini_handoff", None)
                if handoff is not None:
                    handoff.add_model_configurer(
                        project_memory.configure_realtime_model
                    )
                    handoff.add_context_provider(
                        project_turns.handoff_context_items,
                        project_turns.observe_transport_switch,
                    )
                self._project_turns = project_turns
                project_turns.final_input_deadline = self._final_input_deadline
                bridge.add_accepted_turn_observer(project_turns.observe_turn)
                bridge.add_close_observer(project_turns.close)
                # Current project's recent history, once per wake session.
                project_turns.start_preload()
            else:
                project_turns = None
                self._project_turns = None
            self._session_conversation = bridge.conversation
            self._user_is_speaking = False
            self._session_ready_for_inactivity = False
            self._agent_state = "unavailable"
            if config.personal_context_mode == "apply":
                if memory_runtime is None or capability_runtime is None:
                    raise ValueError(
                        "Personal context APPLY requires canonical memory and capability authority"
                    )

                def retire_personal():
                    if self._live_session is session and self._active_end is not None:
                        if personal.retirement_reason in {
                            "response_completed",
                            "user_activity",
                        } and self._follow_up_earned(config):
                            self._follow_up_requested_after = monotonic()
                        LOGGER.info(
                            "Personal context session retired | reason=%s",
                            personal.retirement_reason,
                        )
                        self._active_end.set()

                def personal_busy(busy):
                    if self._live_session is not session:
                        return
                    if busy:
                        self._cancel_timeout()
                    else:
                        self._arm_timeout(config.follow_up_timeout_seconds)

                personal = PersonalContextSession(
                    conversation=bridge.conversation,
                    retrieval=memory_runtime.retrieval,
                    authority=capability_runtime,
                    retire=retire_personal,
                    busy_changed=personal_busy,
                    learning_authority=(
                        continuity.authority
                        if continuity is not None
                        else capability_runtime.personal_learning_authority
                        if continuity is not None
                        or config.personal_learning_mode == "apply"
                        else None
                    ),
                    learning_grant=continuity.grant
                    if continuity is not None
                    else self._learning_grant,
                    topic_checkpoints=(
                        memory_runtime.topic_checkpoints
                        if semantic_topic_resume_enabled or continuity is not None
                        else None
                    ),
                    topic_continuity=continuity,
                    speaker_evidence=owner_evidence,
                    request_binding=settlement,
                )
                personal.bind_voice_session(session)
                self._personal_context = personal
                if project_turns is not None:
                    # Replies built from released personal facts are not saved
                    # to project history (question-bound permit).
                    personal.add_release_observer(
                        project_turns.observe_personal_release
                    )
                bridge.add_accepted_turn_observer(personal.observe_turn)
                bridge.add_close_observer(personal.close)
            else:
                personal = None
                self._personal_context = None
            # Any session purpose: a session without speaker scores (system
            # sessions have none) never learns while enforcement is on.
            learning_blocked = config.speaker_evidence_enforcement and evidence is None
            if (
                learning_blocked
                and self._personal_learning is not None
                and self._session_purpose == "conversation"
            ):
                # Fail closed: enforcement asked for owner-only learning but no
                # speaker scores are available, so nothing is learned.
                LOGGER.warning(
                    "Automatic memory paused | reason=speaker_evidence_unavailable | "
                    "speaker enforcement is on but the enrolled-speaker model or "
                    "template is not loaded; explicit memory tools still work"
                )
            if (
                self._personal_learning is not None
                and self._learning_grant is not None
                and not learning_blocked
            ):
                bridge.add_accepted_turn_observer(
                    self._personal_learning.bind(
                        bridge.conversation,
                        self._learning_grant,
                        speaker_evidence=evidence,
                        reply_settlement=settlement,
                    )
                )
                if self._session_purpose == "conversation":
                    self._attach_learning_follow_up(session, bridge)
            if (
                self._memory_runtime is not None
                and self._session_purpose == "conversation"
            ):
                # With or without automatic learning: explicit memory tools
                # record their results too.
                self._attach_memory_claim_check(session, bridge)
            if owner_evidence is not None and owner_evidence.enforcing:
                self._attach_private_disclosure_guard(session, bridge, owner_evidence)
                self._attach_private_output_gate(
                    session, bridge, owner_evidence, settlement
                )
            bridge.add_accepted_turn_observer(self._note_window_turn)
            # Explicit opt-in only. No model dispatch, memory persistence, or
            # model-visible release without a separately provided, trusted gate.
            # The bridge closes and invalidates this state on session retirement.
            if semantic_producer is not None or semantic_session_factory is not None:
                if config.personal_context_mode != "apply":
                    raise PermissionError(
                        "Semantic voice requires protected personal context APPLY"
                    )
                from jarvis.voice.semantic_context_bridge import (
                    attach_semantic_voice_context,
                    resolve_session_commit_callback,
                    resolve_session_components,
                )

                if semantic_session_factory is not None:
                    components = resolve_session_components(
                        bridge.conversation, factory=semantic_session_factory
                    )
                    producer = components.producer
                    binding = components.authorization_binding
                    applied = components.on_applied
                    plan_epoch = components.accepted_plan_epoch
                    semantic_timeout = components.timeout_seconds
                else:
                    producer = semantic_producer
                    binding = semantic_authorization_binding
                    applied = resolve_session_commit_callback(
                        bridge.conversation,
                        direct=semantic_on_applied,
                        factory=semantic_on_applied_factory,
                    )
                    plan_epoch = semantic_accepted_plan_epoch
                    semantic_timeout = 5.0
                self._semantic_context_attachment = attach_semantic_voice_context(
                    bridge,
                    producer=producer,
                    authorization_binding=binding,
                    on_applied=applied,
                    accepted_plan_epoch=plan_epoch,
                    timeout_seconds=semantic_timeout,
                )
            else:
                self._semantic_context_attachment = None
            if work_runtime is not None:
                work_runtime.set_interactive_brain_active(False)

            def sync_interactive_brain_gate() -> None:
                if work_runtime is None:
                    return
                interactive = self._user_is_speaking or self._agent_state in {
                    "thinking",
                    "speaking",
                }
                work_runtime.set_interactive_brain_active(interactive)

            def track_agent_state(event: AgentStateChangedEvent) -> None:
                if self._live_session is not session:
                    return
                self._agent_state = event.new_state
                sync_interactive_brain_gate()
                LOGGER.info(
                    "Voice agent state changed: %s -> %s",
                    event.old_state,
                    event.new_state,
                )
                if self._standby_requested:
                    return
                if event.new_state == "speaking":
                    self._speaking_epoch = bridge.conversation.user_activity_epoch
                if event.new_state in {"thinking", "speaking"}:
                    self._cancel_timeout()
                    return
                if event.new_state != "listening":
                    return
                project = getattr(self, "_project_turns", None)
                pending_repair = getattr(project, "reply_pending", None)
                if event.old_state == "speaking" and not (
                    callable(pending_repair) and pending_repair()
                ):
                    # A reply was heard: nothing is held for the transcript of
                    # the speech it answered, so a final input that never comes
                    # does not keep the wake open. A newer request (speech that
                    # began while it played) is still awaited.
                    # A context-withheld reply can also reach this state when
                    # LiveKit cancels its interrupted handle. Its unfinished
                    # request still belongs to the bounded repair wait.
                    heard = getattr(self, "_speaking_epoch", None)
                    for epoch in [
                        e
                        for e in self._awaiting_input
                        if heard is not None and e <= heard
                    ]:
                        self._awaiting_input.pop(epoch, None)

                self._session_ready_for_inactivity = True
                has_user_turn = any(
                    turn.role is ConversationRole.USER
                    for turn in bridge.conversation.turns
                )
                if config.follow_up_window_bounded and self._window_reopens():
                    # Session ready, or Jarvis finished replying to speech that
                    # began inside the window: a fresh full window.
                    self._window_deadline = asyncio.get_running_loop().time() + (
                        config.follow_up_timeout_seconds
                        if has_user_turn or self._follow_up_listening
                        else config.initial_request_timeout_seconds
                    )
                    self._window_grace_until = 0.0
                self._arm_timeout(
                    config.follow_up_timeout_seconds
                    if has_user_turn or self._follow_up_listening
                    else config.initial_request_timeout_seconds
                )

            def track_user_activity(event: UserStateChangedEvent) -> None:
                if self._live_session is not session or self._standby_requested:
                    return
                LOGGER.info(
                    "Voice user state changed: %s -> %s",
                    event.old_state,
                    event.new_state,
                )
                if event.new_state == "speaking":
                    admitted = not self._window_closed() or (
                        self._agent_state == "speaking" and self._window_reopens()
                    )
                    if bridge.conversation.status is ConversationStatus.ACTIVE:
                        bridge.conversation.begin_user_activity()
                        epoch = bridge.conversation.user_activity_epoch
                        self._window_activity_admission[epoch] = admitted
                        while len(self._window_activity_admission) > 256:
                            self._window_activity_admission.pop(
                                next(iter(self._window_activity_admission))
                            )
                        book = getattr(self, "_request_audio", None)
                        if book is not None:
                            # Speech after Gemini began answering is a new
                            # request: it ends the kept audio of older ones.
                            book.onset(bridge.conversation.user_activity_epoch)
                            if book.frozen:
                                bridge.flush_lab_input()
                        if personal is not None:
                            personal.observe_activity()
                        if project_turns is not None:
                            project_turns.observe_activity()
                    self._user_is_speaking = True
                    sync_interactive_brain_gate()
                    if config.follow_up_window_bounded and not admitted:
                        # Started after the window closed: it does not hold the
                        # wake open (TV/background, or speech the owner can
                        # repeat after the wake word).
                        LOGGER.info(
                            "Speech began after the follow-up window closed; "
                            "it does not hold the wake open"
                        )
                        outside = self._outside_window_epochs
                        outside.add(bridge.conversation.user_activity_epoch)
                        while len(outside) > 64:
                            outside.discard(min(outside))
                        return
                    self._window_speech = True
                    self._cancel_timeout()
                    return
                if event.new_state != "listening":
                    return

                self._user_is_speaking = False
                sync_interactive_brain_gate()
                book = getattr(self, "_request_audio", None)
                if book is not None:
                    book.speech_ended()
                    if book.frozen:
                        bridge.flush_lab_input()
                if config.follow_up_window_bounded and self._window_speech:
                    # Speech that began inside the window may end after it:
                    # leave time for its final transcript to arrive.
                    self._window_speech = False
                    self._window_grace_until = (
                        asyncio.get_running_loop().time() + FOLLOW_UP_TRANSCRIPT_GRACE
                    )
                if not self._session_ready_for_inactivity:
                    return
                has_user_turn = any(
                    turn.role is ConversationRole.USER
                    for turn in bridge.conversation.turns
                )
                timeout = (
                    config.follow_up_timeout_seconds
                    if has_user_turn or self._follow_up_listening
                    else config.initial_request_timeout_seconds
                )
                self._arm_timeout(timeout)

            def clear_live_session(event) -> None:
                del event
                if self._live_session is session:
                    if personal is not None:
                        personal.close()
                    self._personal_context = None
                    if project_turns is not None:
                        project_turns.close()
                    self._project_turns = None
                    self._live_session = None
                    self._agent_state = "unavailable"
                    self._user_is_speaking = False
                    if work_runtime is not None:
                        work_runtime.set_interactive_brain_active(False)

            def track_speech(event):
                provider_initiated = not getattr(event, "user_initiated", True)
                input_id = None
                if provider_initiated:
                    # Pinned native adapter creates the input ID before
                    # speech_created and publishes it on its final transcript.
                    try:
                        native = session.current_agent.realtime_llm_session
                        for _ in range(4):
                            inner = getattr(native, "inner", None)
                            if inner is None:
                                break
                            native = inner
                        generation = getattr(native, "_current_generation", None)
                        input_id = getattr(generation, "input_id", None)
                    except Exception:  # noqa: BLE001 - unsupported transport
                        input_id = None
                settlement.speech_started(
                    handle=event.speech_handle, provider_input_id=input_id
                )
                if provider_initiated:
                    self._provider_reply_started(bridge.conversation, settlement)

                def finished(handle):
                    settlement.speech_finished(
                        tool_call=any(
                            isinstance(item, FunctionCall) for item in handle.chat_items
                        ),
                        interrupted=bool(handle.interrupted),
                        handle=handle,
                    )
                    if personal is None or self._live_session is not session:
                        return
                    personal_speech_finished(
                        personal, project_turns, handle, provider=config.ai_provider
                    )

                event.speech_handle.add_done_callback(finished)

            session.on(
                "function_tools_executed",
                lambda _event: settlement.tool_started(existing_only=True),
            )

            session.on("agent_state_changed", track_agent_state)
            session.on("user_state_changed", track_user_activity)
            session.on("close", clear_live_session)
            session.on("speech_created", track_speech)
            return session, bridge

        super().__init__(*args, session_factory=capture_session, **kwargs)
        self._speaker_shadow_observer = speaker_shadow_observer
        self._speaker_evidence: SpeakerTurnEvidenceBook | None = None
        self._owner_evidence = None
        self._awaiting_input: dict[int, float] = {}
        self._outside_window_epochs: set[int] = set()
        self._pending_seen = False
        self._pending_cleared_at: float | None = None
        self._speaking_epoch: int | None = None
        self._reply_settlement = None
        self.private_wakes_ended = 0
        self._private_output_gate = None
        self._window_deadline: float | None = None
        self._window_activity_admission: dict[int, bool] = {}
        self._window_grace_until = 0.0
        self._window_speech = False
        self._last_user_in_window = True
        self._last_user_turn_id: str | None = None
        self._memory_runtime = memory_runtime
        if memory_query_coordinator is not None and memory_runtime is None:
            raise ValueError(
                "memory_query_coordinator requires an active memory runtime"
            )
        self._memory_query_coordinator = memory_query_coordinator
        self._research_service = research_service
        self._research_result_observer = research_result_observer
        self._capability_runtime = capability_runtime
        self._work_runtime = work_runtime
        self._routing_runtime = routing_runtime
        if (
            memory_runtime is not None
            or research_service is not None
            or capability_runtime is not None
            or work_runtime is not None
        ):
            self._vision_tools = _SessionToolBundle(
                self._vision_tools,
                lambda: self._session_conversation,
                memory_runtime=memory_runtime,
                memory_query_coordinator=memory_query_coordinator,
                research_service=research_service,
                research_result_observer=research_result_observer,
                capability_runtime=capability_runtime,
                work_runtime=work_runtime,
                personal_context_getter=lambda: self._personal_context,
                memory_receipts_getter=lambda: self._memory_receipts,
                project_turns_getter=lambda: self._project_turns,
                speaker_evidence_getter=lambda: self._owner_evidence,
                request_binding_getter=lambda: self._reply_settlement,
            )

    async def _before_conversation_session(self) -> str | None:
        # First wake after a Windows lock/unlock: bounded wait for a fresh
        # Hello grant. On failure this wake is ordinary voice, and says so.
        memory = self._project_memory
        if memory is None:
            return None
        try:
            return await memory.prepare_wake()
        except Exception as exc:  # noqa: BLE001 - never blocks ordinary voice
            LOGGER.warning(
                "Project memory wake preparation failed | error=%s", type(exc).__name__
            )
            return None

    async def _validate_gemini_handoff(self, bridge):
        if (
            not await super()._validate_gemini_handoff(bridge)
            or self._session_conversation is not bridge.conversation
        ):
            return False
        # Ordinary voice can outlive the memory timer. OS/authority revocation
        # still blocks the transport; protected restores keep their own permit.
        if self._learning_grant is not None and self._learning_authority is not None:
            try:
                state = await asyncio.to_thread(
                    self._learning_authority.validate, self._learning_grant
                )
            except Exception:  # noqa: BLE001 - unavailable continuity fails closed
                return False
            if state.status not in {"active", "expired"}:
                return False
        personal = self._personal_context
        return personal is None or await personal.validate_transport_restore()

    def _session_audio_output(self, bridge, output):
        personal = self._personal_context
        inner_detach = None
        if personal is not None and bridge.conversation is self._session_conversation:
            output = PersonalContextAudioOutput(output, personal)
            inner_detach = output.detach
        project_turns = self._project_turns
        if (
            project_turns is not None
            and bridge.conversation is self._session_conversation
        ):
            from jarvis.voice.project_voice_audio import ProjectAudioGate

            output = ProjectAudioGate(output, project_turns, inner_detach=inner_detach)
        return output

    @staticmethod
    def _work_delivery_text(kind: WorkDeliveryKind, message: str) -> str:
        normalized = " ".join(message.split())
        if kind is WorkDeliveryKind.OWNER_INPUT:
            return f"Sir, I need your input on a background task. {normalized}"
        if kind is WorkDeliveryKind.FAILURE:
            return f"Sir, a background task failed. {normalized}"
        return f"Sir, {normalized}"

    @staticmethod
    def _work_delivery_is_current(kind: WorkDeliveryKind, state: WorkState) -> bool:
        """Only speak a durable notification while its underlying state is current."""

        if kind is WorkDeliveryKind.OWNER_INPUT:
            return state is WorkState.WAITING_FOR_OWNER
        if kind is WorkDeliveryKind.RESOURCE_BLOCKER:
            return state in {
                WorkState.WAITING_RESOURCE,
                WorkState.WAITING_DEPENDENCY,
                WorkState.WAITING_UNTIL,
            }
        if kind is WorkDeliveryKind.PROGRESS:
            return not state.terminal
        if kind is WorkDeliveryKind.COMPLETION:
            return state is WorkState.COMPLETED
        if kind is WorkDeliveryKind.FAILURE:
            return state is WorkState.FAILED
        return True

    async def _run_owner_input_interaction(
        self,
        *,
        work_id: str,
        question: str,
    ) -> bool:
        """Open one bounded proactive conversation for an exact waiting WorkItem.

        Work/DBOS remains the durable owner-input truth. This method owns only the
        voice transport: it asks the pending question, leaves the microphone active,
        and exposes only answer-or-cancel Work tools bound to the waiting WorkItem. The
        shared speech lease is held by the caller for the entire session, so no second
        JARVIS producer can write to the physical output concurrently.
        """

        runtime = self._work_runtime
        if runtime is None:
            raise RuntimeError("owner-input interaction requires WorkRuntime")

        normalized_question = " ".join(question.split())
        if not normalized_question:
            raise ValueError("owner-input question must not be empty")

        owner_input_submitted = asyncio.Event()

        def session_tools(conversation: ConversationSession) -> list:
            work_tools = WorkAgentTools(
                runtime,
                conversation,
                bound_owner_input_work_id=work_id,
                on_bound_owner_input_submitted=lambda _work: (
                    owner_input_submitted.set()
                ),
            )
            return [
                work_tools.continue_background_work,
                work_tools.cancel_background_work,
            ]

        def owner_input_resolved() -> bool:
            return owner_input_submitted.is_set()

        instructions = (
            "JARVIS has proactively opened this voice interaction because one exact "
            "background WorkItem is waiting for the owner's input. Ask the owner the "
            "pending question below naturally and concisely, preserving every concrete "
            "fact, option, identifier, number, and required action. Then stop and listen; "
            "the owner does not need to say the wake word. Interpret short or imperfect "
            "speech transcription in the context of this exact question. If the answer "
            "is genuinely ambiguous, ask one concise clarification and keep listening. "
            "When the owner clearly answers, call continue_background_work. If the owner "
            "instead clearly asks to cancel or stop this exact pending task, call "
            "cancel_background_work. Both tools are already deterministically bound to "
            "the correct WorkItem, so do not invent or target another work ID. After one "
            "tool succeeds, acknowledge briefly and do not start, reprioritize, or modify "
            "any other work. Pending question: " + normalized_question
        )

        try:
            await self._run_one_session_owned(
                initial_instructions=instructions,
                initial_prompt_label="owner input prompt",
                session_tool_factory=session_tools,
                completion_predicate=owner_input_resolved,
                completion_label=f"owner input for {work_id}",
            )
        finally:
            self._cancel_timeout()
            self._active_end = None
            if not self._shutdown.is_set():
                self._state = VoiceRuntimeState.IDLE

        return owner_input_submitted.is_set()

    async def _deliver_pending_work(self) -> None:
        """Speak durable Work notifications only at an exclusive idle boundary.

        Realtime AgentSession output owns the physical speaker for the whole
        conversation. Background lifecycle speech therefore stays queued until no
        live session exists, then temporarily suspends wake detection while a
        short realtime-model session speaks it. This prevents two JARVIS producers
        from interleaving frames on the same MediaDevices output and prevents
        JARVIS from hearing its own notification as a fresh user/wake utterance.
        """

        while not self._shutdown.is_set():
            runtime = self._work_runtime
            output = self.audio.output
            idle_boundary = (
                runtime is not None
                and output is not None
                and self._state.value == "idle"
                and self._live_session is None
            )
            if not idle_boundary:
                await asyncio.sleep(0.25)
                continue

            due = runtime.store.list_due_deliveries(limit=5)
            if not due:
                await asyncio.sleep(0.5)
                continue

            delivery = due[0]
            work = runtime.store.require(delivery.work_id)
            if not self._work_delivery_is_current(delivery.kind, work.state):
                runtime.store.mark_delivery_delivered(delivery.delivery_id)
                LOGGER.info(
                    "Obsolete background notification discarded | "
                    "delivery_id=%s | work_id=%s | kind=%s | current_state=%s",
                    delivery.delivery_id,
                    delivery.work_id,
                    delivery.kind.value,
                    work.state.value,
                )
                await asyncio.sleep(0)
                continue

            # A wake activation and a Work notification may become ready on the
            # same event-loop turn. The shared lease makes the winner explicit;
            # after waiting, re-check lifecycle truth before producing audio.
            async with self._speech_ownership:
                runtime = self._work_runtime
                output = self.audio.output
                if (
                    runtime is None
                    or output is None
                    or self._state.value != "idle"
                    or self._live_session is not None
                ):
                    continue

                self.audio.detector.disable()
                spoken = False
                try:
                    delivery_text = self._work_delivery_text(
                        delivery.kind,
                        delivery.message,
                    )
                    if delivery.kind is WorkDeliveryKind.OWNER_INPUT:
                        answered = await self._run_owner_input_interaction(
                            work_id=delivery.work_id,
                            question=delivery.message,
                        )
                        if not answered:
                            retry_seconds = max(
                                30.0,
                                delivery_retry_delay_seconds(
                                    failed_attempts=delivery.failed_attempts,
                                    provider_hint=None,
                                ),
                            )
                            deferred = runtime.store.schedule_delivery_retry(
                                delivery.delivery_id,
                                delay_seconds=retry_seconds,
                                reason="owner_input_unanswered",
                            )
                            LOGGER.info(
                                "Owner-input interaction ended without a resolved answer; "
                                "durable retry scheduled | delivery_id=%s | work_id=%s | "
                                "failed_attempts=%s | retry_in=%.1fs",
                                delivery.delivery_id,
                                delivery.work_id,
                                deferred.failed_attempts,
                                retry_seconds,
                            )
                        else:
                            spoken = True
                    else:
                        await self._speak_ephemeral_realtime_message(
                            output,
                            instructions=(
                                "Deliver the following background-task notification to the "
                                "owner in one or two brief, natural sentences using your "
                                "established JARVIS voice and style. Preserve every concrete "
                                "fact, number, blocker, question, and required owner action. "
                                "Do not mention prompts, models, tools, or internal routing. "
                                "Do not add facts. Notification: " + delivery_text
                            ),
                            label="background work notification",
                        )
                        spoken = True
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    critical = delivery.kind in {
                        WorkDeliveryKind.RESOURCE_BLOCKER,
                        WorkDeliveryKind.FAILURE,
                    }
                    local_speech = self._local_status_speech
                    if critical and local_speech is not None:
                        try:
                            await local_speech.speak(output, delivery_text)
                            spoken = True
                            LOGGER.warning(
                                "Critical background notification used local speech fallback | "
                                "delivery_id=%s | work_id=%s | kind=%s | cloud_error=%s",
                                delivery.delivery_id,
                                delivery.work_id,
                                delivery.kind.value,
                                type(exc).__name__,
                            )
                        except Exception:
                            LOGGER.exception(
                                "Critical background notification local fallback failed | "
                                "delivery_id=%s | work_id=%s | kind=%s",
                                delivery.delivery_id,
                                delivery.work_id,
                                delivery.kind.value,
                            )

                    if not spoken:
                        hint = provider_retry_hint(exc)
                        retry_seconds = delivery_retry_delay_seconds(
                            failed_attempts=delivery.failed_attempts,
                            provider_hint=hint,
                        )
                        if hint is not None:
                            reason = (
                                f"provider_{hint.reason}"
                                if hint.status_code is None
                                else f"provider_{hint.reason}_{hint.status_code}"
                            )
                        else:
                            reason = f"realtime_voice_{type(exc).__name__.casefold()}"

                        deferred = runtime.store.schedule_delivery_retry(
                            delivery.delivery_id,
                            delay_seconds=retry_seconds,
                            reason=reason,
                        )
                        if hint is not None:
                            LOGGER.warning(
                                "Background work notification deferred for provider pressure | "
                                "delivery_id=%s | failed_attempts=%s | retry_in=%.1fs | "
                                "reason=%s | provider_status=%s | provider_retry_after=%s",
                                delivery.delivery_id,
                                deferred.failed_attempts,
                                retry_seconds,
                                reason,
                                hint.status_code,
                                hint.retry_after_seconds,
                            )
                        else:
                            LOGGER.exception(
                                "Background work realtime notification failed; durable "
                                "backoff scheduled | delivery_id=%s | failed_attempts=%s | "
                                "retry_in=%.1fs | reason=%s",
                                delivery.delivery_id,
                                deferred.failed_attempts,
                                retry_seconds,
                                reason,
                            )
                finally:
                    if not self._shutdown.is_set():
                        try:
                            await self.audio.resume_wake(
                                cooldown_seconds=self.config.wake_cooldown_seconds
                            )
                        except Exception:
                            LOGGER.exception(
                                "Wake detection could not resume after exclusive "
                                "background speech"
                            )
                            try:
                                self.audio.detector.enable()
                            except Exception:
                                LOGGER.exception(
                                    "Wake detector emergency re-enable also failed"
                                )

                if not spoken:
                    await asyncio.sleep(0.2)
                    continue

                runtime.store.mark_delivery_delivered(delivery.delivery_id)
                LOGGER.info(
                    "Background work notification delivered at exclusive idle boundary | "
                    "delivery_id=%s | work_id=%s | kind=%s | policy=%s",
                    delivery.delivery_id,
                    delivery.work_id,
                    delivery.kind.value,
                    delivery.policy.value,
                )
                # Keep wake detection available between queued notifications. Without
                # this owner-priority window, a recovered delivery backlog can disable
                # wake, speak, re-enable wake, and immediately disable it again before
                # the owner has a realistic chance to say the wake word.
                try:
                    await asyncio.wait_for(
                        self._shutdown.wait(),
                        timeout=max(3.0, self.config.wake_cooldown_seconds),
                    )
                except TimeoutError:
                    pass

    def _window_closed(self) -> bool:
        """New speech may start only before the deadline. The transcript grace
        after in-window speech never admits new speech."""
        deadline = self._window_deadline
        return deadline is not None and asyncio.get_running_loop().time() >= deadline

    def _transcript_in_window(self) -> bool:
        deadline = self._window_deadline
        if deadline is None or self._window_speech:
            return True
        return asyncio.get_running_loop().time() < max(
            deadline, self._window_grace_until
        )

    def _note_window_turn(self, turn) -> None:
        """Accepted-turn observer (bounded window): was this turn's speech
        begun inside the window (or in its transcript grace)?"""
        if turn.role is not ConversationRole.USER:
            return
        self._last_user_turn_id = turn.turn_id
        admission = getattr(self, "_window_activity_admission", None) or {}
        epoch = getattr(turn, "user_activity_epoch", None)
        self._last_user_in_window = (
            admission.get(epoch, False)
            if admission and epoch is not None
            else self._transcript_in_window()
        )
        if epoch in admission:
            # One onset admits its canonical request, never a later unrelated
            # transcript for which local VAD supplied no new activity.
            admission[epoch] = False
        if self.config.follow_up_window_bounded and not self._last_user_in_window:
            # The runtime cancels the timer when a user item arrives; for
            # speech begun after the window closed, re-arm it right after so
            # the wake still ends if Jarvis stays silent.
            asyncio.get_running_loop().call_soon(
                self._arm_timeout, self.config.follow_up_timeout_seconds
            )

    def _latest_turn_withheld(self) -> bool:
        evidence = self._speaker_evidence
        turn_id = self._last_user_turn_id
        if evidence is None or turn_id is None:
            return False
        return evidence.withholds(evidence.current(turn_id))

    def _window_reopens(self) -> bool:
        """A fresh window at session start, or after a reply to a turn whose
        speech began inside the window and was not withheld as non-owner."""
        if self._window_deadline is None:
            return True
        return self._last_user_in_window and not self._latest_turn_withheld()

    def _follow_up_earned(self, config: JarvisConfig) -> bool:
        if config.speaker_evidence_enforcement and self._latest_turn_withheld():
            LOGGER.info(
                "Follow-up listening not offered: the answered turn was not the owner's"
            )
            return False
        if config.follow_up_window_bounded and not self._last_user_in_window:
            LOGGER.info(
                "Follow-up listening not offered: the answered speech began after "
                "the follow-up window closed"
            )
            return False
        return True

    # --- reply work that is not inactivity ----------------------------------

    def _provider_reply_started(self, conversation, settlement) -> None:
        """Gemini started a reply on its own (to user speech, or after a tool).

        If its activity has no accepted transcript yet, the final input is
        still coming (with turn_complete): record a bounded wait.
        """
        epoch = conversation.user_activity_epoch
        if not epoch:
            return
        book = getattr(self, "_request_audio", None)
        # A late transcript of an earlier request is stamped with the activity
        # current when it was accepted, so speech kept as not yet answered
        # (it began after Gemini answered the earlier request) is still a new
        # request even when this epoch already has an accepted turn.
        unanswered = book is not None and book.unanswered(epoch)
        if book is not None and book.frozen and epoch not in book.pending_epochs():
            return
        if settlement.current_request(epoch) is not None and not unanswered:
            return
        try:
            now = asyncio.get_running_loop().time()
        except RuntimeError:
            return
        if book is not None:
            # Keep this request's own audio until its transcript is accepted;
            # verification then scores exactly it (nothing is scored now).
            book.open(epoch)
        if epoch in self._outside_window_epochs:
            return  # speech after the bounded window closed never holds it open
        self._awaiting_input.setdefault(epoch, now + FINAL_INPUT_WAIT_SECONDS)

    def _final_input_deadline(self, epoch) -> float | None:
        awaiting = getattr(self, "_awaiting_input", None) or {}
        deadline = awaiting.get(epoch)
        if deadline is None:
            return None
        if asyncio.get_running_loop().time() >= deadline:
            awaiting.pop(epoch, None)
            return None
        return deadline

    def _reply_pending(self) -> bool:
        """Jarvis is holding legitimate reply work, each part bounded by its
        own deadline: the provider's final transcript of a started reply
        (FINAL_INPUT_WAIT_SECONDS), a project repair (its waits and watchdog),
        or a private verdict for an accepted request (the evidence wait)."""
        if any(
            self._final_input_deadline(e) is not None
            for e in list(getattr(self, "_awaiting_input", None) or {})
        ):
            return True
        book = getattr(self, "_request_audio", None)
        if book is not None and book.awaiting_reply():
            return True  # speech Gemini queued behind the turn it answered
        project = getattr(self, "_project_turns", None)
        pending = getattr(project, "reply_pending", None)
        if callable(pending) and pending():
            return True
        gate = getattr(self, "_private_output_gate", None)
        session = getattr(self, "_live_session", None)
        gate = getattr(session, "_jarvis_private_output_gate", None) or gate
        verdict = getattr(gate, "verdict_pending", None)
        return bool(callable(verdict) and verdict())

    def _pending_defers_expiry(self) -> bool:
        """True while reply work is pending or has only just cleared."""
        loop = asyncio.get_running_loop()
        if self._reply_pending():
            self._pending_cleared_at = None
            self._pending_seen = True
            return True
        if getattr(self, "_pending_seen", False):
            self._pending_seen = False
            self._pending_cleared_at = loop.time()
        cleared = getattr(self, "_pending_cleared_at", None)
        return cleared is not None and loop.time() - cleared < PENDING_SETTLE_SECONDS

    def _arm_timeout(self, seconds: float) -> None:
        """Arm inactivity shutdown only after startup and only while user is silent."""

        if self._standby_requested:
            super()._arm_timeout(seconds)
            return

        config = getattr(self, "config", None)
        bounded = bool(config is not None and config.follow_up_window_bounded)
        holding_speech = (
            getattr(self, "_window_speech", False)
            if bounded
            else self._user_is_speaking
        )
        if (
            not self._session_ready_for_inactivity
            or self._agent_state in {"thinking", "speaking"}
            or holding_speech
            or (self._personal_context is not None and self._personal_context.busy)
        ):
            self._cancel_timeout()
            return

        self._cancel_timeout()
        active_end = self._active_end
        if active_end is None:
            return
        if bounded and getattr(self, "_window_deadline", None) is not None:
            # Measured from when the window opened, not from the latest noise.
            now = asyncio.get_running_loop().time()
            seconds = max(
                self._window_deadline - now, self._window_grace_until - now, 0.0
            )

        def expire_inactivity() -> None:
            holding = self._window_speech if bounded else self._user_is_speaking
            if (
                self._active_end is not active_end
                or holding
                or self._agent_state in {"thinking", "speaking"}
                or (self._personal_context is not None and self._personal_context.busy)
            ):
                return
            if self._pending_defers_expiry():
                # A reply is being held, repaired or verified: not inactivity.
                # Each part has its own bound, after which this expires.
                self._timeout_handle = asyncio.get_running_loop().call_later(
                    _PENDING_POLL_SECONDS, expire_inactivity
                )
                return
            pending = getattr(self._project_turns, "approval_pending_seconds", None)
            remaining = pending() if callable(pending) else 0.0
            if remaining > 0:
                # The owner is approving Windows Hello for project memory: the
                # wake stays open (bounded by the renewal wait), so a command
                # spoken right after approval is still captured.
                self._timeout_handle = asyncio.get_running_loop().call_later(
                    remaining + seconds, expire_inactivity
                )
                return
            LOGGER.info(
                "Voice session inactivity timeout expired | seconds=%.2f | "
                "user_speaking=%s | canonical_user_turns=%s",
                seconds,
                self._user_is_speaking,
                (
                    sum(
                        turn.role is ConversationRole.USER
                        for turn in self._session_conversation.turns
                    )
                    if self._session_conversation is not None
                    else 0
                ),
            )
            active_end.set()

        self._timeout_handle = asyncio.get_running_loop().call_later(
            seconds,
            expire_inactivity,
        )

    @staticmethod
    def _learning_failure_reason(error):
        # Emit only fixed reason labels, never exception messages, provider
        # response bodies, personal facts, or credential values.
        allowed = (
            "helper_timeout",
            "helper_launch_failed",
            "helper_invalid_output",
            "helper_failed",
            "helper_not_found",
            "helper_not_configured",
            "helper_unknown_status",
            "session_mismatch",
            "proposal_integrity_invalid",
        )
        seen = set()
        for _ in range(8):
            if error is None or id(error) in seen:
                break
            seen.add(id(error))
            message = str(error)
            for reason in allowed:
                if reason in message:
                    return reason
            error = getattr(error, "__cause__", None) or getattr(
                error, "__context__", None
            )
        return "unclassified"

    def _attach_learning_follow_up(self, session, bridge):
        """Ask about a "meaning unclear" learning note in this live
        conversation once Jarvis's reply has finished (learning_followup)."""
        from jarvis.voice.learning_followup import (
            LearningFollowUp,
            inject_learning_note,
        )

        learning = self._personal_learning

        def idle():
            return (
                self._live_session is session
                and not self._user_is_speaking
                and self._agent_state in {"listening", "idle"}
                and bridge.conversation.status is ConversationStatus.ACTIVE
            )

        def mark_disclosed():
            receipts = getattr(self, "_memory_receipts", None)
            if receipts is not None:
                # Context update may dispatch before its await returns.
                receipts.mark_disclosed(bridge.conversation.session_id)

        def completed(notes, speech):
            # The pinned SDK adds forwarded assistant messages to this handle
            # after playout. Bind to the exact canonical bridge item.
            turns = bridge.conversation.turns
            if not turns:
                return
            assistant = turns[-1]
            if any(
                getattr(item, "role", None) == "assistant"
                and not item.interrupted
                and item.id == assistant.external_item_id
                for item in speech.chat_items
            ):
                learning.clarifications.record_delivery(
                    bridge.conversation, notes, assistant
                )

        follow_up = LearningFollowUp(
            learning.clarifications,
            bridge.conversation,
            lambda notes, *, is_current: inject_learning_note(
                session,
                notes,
                register=bridge.register_restored_context,
                is_current=is_current,
                on_completed=completed,
                on_dispatch=mark_disclosed,
            ),
            idle=idle,
        )
        learning.clarification_observer = follow_up.offer

        def detach():
            if learning.clarification_observer == follow_up.offer:
                learning.clarification_observer = None
            asyncio.ensure_future(follow_up.close())

        bridge.add_close_observer(detach)

    def _private_context_released(self, session_id) -> bool:
        """Owner-private context is in this wake's live model context: saved
        project history (preload or tool results), released personal facts,
        or a memory receipt naming owner facts."""
        project = self._project_turns
        personal = self._personal_context
        receipts = self._memory_receipts
        return bool(
            (project is not None and getattr(project, "private_released", False))
            or (personal is not None and getattr(personal, "protected", False))
            or (receipts is not None and receipts.disclosed(session_id))
        )

    def _interrupt_private_audio(self, session) -> None:
        output = getattr(self.audio, "output", None)
        if output is not None:
            try:
                output.clear_buffer()
            except Exception as exc:  # noqa: BLE001 - still interrupt and close
                LOGGER.warning(
                    "Private audio clear failed | error=%s", type(exc).__name__
                )
        try:
            interrupted = session.interrupt()
            if asyncio.isfuture(interrupted) or asyncio.iscoroutine(interrupted):
                asyncio.ensure_future(interrupted)
        except Exception as exc:  # noqa: BLE001 - buffer was already cleared
            LOGGER.warning(
                "Private audio interrupt failed | error=%s", type(exc).__name__
            )

    def _end_private_wake(self, session, reason, turn_id=None) -> None:
        """Stop all further speech in this wake and close it (its model
        context with it)."""
        if self._live_session is not session:
            return
        already = getattr(session, "_jarvis_private_wake_closing", False)
        session._jarvis_private_wake_closing = True
        if already:
            return
        book = getattr(self, "_speaker_evidence", None)
        evidence = (
            book.current(turn_id) if book is not None and turn_id is not None else None
        )
        if (
            evidence is not None
            and str(evidence.status) == "unknown"
            and evidence.reason == "speaker_segment_too_short"
            and turn_id == getattr(self, "_last_user_turn_id", None)
        ):
            self._short_speech_recovery_pending = True
        LOGGER.warning("Private wake ended | reason=%s | turn_id=%s", reason, turn_id)
        self._interrupt_private_audio(session)
        if self._active_end is not None:
            self.private_wakes_ended += 1
            self._active_end.set()

    async def _recover_short_voice_request(self) -> bool:
        pending = getattr(self, "_short_speech_recovery_pending", False)
        self._short_speech_recovery_pending = False
        if (
            not pending
            or self._shutdown.is_set()
            or self._standby_requested
            or self._live_session is not None
        ):
            return False
        # Old model/context is closed. Keep only a time boundary, never the
        # unverified question, owner verdict or an operation to replay.
        boundary = asyncio.get_running_loop().time()
        try:
            await self._speak_ephemeral_realtime_message(
                self.audio.output,
                instructions=(
                    "Say only this brief verification notice: 'I could not verify "
                    "your voice from that short request. Please repeat your question "
                    "in a full sentence.' Do not answer a question or mention facts."
                ),
                label="short voice verification retry",
            )
        except Exception as exc:  # noqa: BLE001 - no private fallback on notice failure
            LOGGER.warning(
                "Short voice retry unavailable | error=%s", type(exc).__name__
            )
            return False
        if self._shutdown.is_set() or self._standby_requested:
            return False
        self._follow_up_requested_after = boundary
        LOGGER.info(
            "Short voice verification retry | fresh_context=True | original_request_replayed=False"
        )
        return True

    def _attach_private_output_gate(self, session, bridge, evidence, settlement):
        """Hold every reply's audio and transcript at the output boundary until
        its exact request is verified as the owner, once private context is in
        this session (jarvis.voice.private_output_gate)."""
        from jarvis.voice.private_output_gate import (
            PrivateOutputGate,
            register_output_gate,
            unregister_output_gate,
        )

        session_id = bridge.conversation.session_id
        gate = PrivateOutputGate(
            evidence=evidence,
            settlement=settlement,
            transcript_wait=FINAL_INPUT_WAIT_SECONDS,
            released=lambda: self._private_context_released(session_id),
            on_denied=lambda turn_id: self._end_private_wake(
                session, "speaker_not_verified", turn_id
            ),
            closing=lambda: bool(
                getattr(session, "_jarvis_private_wake_closing", False)
            ),
            turn_text=lambda turn_id: _user_turn_text(bridge.conversation, turn_id),
        )
        self._private_output_gate = gate
        register_output_gate(session, gate)
        bridge.add_close_observer(gate.close)
        bridge.add_close_observer(lambda: unregister_output_gate(session, gate))

    def _attach_private_disclosure_guard(self, session, bridge, evidence):
        """Owner decision 2026-11-28: once private context is in the live model
        context, a request that cannot be positively verified as the owner
        (non-owner, unknown/too short, evidence timeout, a barge-in by someone
        else) ends and clears the wake: speech in flight is interrupted and the
        session, with its model context, is closed. Private context is given
        again only after fresh owner verification in a new wake (preload and
        every read check it). A wake that released nothing private is not
        affected, so ordinary conversation continues."""
        session_id = bridge.conversation.session_id
        tasks: set[asyncio.Task] = set()

        def latest_user_turn_id():
            return next(
                (
                    t.turn_id
                    for t in reversed(bridge.conversation.turns)
                    if t.role is ConversationRole.USER
                ),
                None,
            )

        async def verify(turn):
            if await evidence.owner_verified(turn.turn_id):
                return
            # The assistant's own words picked up by the microphone are not a
            # request (decided after the evidence wait, so the output transcript
            # has caught up). A reply that answers them is still held and
            # verified at the output gate.
            gate = getattr(session, "_jarvis_private_output_gate", None)
            if gate is not None and gate.is_echo(turn.turn_id):
                return
            # Private context may still be arriving (a preload or a tool read
            # in flight): keep watching while this unverified turn is the
            # latest request.
            deadline = monotonic() + PRIVATE_RELEASE_WATCH_SECONDS
            while not self._private_context_released(session_id):
                if (
                    self._live_session is not session
                    or latest_user_turn_id() != turn.turn_id
                    or monotonic() >= deadline
                ):
                    return
                await asyncio.sleep(0.25)
            current = evidence.current(turn.turn_id)
            self._end_private_wake(
                session,
                "speaker_not_verified:"
                + str(getattr(getattr(current, "status", None), "value", "unknown")),
                turn.turn_id,
            )

        def observe(turn):
            if turn.role is not ConversationRole.USER:
                return
            task = asyncio.get_running_loop().create_task(
                verify(turn), name="jarvis-private-disclosure-guard"
            )
            tasks.add(task)
            task.add_done_callback(tasks.discard)

        def close():
            for task in tuple(tasks):
                task.cancel()

        bridge.add_accepted_turn_observer(observe)
        bridge.add_close_observer(close)

    def _attach_memory_claim_check(self, session, bridge):
        """Correct a finished reply that claimed a memory change the record of
        that owner turn does not show (jarvis.voice.memory_claims)."""
        from jarvis.voice.memory_claims import (
            MemoryClaimCheck,
            inject_correction,
            register_stream_gate,
            unregister_stream_gate,
        )

        def idle():
            return (
                self._live_session is session
                and not self._user_is_speaking
                and self._agent_state in {"listening", "idle"}
                and bridge.conversation.status is ConversationStatus.ACTIVE
            )

        check = MemoryClaimCheck(
            self._memory_receipts,
            bridge.conversation,
            lambda owner_words, say: inject_correction(
                session,
                owner_words,
                say,
                register=bridge.register_restored_context,
            ),
            idle=idle,
        )
        bridge.add_accepted_turn_observer(check.observe)
        register_stream_gate(session, check.stream_gate)

        def detach():
            unregister_stream_gate(session, check.stream_gate)
            self._memory_receipts.drop_issued(bridge.conversation.session_id)
            asyncio.ensure_future(check.close())

        bridge.add_close_observer(detach)

    async def _start_personal_learning(self):
        if (
            self.config.personal_learning_mode != "apply"
            or self._learning_start_attempted
        ):
            return
        self._learning_start_attempted = True
        from uuid import uuid4

        from jarvis.memory.learning_extractors import build_learning_adapters
        from jarvis.memory.learning_reconciliation import LearningReconciler
        from jarvis.memory.learning_runtime import PersonalLearningRuntime

        capabilities = self._capability_runtime
        self._learning_authority = capabilities.personal_learning_authority
        phase = "authorize"
        try:
            grant = await asyncio.to_thread(
                capabilities.open_personal_learning,
                str(uuid4()),
                self.config.ai_provider,
            )
            self._learning_grant = grant
            phase = "memory_binding"
            self._memory_runtime.bind_learning_authority(self._learning_authority)
            phase = "category_reenable"
            for category in self.config.personal_learning_reenable_categories:
                from datetime import UTC, datetime

                from jarvis.memory.provenance import MemorySource
                from jarvis.memory.types import (
                    AuthorityClass,
                    MemorySourceClass,
                    Sensitivity,
                )

                guard = await asyncio.to_thread(
                    self._learning_authority.authorize_reenable_category, category
                )
                now = datetime.now(UTC)
                source = MemorySource(
                    str(uuid4()),
                    MemorySourceClass.OWNER_EXPLICIT,
                    "local-control:reenable:" + category,
                    now,
                    AuthorityClass.OWNER_EXPLICIT,
                    Sensitivity.STANDARD,
                    now,
                )
                await self._memory_runtime.service.reenable_learning_category(
                    category, source, guard
                )
            phase = "suppression_read"
            suppression = await self._memory_runtime.service.learning_suppression()
            LOGGER.info(
                "Personal learning suppression | categories=%s",
                ",".join(sorted(suppression.suppressed)) or "none",
            )
            if self.config.show_transcript:
                LOGGER.info(
                    "Conversation diagnostics enabled | accepted transcripts and memory decisions "
                    "are written to console and rotating logs | credentials=masked"
                )
            if not self._automatic_learning:
                LOGGER.info(
                    "Personal learning session active | automatic_learning=off "
                    "(isolated lab) | question-bound reads only; nothing is "
                    "learned or written from conversation"
                )
                return
            phase = "provider_adapters"
            extractor, resolver = build_learning_adapters(
                self.config.ai_provider,
                diagnostics=self.config.show_transcript,
                **(
                    {"routing_runtime": self._routing_runtime}
                    if self._routing_runtime is not None
                    else {}
                ),
            )
            phase = "learning_worker"
            self._personal_learning = PersonalLearningRuntime(
                self._learning_authority,
                self._memory_runtime.service,
                extractor,
                resolver,
                LearningReconciler(
                    self._memory_runtime.service.canonical_reader,
                    self._learning_authority,
                    diagnostics=self.config.show_transcript,
                ),
                diagnostics=self.config.show_transcript,
                receipts=self._memory_receipts,
                status_observer=lambda state: LOGGER.info(
                    "Personal learning | session=%s | queued=%s | processed=%s | committed=%s | dropped=%s | reason=%s",
                    state.session,
                    state.queued,
                    state.processed,
                    state.committed,
                    state.dropped,
                    state.reason,
                ),
            )
            LOGGER.info(
                "Personal learning session active | lifetime=Jarvis_runtime_and_same_unlocked_Windows_session | idle_expiry=False | speaker_verification=False"
            )
        except Exception as exc:  # noqa: BLE001 - no provider/private error body in logs
            if self._learning_grant is not None:
                capabilities.close_personal_learning(self._learning_grant)
                self._learning_grant = None
            LOGGER.warning(
                "Personal learning session unavailable | phase=%s | error_type=%s | "
                "reason=%s; no automatic reopening",
                phase,
                type(exc).__name__,
                self._learning_failure_reason(exc),
            )

    async def run(self) -> None:
        memory_runtime = self._memory_runtime
        capability_runtime = self._capability_runtime
        delivery_task: asyncio.Task[None] | None = None
        if memory_runtime is not None:
            await memory_runtime.start()
            LOGGER.info(
                "JARVIS canonical persistent memory is active | learning_mode=%s",
                self.config.personal_learning_mode,
            )
            await self._start_personal_learning()
            if self._memory_query_coordinator is not None:
                LOGGER.warning(
                    "Bounded provider-assisted semantic recall is active | provider=%s | "
                    "model=%s | final semantic verification is probabilistic and fail-closed",
                    self._memory_query_coordinator.provider_name,
                    self._memory_query_coordinator.model_name,
                )
        if self._research_service is not None:
            LOGGER.info(
                "Step-6 web research tool is active | search_provider=%s | "
                "active_brain_independent=True",
                self._research_service.provider_name,
            )
        if self._work_runtime is not None:
            LOGGER.info(
                "Persistent concurrent work orchestration is active | "
                "supported_types=%s | voice_session_ownership=False",
                ",".join(
                    sorted(
                        item.value for item in self._work_runtime.supported_work_types
                    )
                ),
            )
        if capability_runtime is not None:
            capability_catalog = capability_runtime.refresh_catalog()
            browser_hands = capability_catalog.by_key("browser:playwright")
            LOGGER.info(
                "Governed local capabilities are active | local_reads=True | "
                "structured_desktop_control=True | visual_fallback=owner_opt_in | "
                "browser_control=%s | raw_shell=False",
                bool(browser_hands and browser_hands.execution_enabled),
            )
        if self._work_runtime is not None:
            delivery_task = asyncio.create_task(
                self._deliver_pending_work(),
                name="jarvis-work-delivery",
            )
        try:
            if self._project_memory is not None:
                # Inside try: a denied Hello still releases memory below.
                try:
                    await self._project_memory.start()
                except Exception as exc:
                    if self._project_memory.required:
                        raise  # isolated lab: stop rather than run without it
                    LOGGER.error(
                        "Voice project memory unavailable; continuing as ordinary "
                        "voice | error=%s",
                        type(exc).__name__,
                    )
                    await self._project_memory.aclose()
                    self._project_memory = None
            await super().run()
        finally:
            if self._project_memory is not None:
                # Committed replies finish recording before memory closes.
                await self._project_memory.aclose()
                self._project_turns = None
            if delivery_task is not None:
                delivery_task.cancel()
                await asyncio.gather(delivery_task, return_exceptions=True)
            self._session_ready_for_inactivity = False
            self._user_is_speaking = False
            self._session_conversation = None
            self._agent_state = "unavailable"
            self._live_session = None
            if self._work_runtime is not None:
                self._work_runtime.set_interactive_brain_active(False)
            if self._work_runtime is not None:
                self._work_runtime.close()
            if self._personal_learning is not None:
                await self._personal_learning.close()
            if capability_runtime is not None:
                capability_runtime.close()
            if self._research_service is not None:
                await self._research_service.close()
            if memory_runtime is not None:
                await memory_runtime.close()
            if self._routing_runtime is not None:
                await self._routing_runtime.aclose()

    async def _inspect_grouped_shadow_turn(self, parts, *, conversation_turn_id):
        evidence = self._speaker_evidence
        results = []
        # Reuse the exact single-segment VAD, quality and enrolled model checks.
        # Never publish a partial owner verdict, and never average away a second
        # speaker. Sequential calls avoid introducing concurrent model access.
        try:
            for index, part in enumerate(parts):
                result = await self._inspect_shadow_turn(
                    part,
                    audio_turn_id=f"{conversation_turn_id}-part-{index + 1}",
                    conversation_turn_id=None,
                )
                results.append(result)
            score, reason = combine_grouped_speaker_scores(results)
        except Exception:
            LOGGER.exception("Grouped speaker verification failed")
            score, reason = None, "group_scoring_failed"
        if evidence is not None and self._speaker_evidence is evidence:
            evidence.resolve(conversation_turn_id, score=score, reason=reason)

    async def _score_enrolled_speaker(
        self,
        turn: SpeakerTurnAudio,
        *,
        audio_turn_id: str,
        conversation_turn_id: str | None = None,
    ) -> tuple[float | None, str]:
        observer = self._speaker_shadow_observer
        if observer is None:
            self._resolve_speaker_evidence(conversation_turn_id, None, "no_observer")
            return None, "no_observer"
        try:
            result = await asyncio.to_thread(
                observer.score,
                turn.samples,
                sample_rate=turn.sample_rate,
            )
        except Exception:
            LOGGER.exception(
                "Enrolled speaker shadow turn %s failed; conversation is unaffected",
                audio_turn_id,
            )
            self._resolve_speaker_evidence(conversation_turn_id, None, "scoring_failed")
            return None, "scoring_failed"
        reason = (
            "scored" if result.max_reference_cosine is not None else str(result.state)
        )
        self._resolve_speaker_evidence(
            conversation_turn_id,
            result.max_reference_cosine,
            reason,
        )
        LOGGER.info(
            "Enrolled speaker shadow turn %s | state=%s | max_owner_cosine=%s | "
            "embedding_ms=%.1f | threshold_selected=False | owner_classification=False | "
            "authority_effect=False | reasons=%s",
            audio_turn_id,
            result.state,
            (
                f"{result.max_reference_cosine:.4f}"
                if result.max_reference_cosine is not None
                else "n/a"
            ),
            result.embedding_ms,
            ",".join(result.reason_codes) if result.reason_codes else "none",
        )
        return result.max_reference_cosine, reason

    def _resolve_speaker_evidence(
        self, conversation_turn_id: str | None, score: float | None, reason: str
    ) -> None:
        evidence = self._speaker_evidence
        if evidence is None or conversation_turn_id is None:
            return
        evidence.resolve(conversation_turn_id, score=score, reason=reason)

    def _speaker_evidence_unavailable(
        self, conversation_turn_id: str | None, reason: str
    ) -> None:
        self._resolve_speaker_evidence(conversation_turn_id, None, reason)

    async def _inspect_shadow_turn(
        self,
        turn: SpeakerTurnAudio,
        *,
        audio_turn_id: str,
        active_speaker_turn: SpeakerTurnAudio | None = None,
        conversation_turn_id: str | None = None,
    ) -> tuple[float | None, str]:
        del active_speaker_turn
        if conversation_turn_id is not None:
            LOGGER.info(
                "Speaker shadow turn %s belongs to transcript turn_id=%s",
                audio_turn_id,
                conversation_turn_id,
            )

        analysis_turn = turn
        speech_segments = 0
        speech_detector = self._speech_region_detector
        if speech_detector is not None:
            region = await speech_detector.extract(turn)
            speech_segments = region.segment_count
            if region.turn is None:
                owner_context_live = bool(
                    self._owner_context_state is not None
                    and self._owner_context_state.has_fresh_live_owner_candidate()
                )
                LOGGER.info(
                    "Speaker shadow turn %s | source=canonical_livekit_pcm | "
                    "captured=%.2fs | speech=none | accepted=False | "
                    "live_owner_context=%s | enrolled_speaker_scored=False | "
                    "active_speaker_confirmed=False | prototype_admission=False | "
                    "reasons=%s",
                    audio_turn_id,
                    turn.duration_seconds,
                    owner_context_live,
                    region.reason,
                )
                self._resolve_speaker_evidence(
                    conversation_turn_id, None, "no_speech_region"
                )
                return None, "no_speech_region"
            analysis_turn = region.turn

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
            "Speaker shadow turn %s | source=canonical_livekit_pcm | captured=%.2fs | "
            "speech=%.2fs | segments=%s | rms %.1f dBFS | accepted=%s | "
            "live_owner_context=%s | active_speaker_confirmed=False | "
            "prototype_admission=False | reasons=%s",
            audio_turn_id,
            turn.duration_seconds,
            analysis_turn.duration_seconds,
            speech_segments,
            quality.rms_dbfs,
            quality.accepted,
            owner_context_live,
            ",".join(quality.reason_codes) if quality.reason_codes else "none",
        )

        tasks = [
            self._inspect_active_speaker_turn(
                analysis_turn,
                audio_turn_id=audio_turn_id,
                quality_accepted=quality.accepted,
            )
        ]
        outcome = (None, "no_observer")
        scoring = quality.accepted and self._speaker_shadow_observer is not None
        if scoring:
            tasks.append(
                self._score_enrolled_speaker(
                    analysis_turn,
                    audio_turn_id=audio_turn_id,
                    conversation_turn_id=conversation_turn_id,
                )
            )
        elif self._speaker_shadow_observer is not None:
            LOGGER.info(
                "Enrolled speaker shadow turn %s | state=insufficient | "
                "threshold_selected=False | owner_classification=False | "
                "authority_effect=False | reasons=speaker_quality_rejected",
                audio_turn_id,
            )
            reason = (
                "speaker_segment_too_short"
                if quality.reason_codes == ("speaker_segment_too_short",)
                else "speaker_quality_rejected"
            )
            self._resolve_speaker_evidence(conversation_turn_id, None, reason)
            outcome = (None, reason)
        results = await asyncio.gather(*tasks)
        return results[-1] if scoring else outcome
