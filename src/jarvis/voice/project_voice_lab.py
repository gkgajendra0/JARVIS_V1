"""Isolated Windows VOICE lab for project conversation memory (opt-in).

Runs the normal production voice runtime (wake word, barge-in, Gemini Live,
tools) against an isolated, exact-source project-memory lab profile. The lab
root is shared with ``jarvis.voice.project_memory_lab`` at the same commit, so
/projects, /inspect and /forget can be checked in the text lab between voice
runs (never at the same time: both take the lab's OS lock).

Production memory is never opened or copied: startup refuses unless the memory
database resolves inside the lab. Paid fallback is disabled. ``--baseline``
runs the identical runtime with project memory off, for latency/token
comparison in ``voice-usage.jsonl``.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

# The ONLY tools Gemini can see or call in each lab mode, enforced in code by
# VoiceRuntimeController (restrict_tools). Hands, desktop/file control,
# capability acquisition, research, work and vision are withheld. Canonical
# memory operations are opt-in below; authority services still enforce consent.
BASELINE_TOOLS = frozenset({"enter_standby"})
# Project memory's own tools: context, older-history search and forgetting.
PROJECT_TOOLS = frozenset(
    {"prepare_project_turn", "search_project_history", "forget_saved_history"}
)
PROJECT_MEMORY_TOOLS = frozenset({"enter_standby"}) | PROJECT_TOOLS
# --personal-context only: the production read-only personal tools. Memory
# writes (remember/correct/forget) stay withheld and automatic learning is not
# started (automatic_learning=False) unless --personal-learning opts in; facts
# are seeded beforehand.
PERSONAL_READ_TOOLS = frozenset(
    {
        "personal_context_catalog",
        "read_personal_context",
        "read_personal_context_for_question",
        "prepare_conversation_topic",
        "resume_conversation_topic",
    }
)


# --personal-learning with --personal-context only: production receipt/status
# and explicit personal operations. These are the original governed tools:
# explicit mutations still require current user intent and fresh Windows Hello.
PERSONAL_LEARNING_TOOLS = frozenset(
    {"memory_status", "remember_memory", "correct_memory", "forget_memory"}
)


def lab_tool_allowlist(
    *,
    baseline: bool,
    personal: bool = False,
    learning: bool = False,
    on_demand_personal: bool = False,
) -> frozenset[str]:
    if baseline:
        return BASELINE_TOOLS
    allowed = BASELINE_TOOLS if on_demand_personal else PROJECT_MEMORY_TOOLS
    if personal:
        allowed |= PERSONAL_READ_TOOLS
        if learning:
            allowed |= PERSONAL_LEARNING_TOOLS
    return allowed


def managed_tool_path(source_profile: Path, environ=None) -> Path | None:
    """The installed profile's managed winapp directory, for this process.

    Production starts Jarvis through Set-JarvisStorage.ps1, which puts
    ``<state>\\tools\\winapp`` on PATH; Hands resolves ``winapp`` from PATH. The
    lab launcher did not, so every open_app/close_app reported "unavailable"
    (live qualification at 8155df0d). The same read-only directory is added to
    this lab process's PATH only; no policy or tool selection changes.
    """
    import shutil

    env = os.environ if environ is None else environ
    if shutil.which("winapp", path=env.get("PATH")):
        return None
    candidate = Path(source_profile).resolve().parent / "tools" / "winapp"
    if not (candidate / "winapp.exe").is_file():
        return None
    entries = [e for e in env.get("PATH", "").split(os.pathsep) if e]
    env["PATH"] = os.pathsep.join([str(candidate), *entries])
    return candidate


SPEAKER_EVIDENCE_THRESHOLD = 0.45  # experimental; kept fixed for evaluation


def prepare_speaker_evidence(source_profile: Path, lab: Path, environ=None) -> dict:
    """Use the owner's enrolled voice template in this lab without touching
    the live store: copy the identity database into the lab (the live file is
    only read) and point the speaker model at the installed CAM++ file. A
    missing template or model refuses the run (no download)."""
    import shutil

    from jarvis.identity.speaker_assets import CAMPP_MODEL_FILENAME

    env = os.environ if environ is None else environ
    state = Path(source_profile).resolve().parent
    identity = state / "identity" / "owner_identity.db"
    model = state / "models" / "speaker" / CAMPP_MODEL_FILENAME
    if not identity.is_file():
        raise RuntimeError(f"enrolled owner identity store not found: {identity}")
    if not model.is_file():
        raise RuntimeError(f"installed speaker model not found: {model}")
    copy_dir = Path(lab).resolve() / "identity"
    copy_dir.mkdir(parents=True, exist_ok=True)
    copy = copy_dir / "owner_identity.db"
    if not copy.exists():
        shutil.copy2(identity, copy)
    env["JARVIS_IDENTITY_DATA_DIR"] = str(copy_dir)
    env["JARVIS_SPEAKER_MODEL_PATH"] = str(model)
    return {"identity_copy": copy, "model": model}


def voice_lab_config(
    config,
    *,
    personal: bool = False,
    speaker_evidence: bool = False,
    speaker_evidence_observe: bool = False,
):
    """``personal`` turns on saved personal context as production's
    ``--personal-learning apply`` does (the startup learning session, which
    grants question-bound reads), against this lab's isolated memory only.
    The learning mode is needed for that read authority; run_voice_lab then
    builds the runtime with automatic_learning=False so no personal facts are
    extracted from conversation, unless ``--personal-learning`` asks for
    production's automatic learning (into this lab's memory only)."""
    if config.ai_provider != "gemini":
        raise ValueError("existing Gemini configuration required")
    mode = "apply" if personal else "off"
    return replace(
        config,
        memory_enabled=True,
        personal_context_mode=mode,
        personal_learning_mode=mode,
        personal_learning_reenable_categories=(),
        memory_candidate_extraction_enabled=False,
        memory_semantic_recall_model=None,
        work_orchestration_enabled=False,
        github_promotion_enabled=False,
        chatgpt_plan_enabled=False,
        show_transcript=True,
        vision_enabled=False,
        # --speaker-evidence: the enrolled-speaker score per transcript, with
        # the R2-D candidates enforced in this lab only (normal Jarvis keeps
        # them off).
        # --speaker-evidence-observe: scored and logged per transcript, nothing
        # enforced and the follow-up window unchanged (measurement runs).
        speaker_shadow_enabled=speaker_evidence or speaker_evidence_observe,
        speaker_evidence_enforcement=speaker_evidence,
        follow_up_window_bounded=speaker_evidence,
        speaker_owner_min_cosine=(
            SPEAKER_EVIDENCE_THRESHOLD
            if speaker_evidence or speaker_evidence_observe
            else config.speaker_owner_min_cosine
        ),
        active_speaker_shadow_enabled=False,
        pocket3_native_tracking_enabled=False,
        # Free credential lane only: the isolated lab never spends paid budget.
        gemini_fallback=replace(config.gemini_fallback, enabled=False),
    )


def require_isolated_memory(lab: Path) -> Path:
    from jarvis.memory.runtime import default_memory_database_path

    database = default_memory_database_path().resolve()
    if database.parent != lab.resolve():
        raise RuntimeError("memory database is not inside the isolated lab; refusing")
    return database


def project_memory_factory(
    memory_runtime, capability_runtime, diagnostics=None, *, fast_path=True
):
    from jarvis.voice.project_memory_lab import standard_history_source
    from jarvis.voice.project_voice import VoiceProjectMemory

    return VoiceProjectMemory(
        memory_runtime,
        capability_runtime,
        source_clearance=standard_history_source,
        diagnostics=diagnostics,
        fast_path=fast_path,
    )


async def run_voice_lab(
    config,
    lab: Path,
    *,
    baseline: bool,
    runtime_builder=None,
    diagnostics=None,
    fast_path: bool = True,
    qualification: bool = False,
    personal: bool = False,
    learning: bool = False,
    parallel_input: bool = False,
    acoustic_evidence: bool = False,
    on_demand_personal: bool = False,
    quiet_wake: bool = False,
):
    """``learning`` (only with ``personal``) keeps production's automatic
    personal learning on, writing to this lab's memory only.

    ``diagnostics`` (VoiceDiagnostics) only with explicit --record-diagnostics.

    ``fast_path=False`` (--tool-only-memory) keeps the earlier behaviour: every
    request goes through prepare_project_turn. For A/B latency comparisons.
    """
    from dataclasses import replace

    from jarvis.voice.voice_usage_meter import VoiceUsageMeter

    # The lab decides memory itself: a production flag in the machine profile
    # must never add project memory to a -Baseline run.
    if getattr(config, "project_memory_mode", "off") != "off":
        config = replace(config, project_memory_mode="off")

    if runtime_builder is None:
        from jarvis.voice.production_runtime import build_production_voice_runtime

        runtime_builder = build_production_voice_runtime
    if qualification and (baseline or diagnostics is None):
        raise ValueError("qualification needs project memory and diagnostics")
    if learning and not personal:
        raise ValueError("automatic learning needs saved personal context")
    if on_demand_personal and (
        baseline
        or qualification
        or not personal
        or not fast_path
        or parallel_input
        or config.ai_provider != "gemini"
        or not config.memory_enabled
        or config.personal_context_mode != "apply"
        or config.personal_learning_mode != "apply"
        or not config.speaker_shadow_enabled
        or not config.speaker_evidence_enforcement
        or not config.follow_up_window_bounded
        or config.gemini_fallback.enabled
        or diagnostics is None
    ):
        raise ValueError(
            "On-demand personal needs the restricted diagnostic Gemini "
            "speaker-evidence lab without project preparation or parallel input"
        )
    if quiet_wake and not on_demand_personal:
        raise ValueError("Quiet wake requires the OnDemandPersonal lab")
    if acoustic_evidence and not (parallel_input or on_demand_personal):
        raise ValueError("acoustic evidence requires ParallelInput or OnDemandPersonal")
    if parallel_input and (
        baseline
        or not personal
        or diagnostics is None
        or qualification
        or config.ai_provider != "gemini"
        or not config.speaker_evidence_enforcement
        or config.gemini_fallback.enabled
    ):
        raise ValueError(
            "Parallel input needs the restricted diagnostic Gemini speaker-evidence lab"
        )
    transcriber = None
    input_finalizers = set()
    input_cleanup = set()
    if parallel_input:
        import json

        from jarvis.voice.livekit_session import create_free_input_transcriber

        def record_input_usage(record):
            with (lab / "voice-input-usage.jsonl").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(json.dumps(record, sort_keys=True) + "\n")

    def audio_tap(bridge):
        nonlocal transcriber
        tap = diagnostics.audio_tap(bridge) if diagnostics is not None else None
        if not (parallel_input or acoustic_evidence):
            return tap
        finalizer = None
        if parallel_input:
            if transcriber is None:
                transcriber = create_free_input_transcriber(config, record_input_usage)
            from jarvis.voice.parallel_input_finalizer import ParallelInputFinalizer

            finalizer = ParallelInputFinalizer(bridge, transcriber)
            input_finalizers.add(finalizer)

        evidence_scope = None
        input_closed = False
        interrupted_traces = []

        if acoustic_evidence and not parallel_input:
            # Keep the first two interrupted-reply windows, even when a long
            # subsequent answer would overwrite the 30 s rolling trace.
            # Capture only an in-memory snapshot here; seal at wake close.
            def speech_created(event):
                def finished(handle):
                    if (
                        not input_closed
                        and evidence_scope is not None
                        and handle.interrupted
                        and len(interrupted_traces) < 2
                    ):
                        interrupted_traces.append(trace.snapshot())

                event.speech_handle.add_done_callback(finished)

            bridge.livekit_session.on("speech_created", speech_created)

        def close_input():
            nonlocal input_closed
            if input_closed:
                return
            input_closed = True
            if trace is not None and evidence_scope is not None:
                snapshot = trace.finish_scope(evidence_scope)
                for interrupted in interrupted_traces:
                    diagnostics.record_acoustic_trace(interrupted)
                interrupted_traces.clear()
                if snapshot is not None:
                    diagnostics.record_acoustic_trace(snapshot)
            if finalizer is not None:
                import asyncio

                input_finalizers.discard(finalizer)
                task = asyncio.create_task(finalizer.aclose())
                input_cleanup.add(task)
                task.add_done_callback(input_cleanup.discard)

        bridge.add_close_observer(close_input)

        def observe(frame, observed_at):
            nonlocal evidence_scope
            if input_closed:
                return
            if trace is not None and evidence_scope is None:
                # First forwarded conversation frame, not device startup.
                evidence_scope = trace.start_scope()
            if tap is not None:
                tap(frame, observed_at)
            if finalizer is not None:
                finalizer.observe_frame(frame, observed_at)

        return observe

    # Qualification exposes the normal tool set (Hands, research, canonical
    # memory), as the production flag would; the isolated profile is kept.
    allowlist = (
        None
        if qualification
        else lab_tool_allowlist(
            baseline=baseline,
            personal=personal,
            learning=learning,
            on_demand_personal=on_demand_personal,
        )
    )
    meter = VoiceUsageMeter(
        lab / "voice-usage.jsonl",
        mode="baseline"
        if baseline
        else "on_demand_personal"
        if on_demand_personal
        else "project_memory"
        if fast_path
        else "project_memory_tool_only",
        allowed_tools=allowlist,
    )

    def observe_session(session, bridge):
        meter.attach(session, bridge)
        if diagnostics is not None:
            diagnostics.attach(session, bridge)
        if quiet_wake:
            session._jarvis_lab_quiet_wake = True
        if acoustic_evidence:
            session._jarvis_record_request_audio = diagnostics.record_request_audio
        if parallel_input:
            from jarvis.voice.gemini_input_finality import enable_lab_input_binding

            session._jarvis_integrated_lab = True
            session._jarvis_record_request_audio = diagnostics.record_request_audio

            def configure_lab_model(model):
                enable_lab_input_binding(
                    model,
                    lambda: getattr(bridge, "_jarvis_request_audio", None),
                    lambda: bridge.conversation.user_activity_epoch,
                )

            configure_lab_model(session.llm)
            handoff = getattr(bridge, "gemini_handoff", None)
            if handoff is not None:
                handoff.add_model_configurer(configure_lab_model)

    def memory_factory(memory_runtime, capability_runtime):
        return project_memory_factory(
            memory_runtime,
            capability_runtime,
            diagnostics=diagnostics,
            fast_path=fast_path,
        )

    runtime = runtime_builder(
        config,
        voice_session_observer=observe_session,
        # By default saved personal context is read, never learned from, in
        # this lab: the learning session supplies question-bound read authority
        # only. --personal-learning keeps production's automatic learning.
        **({"automatic_learning": False} if personal and not learning else {}),
        **({} if allowlist is None else {"tool_allowlist": allowlist}),
        # This opt-in arm cannot attach a project preload or preparation gate.
        # Existing personal read/learning authority and private-output checks
        # remain active. The production project mode was already forced off.
        **(
            {}
            if baseline or on_demand_personal
            else {"project_memory_factory": memory_factory}
        ),
        **(
            {
                "session_audio_tap": audio_tap
                if parallel_input or acoustic_evidence
                else diagnostics.audio_tap
            }
            if diagnostics is not None or parallel_input
            else {}
        ),
    )
    trace = None
    if parallel_input:
        runtime.audio._integrated_lab_output = True
    if acoustic_evidence:
        from jarvis.voice.acoustic_probe import ApmTrace

        trace = ApmTrace(max_frames=3000, rolling=True, gated=True)
        runtime.audio._lab_acoustic_trace = trace
    try:
        await runtime.run()
    finally:
        if trace is not None:
            # No shutdown snapshot: standby/failed wake audio is not retained.
            trace.restore()
        if transcriber is not None:
            import asyncio

            await asyncio.gather(*(f.aclose() for f in tuple(input_finalizers)))
            if input_cleanup:
                await asyncio.gather(*tuple(input_cleanup), return_exceptions=True)
            await transcriber.aclose()
        if diagnostics is not None:
            await diagnostics.aclose()
    return runtime


def main():
    import argparse
    import asyncio
    import msvcrt

    from jarvis.authority.tooling import (
        resolve_opa_binary,
    )
    from jarvis.config import JarvisConfig
    from jarvis.logging_config import configure_logging
    from jarvis.machine_config import default_machine_config_path, load_machine_settings
    from jarvis.preflight import require_startup_preflight
    from jarvis.voice.project_memory_lab import (
        prepare_project_profile,
        project_lab_environment,
        verify_source,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-root", type=Path, required=True)
    parser.add_argument("--profile", type=Path, default=default_machine_config_path())
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--resume-lab", action="store_true")
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument(
        "--on-demand-personal",
        action="store_true",
        help="Isolated native voice with authorized personal memory tools but "
        "no project preload, project tools or parallel transcription.",
    )
    parser.add_argument(
        "--quiet-wake",
        action="store_true",
        help="With --on-demand-personal: omit the automatic spoken wake "
        "acknowledgement to isolate its generation race. Normal speech remains.",
    )
    parser.add_argument(
        "--tool-only-memory",
        action="store_true",
        help="Project memory without the session preload: every request calls "
        "prepare_project_turn (the earlier behaviour, for A/B comparison).",
    )
    parser.add_argument(
        "--qualification",
        action="store_true",
        help="One focused live qualification: normal tools (Hands, research, "
        "canonical memory) with project memory; requires --record-diagnostics.",
    )
    parser.add_argument(
        "--record-diagnostics",
        action="store_true",
        help="Lab only: keep DPAPI-sealed utterance audio and per-turn records "
        "in this lab (7-day / 5-run retention).",
    )
    parser.add_argument(
        "--parallel-input",
        action="store_true",
        help="Opt-in restricted speaker-evidence lab: one bounded Free Flash-Lite "
        "transcription per question for exact pending-transcript consensus. No Paid fallback.",
    )
    parser.add_argument(
        "--acoustic-evidence",
        action="store_true",
        help="With --parallel-input or --on-demand-personal: seal bounded raw, "
        "processed and render PCM. Native mode also keeps interruption windows. "
        "Diagnostic only.",
    )
    parser.add_argument(
        "--personal-context",
        action="store_true",
        help="Saved personal context with production's question-bound reads; "
        "read-only: no memory write tools and no automatic learning; isolated "
        "lab memory only.",
    )
    parser.add_argument(
        "--personal-learning",
        action="store_true",
        help="With --personal-context: keep production's automatic personal "
        "learning on, so facts the owner states are learned into this lab's "
        "memory; also expose production memory_status and explicit "
        "remember/correct/forget tools with their existing consent checks.",
    )
    parser.add_argument(
        "--speaker-evidence",
        action="store_true",
        help="With --personal-context: score each transcript against the owner's "
        "enrolled voice (template copied into the lab) and enforce the R2-D "
        f"candidates in this lab only: speaker evidence at {SPEAKER_EVIDENCE_THRESHOLD} "
        "and the bounded follow-up window.",
    )
    parser.add_argument(
        "--speaker-evidence-observe",
        action="store_true",
        help="As --speaker-evidence, but nothing is enforced and the follow-up "
        "window is unchanged: each transcript's speaker score is only logged.",
    )
    args = parser.parse_args()
    if args.on_demand_personal and (
        args.baseline
        or args.qualification
        or not args.personal_context
        or not args.speaker_evidence
        or args.speaker_evidence_observe
        or not args.record_diagnostics
        or args.parallel_input
        or args.tool_only_memory
    ):
        parser.error(
            "--on-demand-personal needs --personal-context, --speaker-evidence "
            "and --record-diagnostics; no baseline, qualification, project-only "
            "or parallel input"
        )
    if args.quiet_wake and not args.on_demand_personal:
        parser.error("--quiet-wake needs --on-demand-personal")
    if args.acoustic_evidence and not (args.parallel_input or args.on_demand_personal):
        parser.error(
            "--acoustic-evidence needs --parallel-input or --on-demand-personal"
        )
    if args.personal_context and args.baseline:
        parser.error("--personal-context needs project memory (no --baseline)")
    if args.personal_learning and not args.personal_context:
        parser.error("--personal-learning needs --personal-context")
    if args.speaker_evidence and not args.personal_context:
        parser.error("--speaker-evidence needs --personal-context")
    if args.speaker_evidence_observe and not args.personal_context:
        parser.error("--speaker-evidence-observe needs --personal-context")
    if args.speaker_evidence and args.speaker_evidence_observe:
        parser.error("choose --speaker-evidence or --speaker-evidence-observe")
    if args.qualification and (args.baseline or not args.record_diagnostics):
        parser.error("--qualification needs project memory and --record-diagnostics")
    if os.name != "nt":
        parser.error("requires Windows audio, SQLCipher, DPAPI and Hello")
    repo = Path(__file__).resolve().parents[3]
    verify_source(repo, args.source_commit)
    settings = load_machine_settings(args.profile)
    winapp = managed_tool_path(args.profile)
    if winapp is not None:
        print(f"Hands: using the installed profile's managed winapp at {winapp}")
    tool_paths = (
        {}
        if args.resume_lab
        else {
            "JARVIS_OPA_PATH": resolve_opa_binary(machine_settings=settings).resolve(),
        }
    )
    profile = prepare_project_profile(
        args.profile,
        args.lab_root,
        resume=args.resume_lab,
        commit=args.source_commit,
        tool_paths=tool_paths,
    )
    lab = profile.parent
    with project_lab_environment(profile, repo):
        speaker = None
        if args.speaker_evidence or args.speaker_evidence_observe:
            from jarvis.identity.speaker_shadow import (
                SpeakerShadowRuntimeError,
                build_default_enrolled_speaker_observer,
            )

            try:
                paths = prepare_speaker_evidence(args.profile, lab)
                speaker = build_default_enrolled_speaker_observer()
            except (RuntimeError, SpeakerShadowRuntimeError) as exc:
                parser.error(f"speaker evidence unavailable: {exc}")
        database = require_isolated_memory(lab)
        lock = (lab / "project-memory.lock").open("a+b")
        lock.write(b"0")
        lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            lock.close()
            parser.error("another lab process owns this lab; close it first")
        try:
            config = voice_lab_config(
                JarvisConfig.from_environment(),
                personal=args.personal_context,
                speaker_evidence=args.speaker_evidence,
                speaker_evidence_observe=args.speaker_evidence_observe,
            )
            configure_logging(config.log_level, jsonl_path=lab / "voice-lab.jsonl")
            require_startup_preflight(config)
            mode = (
                "BASELINE (project memory off)"
                if args.baseline
                else "ON-DEMAND PERSONAL (project memory not attached)"
                if args.on_demand_personal
                else "PROJECT MEMORY"
            )
            print(f"VOICE LAB {mode}. Isolated memory: {database}")
            if args.qualification:
                print(
                    "QUALIFICATION: normal tools available, including Hands (real "
                    "desktop actions) and web research. Use only safe actions."
                )
            else:
                print(
                    "Tools Gemini can call: "
                    + ", ".join(
                        sorted(
                            lab_tool_allowlist(
                                baseline=args.baseline,
                                personal=args.personal_context,
                                learning=args.personal_learning,
                                on_demand_personal=args.on_demand_personal,
                            )
                        )
                    )
                    + ". Hands, desktop/file control, capability acquisition, research and work are unavailable."
                )
            print(
                "Normal wake word, barge-in and Gemini Live. Free lane only; no Paid fallback."
            )
            if speaker is not None:
                print(
                    "SPEAKER EVIDENCE (lab only): enrolled owner voice template loaded "
                    f"({speaker.template.prototype_count} prototypes, model "
                    f"{speaker.template.model_id}); copy {paths['identity_copy']}. "
                    f"Threshold {config.speaker_owner_min_cosine:.2f}, enforcement "
                    + (
                        "ON"
                        if config.speaker_evidence_enforcement
                        else "OFF (observe only)"
                    )
                    + ", bounded follow-up window "
                    + ("ON" if config.follow_up_window_bounded else "OFF")
                    + ". Each transcript's status is logged as "
                    "'Speaker evidence | turn_id=...'."
                )
            if args.quiet_wake:
                print(
                    "QUIET WAKE comparison: no automatic spoken acknowledgement; "
                    "ask your question normally. Standby and native barge-in are unchanged."
                )
            if args.on_demand_personal:
                print(
                    "Approve the existing personal learning session in Windows Hello. "
                    "Project history is not attached; personal reads and any enabled "
                    "writes retain request-specific speaker and consent checks. "
                    "This is an isolated comparison, not automatic context routing."
                )
            elif not args.baseline:
                print(
                    "Approve Windows Hello for project history"
                    + (
                        (
                            " and for the personal learning session (saved personal "
                            "context ON, automatic learning ON as in production: "
                            "facts you state are learned into this lab's fictional "
                            "memory only)"
                            if args.personal_learning
                            else " and for the personal learning session (saved "
                            "personal context ON, automatic learning OFF: no new "
                            "personal facts; this lab's fictional memory only)"
                        )
                        if args.personal_context
                        else ""
                    )
                    + ". Then wake Jarvis and talk."
                )
                print(
                    "Use the text lab on this same lab root (-ResumeLab) for /projects, /inspect and /forget, after Ctrl+C here."
                )
            print(
                "Measurements: "
                + str(lab / "voice-usage.jsonl")
                + ". Ctrl+C stops voice."
            )
            diagnostics = None
            if args.record_diagnostics:
                from jarvis.security.dpapi import WindowsDpapiKeyProtector
                from jarvis.voice.voice_diagnostics import VoiceDiagnostics

                diagnostics = VoiceDiagnostics(
                    lab,
                    protector=WindowsDpapiKeyProtector(),
                    preserve_existing=args.parallel_input or args.on_demand_personal,
                )
                print(
                    "DIAGNOSTICS ON: your post-wake microphone audio and per-turn records are "
                    f"kept DPAPI-encrypted in {diagnostics.run_dir} (7 days, last 5 runs). "
                    "Nothing is uploaded beyond normal Gemini Live audio. After Ctrl+C, "
                    "run this launcher again with -DiagnosticsReport."
                )
            asyncio.run(
                run_voice_lab(
                    config,
                    lab,
                    baseline=args.baseline,
                    diagnostics=diagnostics,
                    fast_path=not args.tool_only_memory,
                    qualification=args.qualification,
                    personal=args.personal_context,
                    learning=args.personal_learning,
                    parallel_input=args.parallel_input,
                    acoustic_evidence=args.acoustic_evidence,
                    on_demand_personal=args.on_demand_personal,
                    quiet_wake=args.quiet_wake,
                )
            )
            if diagnostics is not None:
                print(
                    "Report: python -m jarvis.voice.voice_diagnostics report --lab-root "
                    + str(lab)
                )
            if args.qualification:
                print(
                    "Grade: python -m jarvis.voice.project_voice_qualification "
                    "--lab-root " + str(lab)
                )
        except KeyboardInterrupt:
            print("Voice lab stopped.")
        finally:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                lock.close()


if __name__ == "__main__":
    main()
