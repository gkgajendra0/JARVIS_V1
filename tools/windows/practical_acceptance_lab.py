"""Isolated Windows practical-stability acceptance lab (W1-W8).

Run only through ``Start-JarvisPracticalAcceptance.ps1``: frozen commit in a detached
worktree, the existing Python environment, a separate lab profile with its own
memory and audit storage, Free-only Gemini (paid fallback must be disabled unless
the owner passes the explicit, isolated paid-Hands switch - paid_hands_lab.py), research
withheld (only ``use_computer`` and ``enter_standby`` are exposed), personal learning
and background work off. Production configuration, memory and the installed runtime
are never modified.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from dataclasses import replace
from pathlib import Path

from jarvis.authority.tooling import resolve_opa_binary
from jarvis.config import JarvisConfig
from jarvis.logging_config import configure_logging
from jarvis.machine_config import default_machine_config_path, load_machine_settings
from jarvis.preflight import require_startup_preflight
from jarvis.voice.production_runtime import build_production_voice_runtime
from jarvis.voice.project_memory_lab import (
    prepare_project_profile,
    project_lab_environment,
    verify_source,
)
from jarvis.voice.project_voice_lab import (
    managed_tool_path,
    require_isolated_memory,
    voice_lab_config,
)

# operate_app exists only when JARVIS_HANDS_DESKTOP_ENGINE selects an engine.
LAB_TOOLS = frozenset({"use_computer", "operate_app", "enter_standby"})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-label", required=True)
    parser.add_argument("--direct-audio", action="store_true")
    parser.add_argument("--planner-benchmark", type=Path, default=None)
    parser.add_argument("--benchmark-levels", default="default,minimal,low")
    parser.add_argument("--planner-diagnostic", type=Path, default=None)
    parser.add_argument("--planner-recommendation", type=Path, default=None)
    # Paid Hands planner benchmark (JARVIS_GEMINI_PAID_API_KEY only, cost-approved).
    parser.add_argument("--paid-planner-benchmark", type=Path, default=None)
    parser.add_argument("--paid-max-usd", type=float, default=None)
    parser.add_argument("--paid-dry-run", action="store_true")
    parser.add_argument("--paid-repeat", type=int, default=2)
    parser.add_argument("--inr-per-usd", type=float, default=None)
    # Owner-authorized, isolated paid Hands qualification (paid_hands_lab.py).
    parser.add_argument("--paid-hands", action="store_true")
    parser.add_argument("--paid-pricing", type=Path, default=None)
    parser.add_argument("--paid-daily-cap-inr", type=float, default=50.0)
    parser.add_argument("--paid-monthly-cap-inr", type=float, default=200.0)
    parser.add_argument("--paid-ceiling-inr", type=float, default=200.0)
    parser.add_argument("--paid-hands-qualification", type=Path, default=None)
    parser.add_argument("--planner-schema-probe", type=Path, default=None)
    parser.add_argument("--planner-schema-probe-all", action="store_true")
    parser.add_argument(
        "--paid-reconcile", type=Path, default=None, help="JSON file: argv list"
    )
    parser.add_argument("--paid-hands-cases", default="")
    # Stage B: physical Hands from exact text (production entry point, no audio).
    parser.add_argument("--hands-text-acceptance", type=Path, default=None)
    parser.add_argument("--hands-text-cases", default="")
    # HCU desktop engine: model-free physical stage, or the voice log report.
    parser.add_argument("--hcu-hands-acceptance", type=Path, default=None)
    parser.add_argument("--hcu-voice-report", action="store_true")
    args = parser.parse_args()

    verify_source(args.source, args.commit)
    original = default_machine_config_path()
    settings = load_machine_settings(original)
    managed_tool_path(original)
    profile = prepare_project_profile(
        original,
        args.profile,
        resume=args.profile.exists(),
        commit=args.commit,
        tool_paths={
            "JARVIS_OPA_PATH": resolve_opa_binary(machine_settings=settings).resolve()
        },
    )

    async def run(config: JarvisConfig) -> None:
        shadow = None
        spec = os.environ.get("JARVIS_ASR_SHADOW_ENGINE", "").strip()
        if spec:
            from jarvis.asr.shadow import AsrShadowObserver

            # Observation only: compares local recognition with Gemini's canonical
            # transcript in a separate process; it can never act.
            shadow = AsrShadowObserver(spec)
        runtime = build_production_voice_runtime(
            config,
            tool_allowlist=LAB_TOOLS,
            automatic_learning=False,
            direct_audio_comparison=args.direct_audio,
            **({"session_audio_tap": shadow.tap_factory} if shadow else {}),
        )
        try:
            await runtime.run()
        finally:
            if shadow is not None:
                shadow.close()

    with project_lab_environment(profile, args.source):
        database = require_isolated_memory(profile.parent)
        config = voice_lab_config(JarvisConfig.from_environment(), personal=False)
        config = replace(
            config, project_memory_mode="off", visual_computer_use_enabled=False
        )
        if args.planner_schema_probe is not None:
            # Standalone: no voice, Hello, Authority or execution. One planner
            # request per schema with the paid credential, after the displayed
            # maximum cost is approved (-PaidMaxUsd).
            import sys

            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import planner_schema_probe

            probe_args = ["--out-dir", str(args.planner_schema_probe)]
            if args.paid_max_usd is not None:
                probe_args += ["--max-usd", str(args.paid_max_usd)]
            if args.paid_dry_run:
                probe_args.append("--dry-run")
            if args.planner_schema_probe_all:
                probe_args.append("--all")
            raise SystemExit(planner_schema_probe.main(probe_args))
        if args.paid_planner_benchmark is not None:
            # Standalone: no voice, Hello, Authority or execution; the paid
            # credential only, after the displayed maximum cost is approved.
            import sys

            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import planner_diagnostic

            paid_args = [
                "--paid",
                "--out-dir",
                str(args.paid_planner_benchmark),
                "--repeat",
                str(args.paid_repeat),
            ]
            if args.paid_max_usd is not None:
                paid_args += ["--max-usd", str(args.paid_max_usd)]
            if args.paid_dry_run:
                paid_args.append("--dry-run")
            if args.inr_per_usd is not None:
                paid_args += ["--inr-per-usd", str(args.inr_per_usd)]
            raise SystemExit(planner_diagnostic.main(paid_args))
        if config.gemini_fallback.enabled:
            raise SystemExit("Paid Gemini fallback must be disabled for this lab.")
        if args.hcu_hands_acceptance is not None:
            import sys

            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import hcu_hands_acceptance

            log_path = profile.parent / f"acceptance-{args.run_label}.jsonl"
            configure_logging(config.log_level, jsonl_path=log_path)
            raise SystemExit(
                hcu_hands_acceptance.main(
                    ["--out-dir", str(args.hcu_hands_acceptance)]
                    + (["--voice-report"] if args.hcu_voice_report else []),
                    config=config,
                )
            )
        paid_lab = None
        if (
            args.paid_hands
            or args.paid_hands_qualification is not None
            or args.hands_text_acceptance is not None
            or args.paid_reconcile is not None
        ):
            # The only path to paid in this lab: explicit owner switch, Hands scope,
            # lab-only budget and store, reviewed pricing. Production untouched.
            import json
            import sys

            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import paid_hands_lab

            config, paid_lab = paid_hands_lab.isolated_paid_hands_config(
                config,
                lab_root=profile.parent,
                commit=args.commit,
                pricing=args.paid_pricing,
                daily_cap_inr=args.paid_daily_cap_inr,
                monthly_cap_inr=args.paid_monthly_cap_inr,
                ceiling_inr=args.paid_ceiling_inr,
            )
            print("PAID HANDS QUALIFICATION (lab only):")
            print(json.dumps(paid_lab, indent=2))
        if args.paid_reconcile is not None:
            import json

            import paid_budget_reconcile

            raise SystemExit(
                paid_budget_reconcile.main(
                    json.loads(args.paid_reconcile), config=config
                )
            )
        if args.hands_text_acceptance is not None:
            import hands_text_acceptance

            log_path = profile.parent / f"acceptance-{args.run_label}.jsonl"
            configure_logging(config.log_level, jsonl_path=log_path)
            raise SystemExit(
                hands_text_acceptance.main(
                    ["--out-dir", str(args.hands_text_acceptance)]
                    + (
                        ["--only", args.hands_text_cases]
                        if args.hands_text_cases
                        else []
                    ),
                    config=config,
                )
            )
        if args.paid_hands_qualification is not None:
            import paid_hands_qualification

            log_path = profile.parent / f"acceptance-{args.run_label}.jsonl"
            configure_logging(config.log_level, jsonl_path=log_path)
            raise SystemExit(
                paid_hands_qualification.main(
                    ["--out-dir", str(args.paid_hands_qualification)]
                    + (
                        ["--only", args.paid_hands_cases]
                        if args.paid_hands_cases
                        else []
                    ),
                    config=config,
                    lab_summary=paid_lab,
                )
            )
        if args.planner_diagnostic is not None:
            import sys

            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import planner_diagnostic

            raise SystemExit(
                planner_diagnostic.main(
                    [
                        "--out-dir",
                        str(args.planner_diagnostic),
                        "--model",
                        config.hands_planner_model or "gemini-3.5-flash",
                    ]
                )
            )
        if args.planner_recommendation is not None:
            # Evidence from planner_diagnostic.py, applied to THIS lab run only.
            import json

            recommendation = json.loads(
                args.planner_recommendation.read_text(encoding="utf-8")
            )
            config = replace(config, hands_planner_model=recommendation["model"])
            os.environ["JARVIS_HANDS_PLANNER_TRANSPORT"] = recommendation["transport"]
            for kind in ("route", "plan"):
                name = f"JARVIS_HANDS_{kind.upper()}_THINKING_LEVEL"
                level = recommendation[f"{kind}_thinking"]
                if not os.environ.get(name):  # an explicit launcher switch wins
                    if level == "default":
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = level
            print(
                "Planner recommendation applied (lab only):", json.dumps(recommendation)
            )
        if args.planner_benchmark is not None:
            import sys

            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import planner_benchmark

            sys.argv = [
                "planner_benchmark",
                "--out",
                str(args.planner_benchmark),
                "--levels",
                args.benchmark_levels,
                "--model",
                config.hands_planner_model or "gemini-3.5-flash",
            ]
            planner_benchmark.main()
            return
        log_path = profile.parent / f"acceptance-{args.run_label}.jsonl"
        configure_logging(config.log_level, jsonl_path=log_path)
        require_startup_preflight(config)
        print("Candidate:", args.commit)
        print("Run label:", args.run_label)
        print("Isolated profile:", profile)
        print("Isolated memory:", database)
        print("Log:", log_path)
        print(
            "Gemini paid fallback:",
            "HANDS ONLY (owner-authorized lab qualification)"
            if paid_lab is not None
            else False,
        )
        print("Research tool: withheld; allowed tools:", ", ".join(sorted(LAB_TOOLS)))
        print("Direct audio comparison:", args.direct_audio)
        print(
            "Player backlog bound:",
            os.environ.get("JARVIS_PLAYER_BACKLOG_BOUND", "1") != "0",
        )
        print(
            "Local barge-in fallback:",
            os.environ.get("JARVIS_LOCAL_BARGE_IN_FALLBACK", "0") == "1",
        )
        print("Hands planner model:", config.hands_planner_model or "(default)")
        for name in (
            "JARVIS_HANDS_PLANNER_TRANSPORT",
            "JARVIS_STARTUP_PREWARM",
            "JARVIS_GEMINI_SILENCE_MS",
            "JARVIS_HANDS_ROUTE_THINKING_LEVEL",
            "JARVIS_HANDS_PLAN_THINKING_LEVEL",
            "JARVIS_ASR_SHADOW_ENGINE",
            "JARVIS_HANDS_HINT_ROUTING",
            "JARVIS_RUNTIME_OWNER_TRUST",
            "JARVIS_COMTYPES_GEN_DIR",
            "JARVIS_HANDS_DIAGNOSTICS",
        ):
            print(f"{name}:", os.environ.get(name, "(default)"))
        print("Press Ctrl+C to stop.")
        try:
            asyncio.run(run(config))
        except KeyboardInterrupt:
            # Ctrl+C is the normal way to end a voice acceptance run.
            print("Voice run stopped by the owner (Ctrl+C).")
        finally:
            if paid_lab is not None:
                import time as _time

                import paid_hands_lab

                ledger = profile.parent / f"paid-hands-ledger-{args.run_label}.json"
                summary = {}
                try:
                    summary = paid_hands_lab.write_ledger(config, ledger)
                    print("Paid Hands ledger:", ledger)
                    print(json.dumps(summary, indent=2, default=str))
                except Exception as exc:  # noqa: BLE001 - report what we can
                    print("Paid Hands ledger unavailable:", type(exc).__name__, exc)
                out = profile.parent.parent / (
                    "paid-hands-acceptance-report-"
                    + _time.strftime("%Y%m%d-%H%M%S")
                    + ".md"
                )
                try:
                    paid_hands_lab.write_consolidated_report(
                        lab_root=profile.parent,
                        log_path=log_path,
                        ledger=summary,
                        out=out,
                    )
                    print("Consolidated report:", out)
                except Exception as exc:  # noqa: BLE001 - never mask the run
                    print("Consolidated report failed:", type(exc).__name__, exc)


if __name__ == "__main__":
    main()
