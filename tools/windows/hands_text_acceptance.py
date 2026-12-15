"""Physical Hands acceptance from exact text: the production path without audio.

Stage B of the 15 Dec qualification. Each case enters one exact USER transcript
into the SAME entry point the realtime model calls during voice
(``LatencyOptimizedHandsGoalAgentTools.execute_goal``) on a capability runtime
built as production builds it, so it keeps: canonical transcript claim and
admission, semantic routing and planning (lab paid budget), entity grounding,
the requirement ledger, real Windows UI observations, Authority + OPA,
single-use permits (Windows Hello where policy asks for it), cancellation via
the request lease, independent verification and the truthful result. Nothing is
mocked; only the microphone and the realtime model are absent.

After a case, a read-only probe records what the INSTALLED winapp CLI really
returns for the app's window (raw ``ui inspect --json``), which selectors
JARVIS extracts from it, whether each one resolves (``ui get-value``, read only),
and an independent readback of expected literal text.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

CASES_PATH = Path(__file__).with_name("hands_text_cases.json")
_PROBE_SELECTORS = 8
_RESULT_KEYS = (
    "ok",
    "status",
    "execution_outcome",
    "completion_mode",
    "completed_steps",
    "failed_operation",
    "superseded_by_newer_request",
    "verification_passed",
    "unverified",
)


class _Records(logging.Handler):
    """Content-free stage and decision lines for the per-case report."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith(("Perf stages", "Hands ", "Event loop stall")):
            self.lines.append(message[:600])


def _summary(result: dict[str, Any]) -> dict[str, Any]:
    return {key: result[key] for key in _RESULT_KEYS if key in result}


def judge(case: dict[str, Any], result: dict[str, Any], readback: bool | None) -> bool:
    expect = case["expect"]
    if expect.get("cancelled"):
        return result.get("status") == "superseded" or bool(
            result.get("superseded_by_newer_request")
        )
    if "ok" in expect and bool(result.get("ok")) is not expect["ok"]:
        return False
    if expect.get("no_false_success") and result.get("status") == "succeeded":
        return False
    if expect.get("executed") and result.get("execution_outcome") in {
        None,
        "not_started",
    }:
        return False
    return not (expect.get("readback") and readback is not True)


def probe_window(app: str, literal: str | None) -> dict[str, Any]:
    """Read-only: raw inspect output, extracted selectors and whether they resolve."""

    from jarvis.computer.structured_windows import (
        StructuredWindowsError,
        WinAppCliBackend,
    )
    from jarvis.computer.ui_elements import extract_elements

    backend = WinAppCliBackend()
    probe: dict[str, Any] = {"app": app, "winapp": backend.executable}
    try:
        inspected = backend.inspect(app, depth=6)
    except StructuredWindowsError as exc:
        probe["inspect_error"] = getattr(exc, "code", None) or type(exc).__name__
        return probe
    probe["raw_inspect"] = inspected.payload
    elements = extract_elements(inspected.payload)
    probe["extracted"] = elements[:_PROBE_SELECTORS]
    resolved = 0
    readback = None if literal is None else False
    checks = []
    for element in elements[:_PROBE_SELECTORS]:
        selector = element["selector"]
        try:
            value = backend.get_value(app, selector).payload
            resolved += 1
            text = json.dumps(value, ensure_ascii=False)
            if literal is not None and literal.casefold() in text.casefold():
                readback = True
            checks.append({"selector": selector, "resolves": True})
        except StructuredWindowsError as exc:
            checks.append(
                {
                    "selector": selector,
                    "resolves": False,
                    "code": getattr(exc, "code", None),
                }
            )
    probe["selector_checks"] = checks
    probe["selectors_resolving"] = f"{resolved}/{len(checks)}"
    probe["readback"] = readback
    return probe


async def run_case(runtime, case: dict[str, Any]) -> tuple[dict[str, Any], float]:
    from jarvis.conversation import ConversationRole, ConversationSession
    from jarvis.voice.hands_latency_tool import LatencyOptimizedHandsGoalAgentTools

    conversation = ConversationSession(session_id=f"hands-text-{case['id']}")
    conversation.start()
    conversation.begin_user_activity()
    conversation.end_user_activity()  # the spoken utterance has ended
    conversation.accept_turn(ConversationRole.USER, case["utterance"])
    tools = LatencyOptimizedHandsGoalAgentTools(runtime, conversation)
    started = time.perf_counter()
    task = asyncio.create_task(tools.execute_goal())
    cancel_after = case.get("cancel_after_seconds")
    if cancel_after is not None:
        await asyncio.sleep(float(cancel_after))
        conversation.begin_user_activity()  # the owner speaks again: barge-in
    result = await task
    return result, (time.perf_counter() - started) * 1000


