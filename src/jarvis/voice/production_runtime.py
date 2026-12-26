"""Production JARVIS voice-runtime assembly.

Conversation audio uses LiveKit MediaDevices/WebRTC AEC at 48 kHz. Speaker
identity and active-speaker diagnostics reuse the same canonical timestamped user
PCM. Speaker identity is a parallel shadow observer and never blocks normal
conversation or grants authority.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from dataclasses import replace
from pathlib import Path

from jarvis import startup_progress
from jarvis.ai_provider import require_provider_api_key
from jarvis.capabilities.runtime import build_default_capability_runtime
from jarvis.capabilities.self_awareness_reads import SelfAwarenessReadExecutor
from jarvis.capability_acquisition.runtime_context import (
    CapabilityRuntimeAcquisitionContextProvider,
)
from jarvis.capability_registry.runtime_composition import (
    build_package_managed_runtime_stack,
)
from jarvis.config import JarvisConfig
from jarvis.health_adapters import (
    CapabilityExecutionHealthObserver,
    ProviderResilienceHealthObserver,
    VoiceBehaviorHealthObserver,
    record_capability_catalog_health,
    record_foundation_health,
    record_hands_availability_health,
    require_startup_preflight_with_health,
)
from jarvis.identity.active_speaker import (
    ActiveSpeakerVisualBuffer,
    LrAsdActiveSpeakerProvider,
)
from jarvis.identity.owner_context import (
    OwnerContextState,
    build_default_owner_context_observer,
)
from jarvis.identity.owner_evidence import OwnerIdentityThresholds
from jarvis.identity.passive_liveness import PassiveLivenessThresholds
from jarvis.identity.speaker_shadow import (
    EnrolledSpeakerShadowObserver,
    SpeakerShadowRuntimeError,
    build_default_enrolled_speaker_observer,
)
from jarvis.identity.speech_region import LiveKitSileroSpeechRegionDetector
from jarvis.knowledge.research_providers import build_current_research_service
from jarvis.logging_config import configure_logging
from jarvis.machine_config import load_machine_settings
from jarvis.memory.candidate_runtime import MemoryCandidateSessionRuntime
from jarvis.memory.extractors import build_memory_candidate_extractor
from jarvis.memory.provider_verified_query import ProviderVerifiedMemoryQueryCoordinator
from jarvis.memory.query_coordinator import MemoryQueryCoordinator
from jarvis.memory.query_interpreters import build_memory_query_interpreter
from jarvis.memory.release_guard import build_memory_release_guard
from jarvis.memory.runtime import build_default_memory_runtime
from jarvis.model_routing.runtime import build_production_routing_runtime
from jarvis.model_routing.status import gemini_fallback_status
from jarvis.preflight import StartupPreflightError, require_startup_preflight
from jarvis.promotion.release import (
    DeploymentMetadataStore,
    default_deployment_root,
    load_active_release_for_startup,
)
from jarvis.promotion.runtime_composition import PromotionRuntimeConfig
from jarvis.provider_model_lifecycle import (
    GEMINI_REALTIME_MODEL_SETTING,
    GeminiLiveLifecycleResult,
    accept_pending_gemini_live_migration,
    has_pending_gemini_live_migration,
    reconcile_gemini_live_model,
    validated_rollback_pending_gemini_live_migration,
)
from jarvis.provider_resilience import (
    ProviderFailure,
    ProviderFailureKind,
    ProviderResilienceState,
)
from jarvis.self_awareness import SelfAwarenessRuntime
from jarvis.ui.runtime import (
    attach_diagnostics_projection,
    attach_work_projection,
    observe_capability_result,
    observe_provider_issue,
    observe_research_result,
    safely_attach_voice_observers,
    start_opt_in_ui,
    stop_opt_in_ui,
)
from jarvis.vision.camera import (
    OpenCVCameraConfig,
    OpenCVCameraSource,
    SwitchableCameraSource,
)
from jarvis.vision.health_observers import (
    NativeTrackingHealthObserver,
    VisionFrameHealthTap,
    compose_frame_pair_taps,
    vision_pause_health,
)
from jarvis.vision.native_owner_tracking import (
    SourceGatedNativeTrackingObserver,
    build_default_native_owner_tracking_observer,
)
from jarvis.vision.service import build_default_vision_service
from jarvis.voice.canonical_active_speaker_runtime import (
    CanonicalActiveSpeakerRuntimeController,
)
from jarvis.voice.livekit_session import create_voice_session
from jarvis.voice.media_devices_audio import (
    MediaDevicesAudioOutput,
    MediaDevicesConversationRuntime,
)
from jarvis.voice.own_voice import OwnVoiceStatus, build_own_voice
from jarvis.voice.personality import build_personality
from jarvis.voice.provider_resilience import ProviderResilienceSessionObserver
from jarvis.voice.silent_audio_recovery import SilentRealtimeAudioRecovery
from jarvis.voice.wakeword import LiveKitWakeDetector, load_livekit_predictor
from jarvis.work.runtime import build_work_runtime

LOGGER = logging.getLogger(__name__)

_PROVIDER_MODEL_LIFECYCLE_POLL_SECONDS = 6 * 60 * 60
_NATIVE_TRACKING_EVIDENCE_MAX_GAP_SECONDS = 2.0
_POCKET3_STARTUP_LOCK_WAIT_SECONDS = 30.0


def _build_production_camera_source(config: JarvisConfig) -> SwitchableCameraSource:
    """Build named physical eyes with Lenovo fixed RGB as the default profile."""
    return SwitchableCameraSource(
        {
            "lenovo": OpenCVCameraSource(
                OpenCVCameraConfig(
                    device_index=config.vision_lenovo_device_index,
                    width=1920,
                    height=1080,
                    backend="dshow",
                    fps=30.0,
                    codec="MJPG",
                )
            ),
            "pocket3": OpenCVCameraSource(
                OpenCVCameraConfig(
                    device_index=config.vision_pocket3_device_index,
                    width=1280,
                    height=720,
                    backend="dshow",
                )
            ),
        },
        default_source=config.vision_default_camera,
    )


def build_production_voice_runtime(
    config: JarvisConfig,
    *,
    self_awareness: SelfAwarenessRuntime | None = None,
    provider_lifecycle_trigger: asyncio.Event | None = None,
    provider_migration_rollback_trigger: asyncio.Event | None = None,
    gemini_live_diagnostic_plan=None,
    semantic_session_factory=None,
    topic_continuity_factory=None,
    project_memory_factory=None,
    voice_session_observer=None,
    tool_allowlist=None,
    session_audio_tap=None,
    automatic_learning: bool = True,
    direct_audio_comparison: bool = False,
) -> CanonicalActiveSpeakerRuntimeController:
    """Build the production single-microphone-owner voice/vision runtime.

    ``project_memory_factory``, ``voice_session_observer``, ``tool_allowlist``
    and ``session_audio_tap`` are disabled by default and passed only by the
    isolated project voice lab. Normal Jarvis builds project memory only when
    the owner sets ``JARVIS_PROJECT_MEMORY_MODE=voice``
    (:mod:`jarvis.voice.project_voice_production`).
    """
    if project_memory_factory is None:
        # Owner-activated normal-voice project memory; None while the flag is
        # off (default), which leaves the runtime exactly as before.
        from jarvis.voice.project_voice_production import (
            production_project_memory_factory,
        )

        project_memory_factory = production_project_memory_factory(config)
    if direct_audio_comparison and (
        project_memory_factory is not None
        or config.personal_context_mode != "off"
        or config.personal_learning_mode != "off"
    ):
        raise ValueError(
            "Direct audio comparison requires project and personal modes off"
        )
    if project_memory_factory is not None and not config.memory_enabled:
        raise ValueError("project voice memory requires canonical memory")
    if config.wake_model_path is None:
        raise RuntimeError("wake model is required for Step-2 wake mode")
    if config.active_speaker_shadow_enabled and not config.speaker_shadow_enabled:
        raise RuntimeError("active-speaker shadow requires speaker shadow")
    if config.active_speaker_shadow_enabled and not config.vision_enabled:
        raise RuntimeError("active-speaker shadow requires vision")
    if (
        config.active_speaker_shadow_enabled
        and config.active_speaker_model_path is None
    ):
        raise RuntimeError(
            "LR-ASD model is required when active-speaker shadow is enabled"
        )

    predictor = load_livekit_predictor(Path(config.wake_model_path))
    detector = LiveKitWakeDetector(
        predictor,
        threshold=config.wake_threshold,
        debounce_seconds=config.wake_debounce_seconds,
    )

    audio = MediaDevicesConversationRuntime(
        detector,
        input_device_name=config.audio_input_device,
        output_device_name=config.audio_output_device,
        pre_roll_seconds=config.audio_pre_roll_seconds,
        ring_buffer_seconds=config.audio_ring_buffer_seconds,
        **({"direct_output_comparison": True} if direct_audio_comparison else {}),
    )

    camera_source = (
        _build_production_camera_source(config) if config.vision_enabled else None
    )
    if camera_source is not None:
        LOGGER.info(
            "Physical vision cameras configured: default=%s Lenovo(index=%s, "
            "1920x1080 MJPG 30 FPS) Pocket3(index=%s, on-demand)",
            camera_source.active_source_name,
            config.vision_lenovo_device_index,
            config.vision_pocket3_device_index,
        )

    speaker_shadow_observer: EnrolledSpeakerShadowObserver | None = None
    if config.speaker_shadow_enabled:
        try:
            speaker_shadow_observer = build_default_enrolled_speaker_observer()
            LOGGER.info(
                "Enrolled CAM++ OWNER speaker shadow is loaded: %s prototypes; "
                "per-turn scoring is asynchronous and has no authority effect",
                speaker_shadow_observer.template.prototype_count,
            )
        except SpeakerShadowRuntimeError as exc:
            LOGGER.warning(
                "Enrolled speaker shadow is unavailable and will stay disabled: %s",
                exc,
            )

    owner_context_state: OwnerContextState | None = None
    evidence_observer = None
    owner_context_required = config.vision_enabled and (
        config.speaker_shadow_enabled or config.pocket3_native_tracking_enabled
    )
    if owner_context_required:
        if config.pocket3_native_tracking_enabled:
            evidence_observer = build_default_owner_context_observer(
                identity_thresholds=OwnerIdentityThresholds(
                    max_inter_observation_gap_seconds=(
                        _NATIVE_TRACKING_EVIDENCE_MAX_GAP_SECONDS
                    )
                ),
                liveness_thresholds=PassiveLivenessThresholds(
                    max_inter_observation_gap_seconds=(
                        _NATIVE_TRACKING_EVIDENCE_MAX_GAP_SECONDS
                    )
                ),
            )
        else:
            evidence_observer = build_default_owner_context_observer()
        owner_context_state = evidence_observer.state

    tracking_observer = None
    if config.pocket3_native_tracking_enabled:
        assert owner_context_state is not None
        native_tracking_observer = build_default_native_owner_tracking_observer(
            owner_context=owner_context_state,
            ble_name=config.pocket3_ble_name,
            owner_evidence_max_age_seconds=(
                config.pocket3_owner_evidence_max_age_seconds
            ),
            subject_push_stale_seconds=config.pocket3_subject_push_stale_seconds,
            lock_pending_timeout_seconds=(config.pocket3_lock_pending_timeout_seconds),
            resend_cooldown_seconds=config.pocket3_resend_cooldown_seconds,
            locked_perception_fps=1.0,
        )
        observed_native_tracking = (
            NativeTrackingHealthObserver(native_tracking_observer, self_awareness)
            if self_awareness is not None
            else native_tracking_observer
        )
        assert camera_source is not None
        tracking_observer = SourceGatedNativeTrackingObserver(
            observed_native_tracking,
            active_source_provider=lambda: camera_source.active_source_name,
            required_source="pocket3",
            inactive_perception_fps=10.0,
        )
        LOGGER.info(
            "Pocket 3 native OWNER tracking is retained but dormant unless Pocket3 "
            "is the selected vision camera; Lenovo remains the normal fixed-camera path"
        )

    active_speaker_visual_buffer: ActiveSpeakerVisualBuffer | None = None
    active_speaker_provider: LrAsdActiveSpeakerProvider | None = None

    if config.active_speaker_shadow_enabled:
        assert config.active_speaker_model_path is not None
        active_speaker_visual_buffer = ActiveSpeakerVisualBuffer(
            max_seconds=config.max_utterance_seconds + 1.0
        )
        active_speaker_provider = LrAsdActiveSpeakerProvider(
            config.active_speaker_model_path
        )
        LOGGER.info(
            "Step-3 active-speaker diagnostics use the selected conversation microphone: "
            "canonical LiveKit user PCM + timestamped selected-camera Vision track/head frames"
        )

    speech_region_detector = (
        LiveKitSileroSpeechRegionDetector() if config.speaker_shadow_enabled else None
    )
    vision_health_tap = (
        VisionFrameHealthTap(self_awareness) if self_awareness is not None else None
    )
    active_speaker_tap = (
        active_speaker_visual_buffer.observe
        if active_speaker_visual_buffer is not None
        else None
    )

    vision_service = (
        build_default_vision_service(
            head_model_path=config.vision_head_model_path,
            evidence_observer=evidence_observer,
            tracking_observer=tracking_observer,
            frame_pair_tap=compose_frame_pair_taps(
                active_speaker_tap,
                vision_health_tap,
            ),
            camera_source=camera_source,
            perception_fps_provider=(
                tracking_observer.perception_fps_hint
                if tracking_observer is not None
                else None
            ),
        )
        if config.vision_enabled
        else None
    )

    if vision_service is not None and self_awareness is not None:
        vision_service.pause_observer = vision_pause_health(self_awareness)

    routing_runtime = (
        build_production_routing_runtime(config)
        if config.gemini_fallback.enabled and config.ai_provider == "gemini"
        else None
    )
    routing_options = (
        {} if routing_runtime is None else {"routing_runtime": routing_runtime}
    )
    # Hands is the only consumer of a "hands"-scoped paid fallback: memory,
    # learning, Work and Gemini Live keep exactly their fallback-disabled path.
    shared_routing_options = (
        routing_options
        if routing_runtime is not None and routing_runtime.config.paid_scope == "all"
        else {}
    )
    if gemini_live_diagnostic_plan is not None:
        if (
            routing_runtime is None
            or routing_runtime.config.live_policy_mode != "operational_v1"
        ):
            raise ValueError(
                "Live diagnostics require explicit operational fallback configuration"
            )
        routing_runtime.live_diagnostic_plan = gemini_live_diagnostic_plan
    if routing_runtime is not None:
        LOGGER.info(
            "Gemini fallback status | %s", gemini_fallback_status(routing_runtime)
        )

    memory_runtime = build_default_memory_runtime() if config.memory_enabled else None

    memory_query_coordinator = None
    if (
        memory_runtime is not None
        and config.memory_semantic_recall_enabled
        and config.personal_context_mode == "off"
    ):
        assert config.memory_semantic_recall_model is not None
        query_model = config.memory_semantic_recall_model
        interpreter = build_memory_query_interpreter(
            provider=config.ai_provider,
            model=query_model,
            **shared_routing_options,
        )
        release_guard = build_memory_release_guard(
            provider=config.ai_provider,
            model=query_model,
            **shared_routing_options,
        )
        memory_query_coordinator = ProviderVerifiedMemoryQueryCoordinator(
            coordinator=MemoryQueryCoordinator(
                interpreter=interpreter,
                retrieval=memory_runtime.retrieval,
            ),
            release_guard=release_guard,
        )
        LOGGER.warning(
            "Phase-4.5D bounded provider-assisted semantic recall configured: "
            "active_provider=%s model=%s structured_planner=True "
            "structured_release_verifier=True deterministic_core=True "
            "probabilistic_semantic_boundary=True",
            config.ai_provider,
            interpreter.model_name,
        )

    candidate_extractor = None
    if (
        config.memory_candidate_extraction_enabled
        and config.personal_learning_mode == "off"
    ):
        assert config.memory_candidate_extraction_model is not None
        candidate_extractor = build_memory_candidate_extractor(
            provider=config.ai_provider,
            model=config.memory_candidate_extraction_model,
            **shared_routing_options,
        )
        LOGGER.info(
            "Phase-4.4 memory candidate extraction shadow is configured: "
            "active_provider=%s model=%s quarantine=session_local "
            "durable_admission=False",
            config.ai_provider,
            candidate_extractor.model_name,
        )

    research_service = build_current_research_service()
    LOGGER.info(
        "Step-6 source-aware research is configured: active_brain=%s "
        "search_provider=%s brain_search_decoupled=True provider_neutral_contract=True",
        config.ai_provider,
        research_service.provider_name,
    )

    result_observer = (
        CapabilityExecutionHealthObserver(self_awareness)
        if self_awareness is not None
        else None
    )

    def combined_result_observer(result) -> None:
        if result_observer is not None:
            result_observer(result)
        observe_capability_result(result)

    package_stack = None
    try:
        active_release = load_active_release_for_startup()
        if active_release is not None:
            package_stack = build_package_managed_runtime_stack(
                active_release,
            )
    except Exception as exc:
        LOGGER.exception(
            "Package-managed capability runtime is unavailable; acquired "
            "capabilities remain disabled: %s",
            type(exc).__name__,
        )
        package_stack = None

    self_awareness_executors = (
        (SelfAwarenessReadExecutor(self_awareness),)
        if self_awareness is not None
        else ()
    )
    package_executors = () if package_stack is None else package_stack.executors
    extra_executors = self_awareness_executors + package_executors
    capability_runtime = build_default_capability_runtime(
        ai_provider=config.ai_provider,
        hands_planner_model=config.hands_planner_model,
        chatgpt_plan_enabled=config.chatgpt_plan_enabled,
        chatgpt_plan_model=config.chatgpt_plan_model,
        result_observer=combined_result_observer,
        extra_executors=extra_executors,
        catalog_projection=(
            None if package_stack is None else package_stack.projection
        ),
        close_callbacks=(() if package_stack is None else (package_stack.close,)),
        # Voice planning owns its deadline and at most one visible re-issue after a
        # transient 5xx; silent SDK backoff (up to 4 retries, 0.5-8 s) would consume
        # the whole voice deadline after a single 503.
        hands_provider_retries=False,
        # One long-lived voice event loop: keep the planner's TLS connection warm.
        hands_pooled_connection=True,
        **routing_options,
    )
    capability_catalog = capability_runtime.refresh_catalog()
    if self_awareness is not None:
        record_capability_catalog_health(self_awareness, capability_catalog)
        record_hands_availability_health(self_awareness, capability_catalog)
    from jarvis.improvement.signals import (
        ImprovementSignals,
        configure_improvement_signals,
        improvement_signals,
    )

    incident_service = getattr(self_awareness, "incidents", None)
    configure_improvement_signals(
        ImprovementSignals(incident_service) if incident_service is not None else None
    )
    from jarvis.operator.brain import build_brain as build_operator_brain
    from jarvis.operator.brain import default_ledger_path
    from jarvis.operator.lessons import LessonStore, configure_lessons
    from jarvis.operator.service import (
        OperatorService,
        configure_operator,
        operator_enabled,
    )

    if (
        operator_enabled()
        and capability_runtime.capability_for_operation("desktop_interact") is not None
    ):
        configure_operator(
            OperatorService(
                runtime=capability_runtime, brain_factory=build_operator_brain
            )
        )
        configure_lessons(
            LessonStore(default_ledger_path().with_name("operator_lessons.json"))
        )
        LOGGER.info("JARVIS operator is on: PC goals run in the background")
    else:
        configure_operator(None)
        configure_lessons(None)
    structured_hands = capability_catalog.by_key("windows:desktop.control")
    visual_hands = capability_catalog.by_key("visual:desktop.control")
    browser_hands = capability_catalog.by_key("browser:playwright")
    hands_planner = capability_runtime.hands_planner
    LOGGER.info(
        "Governed capability runtime configured: capabilities=%s "
        "structured_desktop_control=%s visual_fallback=%s browser_control=%s "
        "hands_planner=%s/%s chatgpt_plan=%s package_managed=%s raw_shell=False",
        len(capability_catalog.capabilities),
        bool(structured_hands and structured_hands.execution_enabled),
        bool(visual_hands and visual_hands.execution_enabled),
        bool(browser_hands and browser_hands.execution_enabled),
        getattr(hands_planner, "provider_name", "none"),
        getattr(hands_planner, "model_name", "none"),
        config.chatgpt_plan_enabled,
        len(package_executors),
    )

    work_runtime = None
    if config.work_orchestration_enabled:
        deployment_metadata = DeploymentMetadataStore(default_deployment_root())
        work_runtime = build_work_runtime(
            provider=config.ai_provider,
            research_service=research_service,
            model=config.work_orchestration_model,
            chatgpt_plan_enabled=config.chatgpt_plan_enabled,
            chatgpt_plan_model=config.chatgpt_plan_model,
            global_brain_router_mode=config.global_brain_router_mode,
            global_concurrency=config.work_global_concurrency,
            development_test_image=config.development_test_docker_image,
            dbos_database_url=config.work_dbos_database_url,
            event_loop=asyncio.get_running_loop(),
            capability_runtime=capability_runtime,
            acquisition_context_provider=(
                CapabilityRuntimeAcquisitionContextProvider(
                    capability_runtime,
                    projection=(
                        None if package_stack is None else package_stack.projection
                    ),
                )
            ),
            capability_lifecycle_service=(
                None if package_stack is None else package_stack.lifecycle
            ),
            capability_deployment_metadata=deployment_metadata,
            capability_package_admission=(
                None if package_stack is None else package_stack.admission
            ),
            capability_package_reconciler=(
                None if package_stack is None else package_stack.reconciler
            ),
            promotion_runtime_config=(
                None
                if not config.github_promotion_enabled
                else PromotionRuntimeConfig(
                    client_id=config.github_app_client_id or "",
                    installation_id=config.github_app_installation_id or 0,
                    repository_full_name=config.github_repository_full_name or "",
                    secret_id=config.github_app_secret_id or "",
                    base_branch=config.github_base_branch,
                    workflow_file=config.github_workflow_file,
                    expected_ci_app_id=config.github_expected_ci_app_id,
                )
            ),
            capability_catalog_refresher=capability_runtime.refresh_catalog,
            **shared_routing_options,
        )
        LOGGER.info(
            "Persistent work runtime configured: provider=%s physical_concurrency=%s "
            "brain_router_mode=%s dev_sandbox=%s canonical_store=True durable_backend=DBOS "
            "capability_acquisition_live_catalog=True",
            config.ai_provider,
            config.work_global_concurrency,
            config.global_brain_router_mode,
            bool(config.development_test_docker_image),
        )

    provider_resilience_state = ProviderResilienceState()
    provider_health_observer = (
        ProviderResilienceHealthObserver(self_awareness)
        if self_awareness is not None
        else None
    )
    canonical_voice_behavior_observer = (
        VoiceBehaviorHealthObserver(self_awareness)
        if self_awareness is not None
        else None
    )

    def observe_voice_behavior(
        state: str,
        reason_code: str,
        summary: str,
        metadata: dict[str, object],
    ) -> None:
        if canonical_voice_behavior_observer is not None:
            canonical_voice_behavior_observer(
                state,
                reason_code,
                summary,
                metadata,
            )
        if (
            state == "degraded"
            and reason_code == "voice_repeated_wake_without_user_turn"
            and provider_lifecycle_trigger is not None
            and provider_migration_rollback_trigger is not None
            and has_pending_gemini_live_migration(config.gemini_realtime_model)
        ):
            LOGGER.error(
                "Pending Gemini migration crossed the zero-turn behavioral "
                "degradation threshold; validated rollback requested"
            )
            provider_migration_rollback_trigger.set()
            provider_lifecycle_trigger.set()

    # Normal JARVIS only: isolated labs stay exactly as configured.
    own_voice = (
        build_own_voice(config)
        if tool_allowlist is None and gemini_live_diagnostic_plan is None
        else None
    )
    LOGGER.info(
        "Step-5 minimal provider resilience is configured: provider=%s "
        "terminal_error_diagnosis=True local_status_speech=%s automatic_failover=False",
        config.ai_provider,
        own_voice is not None,
    )

    def media_output():
        from jarvis.voice.daily_driver_direct_audio import DailyDriverDirectOutput

        output = audio.output
        return (
            output
            if isinstance(output, (MediaDevicesAudioOutput, DailyDriverDirectOutput))
            else None
        )

    def production_session_factory(session_config: JarvisConfig):
        session, bridge = (
            create_voice_session(session_config, routing_runtime=routing_runtime)
            if routing_runtime is not None and session_config.ai_provider == "gemini"
            else create_voice_session(session_config)
        )
        safely_attach_voice_observers(
            session,
            bridge.add_accepted_turn_observer,
            bridge.add_close_observer,
        )

        def observe_provider_failure(failure: ProviderFailure) -> None:
            observe_provider_issue(failure)
            if (
                provider_lifecycle_trigger is None
                or failure.kind is not ProviderFailureKind.MODEL_UNAVAILABLE
            ):
                return
            if (
                provider_migration_rollback_trigger is not None
                and has_pending_gemini_live_migration(
                    session_config.gemini_realtime_model
                )
            ):
                provider_migration_rollback_trigger.set()
                LOGGER.error(
                    "Pending Gemini migration reported MODEL_UNAVAILABLE; "
                    "validated rollback requested"
                )
            provider_lifecycle_trigger.set()

        ProviderResilienceSessionObserver(
            session,
            provider=session_config.ai_provider,
            state=provider_resilience_state,
            status_speech=(
                OwnVoiceStatus(own_voice, offline=True) if own_voice else None
            ),
            output_getter=lambda: audio.output,
            health_observer=provider_health_observer,
            failure_observer=observe_provider_failure,
            handoff=getattr(bridge, "gemini_handoff", None),
        )
        silent_audio_recovery = SilentRealtimeAudioRecovery(
            session_config,
            conversation=bridge.conversation,
            output_getter=media_output,
        )
        session.on("speech_created", silent_audio_recovery.observe_speech)
        session.on("user_state_changed", silent_audio_recovery.observe_user_state)
        bridge.add_accepted_turn_observer(silent_audio_recovery.observe_turn)
        signals = improvement_signals()
        if signals is not None:
            bridge.add_accepted_turn_observer(signals.observe_turn)
        bridge.add_close_observer(silent_audio_recovery.close)
        # Project voice memory (opt-in) binds its response gate to this; with
        # the flag off only exactly correlated near-silent PCM is recoverable.
        bridge.silent_audio_recovery = silent_audio_recovery
        from jarvis.voice.local_barge_in import (
            LocalBargeInFallback,
            local_barge_in_enabled,
        )
        from jarvis.voice.turn_latency import VoiceTurnLatencyObserver

        bridge.turn_latency = VoiceTurnLatencyObserver(session)
        if local_barge_in_enabled():
            # Lab-only until hardware-qualified; see jarvis.voice.local_barge_in.
            bridge.local_barge_in = LocalBargeInFallback(session)
            LOGGER.warning("Opt-in local barge-in fallback active (lab qualification)")
        if candidate_extractor is not None:
            candidate_runtime = MemoryCandidateSessionRuntime(
                conversation=bridge.conversation,
                extractor=candidate_extractor,
            )
            bridge.add_accepted_turn_observer(candidate_runtime.observe_turn)
            bridge.add_close_observer(candidate_runtime.close)
        return session, bridge

    if config.audio_output_wasapi_device is not None:
        LOGGER.info(
            "JARVIS_AUDIO_OUTPUT_WASAPI_DEVICE is historical only; production uses "
            "JARVIS_AUDIO_OUTPUT_DEVICE through LiveKit MediaDevices"
        )

    return CanonicalActiveSpeakerRuntimeController(
        config,
        audio,
        vision_service=vision_service,
        owner_context_state=owner_context_state,
        active_speaker_visual_buffer=active_speaker_visual_buffer,
        active_speaker_provider=active_speaker_provider,
        speech_region_detector=speech_region_detector,
        speaker_shadow_observer=speaker_shadow_observer,
        memory_runtime=memory_runtime,
        memory_query_coordinator=memory_query_coordinator,
        research_service=research_service,
        research_result_observer=observe_research_result,
        capability_runtime=capability_runtime,
        work_runtime=work_runtime,
        routing_runtime=routing_runtime,
        session_factory=production_session_factory,
        **(
            {"semantic_session_factory": semantic_session_factory}
            if semantic_session_factory is not None
            else {}
        ),
        **(
            {"topic_continuity_factory": topic_continuity_factory}
            if topic_continuity_factory is not None
            else {}
        ),
        **(
            {
                "project_memory": project_memory_factory(
                    memory_runtime, capability_runtime
                )
            }
            if project_memory_factory is not None
            else {}
        ),
        **(
            {"voice_session_observer": voice_session_observer}
            if voice_session_observer is not None
            else {}
        ),
        **({"tool_allowlist": tool_allowlist} if tool_allowlist is not None else {}),
        # False only from the isolated voice lab (--personal-context).
        **({} if automatic_learning else {"automatic_learning": False}),
        **(
            {"session_audio_tap": session_audio_tap}
            if session_audio_tap is not None
            else {}
        ),
        local_status_speech=OwnVoiceStatus(own_voice) if own_voice else None,
        own_voice=own_voice,
        personality=build_personality(),
        auto_pause_vision=tool_allowlist is None,
        startup_readiness_waiter=(
            tracking_observer.wait_for_startup_lock
            if tracking_observer is not None
            else None
        ),
        startup_readiness_timeout_seconds=_POCKET3_STARTUP_LOCK_WAIT_SECONDS,
        voice_behavior_observer=observe_voice_behavior,
        conversation_success_observer=lambda: accept_pending_gemini_live_migration(
            config.gemini_realtime_model
        ),
    )


async def _reconcile_provider_model_lifecycle(
    config: JarvisConfig,
) -> GeminiLiveLifecycleResult | None:
    if config.ai_provider != "gemini":
        return None
    try:
        api_key = require_provider_api_key(
            "gemini",
            purpose="provider model lifecycle validation",
        )
    except RuntimeError as exc:
        LOGGER.warning(
            "Gemini model lifecycle validation skipped because credentials are "
            "unavailable: %s",
            exc,
        )
        return None
    return await reconcile_gemini_live_model(config, api_key=api_key)


async def _rollback_provider_model_lifecycle(
    config: JarvisConfig,
) -> GeminiLiveLifecycleResult | None:
    if config.ai_provider != "gemini":
        return None
    try:
        api_key = require_provider_api_key(
            "gemini",
            purpose="provider model lifecycle rollback validation",
        )
    except RuntimeError as exc:
        LOGGER.warning(
            "Gemini model lifecycle rollback validation skipped because credentials "
            "are unavailable: %s",
            exc,
        )
        return None
    return await validated_rollback_pending_gemini_live_migration(
        config,
        api_key=api_key,
    )


async def _run_provider_model_lifecycle_watch(
    config: JarvisConfig,
    runtime: CanonicalActiveSpeakerRuntimeController,
    migrated: asyncio.Event,
    lifecycle_trigger: asyncio.Event,
    rollback_trigger: asyncio.Event,
    *,
    poll_seconds: float = _PROVIDER_MODEL_LIFECYCLE_POLL_SECONDS,
) -> None:
    while True:
        try:
            await asyncio.wait_for(lifecycle_trigger.wait(), timeout=poll_seconds)
        except TimeoutError:
            pass
        lifecycle_trigger.clear()
        rollback_requested = rollback_trigger.is_set()
        rollback_trigger.clear()

        if rollback_requested:
            rollback_result = await _rollback_provider_model_lifecycle(config)
            if rollback_result is not None and rollback_result.status == "rolled_back":
                LOGGER.error(
                    "Pending Gemini migration rolled back after production failure | "
                    "failed=%s restored=%s; recycling voice runtime",
                    rollback_result.current_model,
                    rollback_result.replacement_model,
                )
                migrated.set()
                runtime.request_shutdown()
                return
            if rollback_result is not None:
                LOGGER.error(
                    "Pending Gemini migration rollback could not be completed | "
                    "status=%s detail=%s",
                    rollback_result.status,
                    rollback_result.detail,
                )

        result = await _reconcile_provider_model_lifecycle(config)
        persisted_model = (
            load_machine_settings()
            .get(GEMINI_REALTIME_MODEL_SETTING, "")
            .strip()
            .casefold()
        )
        configured_model = config.gemini_realtime_model.strip().casefold()
        reload_required = bool(persisted_model and persisted_model != configured_model)
        if (result is None or not result.migrated) and not reload_required:
            continue
        if result is not None and result.migrated:
            LOGGER.warning(
                "Provider model lifecycle migration detected while JARVIS is running | "
                "current=%s replacement=%s; recycling voice runtime in-process",
                result.current_model,
                result.replacement_model,
            )
        else:
            LOGGER.warning(
                "Persisted Gemini model changed during runtime; recycling voice "
                "runtime to load the authoritative machine configuration"
            )
        migrated.set()
        runtime.request_shutdown()
        return


def _load_voice_config(
    personal_context_mode: str | None = None, personal_learning_mode: str | None = None
) -> JarvisConfig:
    config = JarvisConfig.from_environment()
    learning = (
        config.personal_learning_mode
        if personal_learning_mode is None
        else personal_learning_mode
    )
    if learning == "apply" and personal_context_mode == "off":
        raise ValueError("personal learning apply requires personal context apply")
    changes = {}
    if personal_context_mode is not None:
        changes["personal_context_mode"] = personal_context_mode
    if personal_learning_mode is not None:
        changes["personal_learning_mode"] = personal_learning_mode
    return replace(config, **changes) if changes else config


async def _run_from_configuration(
    personal_context_mode: str | None = None,
    personal_learning_mode: str | None = None,
    reenable_categories: tuple[str, ...] = (),
    gemini_live_diagnostic_plan=None,
    *,
    direct_audio_comparison: bool = False,
) -> None:
    migration_needs_preflight_validation = False
    while True:
        config = _load_voice_config(personal_context_mode, personal_learning_mode)
        configure_logging(config.log_level)
        startup_progress.install()  # after logging: configuring clears handlers
        if has_pending_gemini_live_migration(config.gemini_realtime_model):
            migration_needs_preflight_validation = True
            LOGGER.warning(
                "Recovered pending provider model migration from durable journal; "
                "startup preflight remains rollback-protected"
            )

        startup_lifecycle = await _reconcile_provider_model_lifecycle(config)
        if startup_lifecycle is not None and startup_lifecycle.migrated:
            migration_needs_preflight_validation = True
            LOGGER.warning(
                "Provider model lifecycle migration completed before startup | "
                "current=%s replacement=%s; reloading machine configuration",
                startup_lifecycle.current_model,
                startup_lifecycle.replacement_model,
            )
            config = _load_voice_config(personal_context_mode, personal_learning_mode)

        if reenable_categories:
            config = replace(
                config, personal_learning_reenable_categories=reenable_categories
            )

        self_awareness: SelfAwarenessRuntime | None = None
        try:
            self_awareness = SelfAwarenessRuntime()
        except Exception as exc:  # noqa: BLE001 - diagnostics must not block startup
            LOGGER.warning(
                "Self-awareness evidence is unavailable; continuing without it: %s",
                type(exc).__name__,
            )

        lifecycle_trigger = asyncio.Event()
        rollback_trigger = asyncio.Event()
        try:
            if self_awareness is None:
                require_startup_preflight(config)
                runtime = build_production_voice_runtime(
                    config,
                    **(
                        {"gemini_live_diagnostic_plan": gemini_live_diagnostic_plan}
                        if gemini_live_diagnostic_plan is not None
                        else {}
                    ),
                    **(
                        {"direct_audio_comparison": True}
                        if direct_audio_comparison
                        else {}
                    ),
                    provider_lifecycle_trigger=lifecycle_trigger,
                    provider_migration_rollback_trigger=rollback_trigger,
                )
            else:
                record_foundation_health(self_awareness)
                require_startup_preflight_with_health(config, self_awareness)
                runtime = build_production_voice_runtime(
                    config,
                    **(
                        {"gemini_live_diagnostic_plan": gemini_live_diagnostic_plan}
                        if gemini_live_diagnostic_plan is not None
                        else {}
                    ),
                    self_awareness=self_awareness,
                    **(
                        {"direct_audio_comparison": True}
                        if direct_audio_comparison
                        else {}
                    ),
                    provider_lifecycle_trigger=lifecycle_trigger,
                    provider_migration_rollback_trigger=rollback_trigger,
                )
        except StartupPreflightError:
            rollback_result = (
                await _rollback_provider_model_lifecycle(config)
                if migration_needs_preflight_validation
                else None
            )
            rolled_back = bool(
                rollback_result is not None and rollback_result.status == "rolled_back"
            )
            if self_awareness is not None:
                self_awareness.close()
            if rolled_back:
                migration_needs_preflight_validation = False
                LOGGER.error(
                    "Provider model migration failed startup preflight; "
                    "previous model restored and startup will retry"
                )
                continue
            raise

        # A local recovery request is attempted only by the first built controller.
        # Provider model recycling must not silently request it again.
        reenable_categories = ()
        migration_needs_preflight_validation = False
        start_opt_in_ui()
        attach_work_projection(getattr(runtime, "_work_runtime", None))
        attach_diagnostics_projection(
            vision_service=getattr(runtime, "_vision_service", None),
            self_awareness=self_awareness,
        )
        migrated = asyncio.Event()
        lifecycle_task = (
            asyncio.create_task(
                _run_provider_model_lifecycle_watch(
                    config,
                    runtime,
                    migrated,
                    lifecycle_trigger,
                    rollback_trigger,
                ),
                name="jarvis-provider-model-lifecycle-watch",
            )
            if config.ai_provider == "gemini"
            else None
        )
        try:
            await runtime.run()
        finally:
            if lifecycle_task is not None and not lifecycle_task.done():
                lifecycle_task.cancel()
                await asyncio.gather(lifecycle_task, return_exceptions=True)
            if self_awareness is not None:
                self_awareness.close()
            stop_opt_in_ui()

        if migrated.is_set():
            migration_needs_preflight_validation = True
            LOGGER.warning(
                "Reloading JARVIS after automatic provider model lifecycle migration"
            )
            continue
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the normal local JARVIS voice assistant"
    )
    parser.add_argument(
        "--personal-context",
        choices=("off", "apply"),
        default=None,
        help="Use current canonical owner memory with fresh per-request consent",
    )
    parser.add_argument(
        "--personal-learning",
        choices=("off", "apply"),
        default=None,
        help="Open an owner-operated automatic memory session at startup",
    )
    from jarvis.personal_learning_scope import SUPPRESSION_KEYS

    parser.add_argument(
        "--reenable-learning-category",
        choices=sorted(SUPPRESSION_KEYS),
        action="append",
        default=[],
        help="Explicitly restore one suppressed category with a separate Windows Hello approval",
    )
    parser.add_argument(
        "--gemini-live-diagnostic-plan",
        type=Path,
        default=None,
        help="Bounded whole-app fault plan; requires separate exact financial approval",
    )
    parser.add_argument(
        "--daily-driver-direct-audio",
        action="store_true",
        help="Opt-in single-queue native PCM comparison; not qualified for daily use",
    )
    args = parser.parse_args(argv)
    from jarvis.voice.daily_defaults import apply_daily_defaults

    apply_daily_defaults()
    from jarvis.performance.cpu_threads import apply_cpu_thread_defaults
    from jarvis.performance.priority import raise_process_priority

    raise_process_priority()
    apply_cpu_thread_defaults()  # before the vision stack first imports PyTorch
    if args.daily_driver_direct_audio and (
        args.personal_context != "off"
        or args.personal_learning != "off"
        or args.gemini_live_diagnostic_plan is not None
        or args.reenable_learning_category
    ):
        parser.error(
            "direct audio comparison requires both personal modes off and no other diagnostic"
        )
    if args.gemini_live_diagnostic_plan is not None:
        from jarvis.voice.gemini_live_diagnostics import load_live_diagnostic_plan

        plan = load_live_diagnostic_plan(args.gemini_live_diagnostic_plan)
        if plan.scope != "whole_app_diagnostic":
            parser.error("normal voice diagnostics require a whole_app_diagnostic plan")
        asyncio.run(
            _run_from_configuration(
                args.personal_context,
                args.personal_learning,
                tuple(dict.fromkeys(args.reenable_learning_category)),
                gemini_live_diagnostic_plan=plan,
            )
        )
        return 0
    if args.reenable_learning_category and args.personal_learning != "apply":
        parser.error("--reenable-learning-category requires --personal-learning apply")
    if args.personal_learning == "apply" and args.personal_context == "off":
        parser.error("--personal-learning apply requires --personal-context apply")
    try:
        if args.daily_driver_direct_audio:
            asyncio.run(
                _run_from_configuration(
                    args.personal_context,
                    args.personal_learning,
                    direct_audio_comparison=True,
                )
            )
        elif args.reenable_learning_category:
            asyncio.run(
                _run_from_configuration(
                    args.personal_context,
                    args.personal_learning,
                    tuple(dict.fromkeys(args.reenable_learning_category)),
                )
            )
        elif args.personal_learning is None:
            asyncio.run(_run_from_configuration(args.personal_context))
        else:
            asyncio.run(
                _run_from_configuration(args.personal_context, args.personal_learning)
            )
        return 0
    except StartupPreflightError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        LOGGER.info("JARVIS voice runtime stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