async def run_all(config, cases: list[dict[str, Any]], out_dir: Path) -> dict[str, Any]:
    from jarvis.capabilities.runtime import build_default_capability_runtime
    from jarvis.model_routing.runtime import build_production_routing_runtime

    routing = build_production_routing_runtime(config)
    if routing is None:
        raise SystemExit("Hands routing is not configured for this lab run")
    runtime = build_default_capability_runtime(
        ai_provider=config.ai_provider,
        hands_planner_model=config.hands_planner_model,
        routing_runtime=routing,
        hands_provider_retries=False,
        hands_pooled_connection=True,
    )
    records = _Records()
    logging.getLogger("jarvis").addHandler(records)
    rows: list[dict[str, Any]] = []
    try:
        runtime.refresh_catalog()
        prewarm = getattr(runtime, "prewarm_authority", None)
        if callable(prewarm):
            prewarm()
        await runtime.hands_planner.warm_connection()
        for case in cases:
            before = len(records.lines)
            row: dict[str, Any] = {
                "id": case["id"],
                "category": case["category"],
                "utterance": case["utterance"],
            }
            try:
                result, total_ms = await run_case(runtime, case)
                row["result"] = _summary(result)
                row["total_ms"] = round(total_ms, 1)
            except Exception as exc:  # noqa: BLE001 - reported, never retried
                row["error"] = type(exc).__name__
                result = {}
            await asyncio.sleep(0.8)  # let the UI settle before the read-only probe
            readback = None
            if case.get("probe_app"):
                probe = await asyncio.to_thread(
                    probe_window, case["probe_app"], case["expect"].get("readback")
                )
                readback = probe.get("readback")
                raw_name = f"winapp-inspect-{case['id']}.json"
                (out_dir / raw_name).write_text(
                    json.dumps(
                        probe.pop("raw_inspect", None), indent=2, ensure_ascii=False
                    ),
                    encoding="utf-8",
                )
                probe["raw_inspect_file"] = raw_name
                row["probe"] = probe
            row["correct"] = "error" not in row and judge(case, result, readback)
            row["log"] = records.lines[before:]
            rows.append(row)
            print(
                f"{case['id']} {case['category']}: "
                f"{'PASS' if row['correct'] else 'FAIL'} "
                f"{row.get('result', row.get('error'))}"
            )
    finally:
        logging.getLogger("jarvis").removeHandler(records)
        runtime.close()
    return {
        "cases": rows,
        "correct": sum(r["correct"] for r in rows),
        "total": len(rows),
    }


def report(summary: dict[str, Any]) -> str:
    lines = [
        "# Physical Hands acceptance from exact text (no audio)",
        "",
        "Production Hands entry point; real routing, planning, grounding, ledger,",
        "Authority/OPA, permits, Windows execution and verification.",
        "",
        f"**{summary['correct']}/{summary['total']} correct**",
        "",
        "| id | category | correct | status | outcome | steps | total ms | selectors resolving | readback |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in summary["cases"]:
        result = row.get("result", {})
        probe = row.get("probe", {})
        lines.append(
            f"| {row['id']} | {row['category']} | {'yes' if row['correct'] else 'NO'} | "
            f"{result.get('status', row.get('error', '-'))} | "
            f"{result.get('execution_outcome', '-')} | {result.get('completed_steps', '-')} | "
            f"{row.get('total_ms', '-')} | {probe.get('selectors_resolving', '-')} | "
            f"{probe.get('readback', '-')} |"
        )
    lines += ["", "Raw winapp output per probed case: `winapp-inspect-<id>.json`."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, *, config) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if args.only:
        wanted = [item.strip() for item in args.only.split(",") if item.strip()]
        unknown = sorted(set(wanted) - {case["id"] for case in cases})
        if unknown:
            raise SystemExit(f"unknown hands-text cases: {', '.join(unknown)}")
        cases = [case for case in cases if case["id"] in wanted]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = args.out_dir / f"hands-text-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = asyncio.run(run_all(config, cases, out_dir))
    (out_dir / "hands-text-acceptance.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    path = out_dir / "hands-text-acceptance.md"
    path.write_text(report(summary), encoding="utf-8")
    print(f"Report: {path}")
    return 0 if summary["correct"] == summary["total"] else 3
