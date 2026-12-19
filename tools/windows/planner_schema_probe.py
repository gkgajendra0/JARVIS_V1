"""Owner-authorized real-provider probe: does Gemini serve the Hands planner envelope?

15 Dec 2026 (Windows probe): Gemini rejected four production planner schemas
with HTTP 400 "The specified schema produces a constraint that has too many
states for serving" (g08, media, app_ui, the largest 5-group union). The
provider now sees one stable envelope (``HandsPlannerEnvelope``) for every
shortlist; parameters and the requirement ledger travel as JSON text and are
validated locally by the typed contracts.

Modes:
* default (targeted): ONE request for each of the four previously rejected
  shortlists - the envelope plus that shortlist's real operation catalogue;
* ``--all``: every route group's shortlist plus the largest 5-group union.

Each request is sent exactly as production sends it (Interactions transport,
qualified paid model and thinking level, the real planner system prompt), with
a fictional goal. A served answer is also decoded locally, so the report shows
both provider acceptance and whether the turn passes the typed contracts.

Spending: the paid credential only (``JARVIS_GEMINI_PAID_API_KEY``). Output is
capped per request; the maximum cost is printed and nothing is sent unless
``--max-usd`` covers it. HTTP 400/500 are documented as not charged.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

MODEL = "gemini-3.1-flash-lite"
THINKING = "minimal"
GOAL = "Open Notepad and then type hello world."  # fictional, as case g08


REJECTED_15_DEC = ("g08", "group:media", "group:app_ui")


def shortlists(all_routes: bool) -> list[tuple[str, tuple[str, ...]]]:
    from jarvis.hands import orchestrator as o

    names = {key: ops for key, _, ops in o._ROUTE_GROUP_SPECS}

    def expand(selected):
        keys = list(selected)
        for key in selected:
            for extra in o._SAFE_RELATED_GROUPS.get(key, ()):
                if extra not in keys:
                    keys.append(extra)
        out: list[str] = []
        for key in keys:
            for operation in names[key]:
                if operation not in out:
                    out.append(operation)
        return tuple(out)

    items = [("g08", ("open_app", "close_app", "execute_windows_plan"))]
    items += [(f"group:{key}", expand((key,))) for key in names]
    largest = max((expand(sel) for sel in itertools.combinations(names, 5)), key=len)
    items.append((f"largest-5-group-union({len(largest)})", largest))
    if all_routes:
        return items
    return [
        item
        for item in items
        if item[0] in REJECTED_15_DEC or item[0].startswith("largest-5-group-union")
    ]


def build_requests(all_routes: bool = False) -> list[dict[str, Any]]:
    from jarvis.hands.contracts import HandsPlannerEnvelope, parameter_model_for
    from jarvis.hands.planner import _PLANNER_SYSTEM_PROMPT
    from jarvis.hands.registry import HandsCapabilityRegistry

    registry = {op.operation: op for op in HandsCapabilityRegistry.default().operations}

    def payload(operations):
        return {
            "latest_user_goal": GOAL,
            "recent_user_turns": [GOAL],
            "candidate_operations": [
                {
                    "operation": name,
                    "domain": registry[name].domain.value,
                    "description": registry[name].description,
                    "parameter_schema": parameter_model_for(name).model_json_schema(),
                }
                for name in operations
                if name in registry
            ],
            "observations": [],
        }

    requests = []
    for label, operations in shortlists(all_routes):
        requests.append(
            {
                "label": label,
                "operations": operations,
                "model": HandsPlannerEnvelope,
                "payload": payload(operations),
            }
        )
    for request in requests:
        request["system_prompt"] = _PLANNER_SYSTEM_PROMPT
        request["bytes"] = (
            len(
                (
                    _PLANNER_SYSTEM_PROMPT
                    + json.dumps(request["payload"], ensure_ascii=False, sort_keys=True)
                    + json.dumps(
                        request["model"].model_json_schema(), ensure_ascii=False
                    )
                ).encode()
            )
            + 1024
        )
    return requests


def max_cost_usd(requests, cap: int, today: dt.date) -> float:
    import paid_planner_benchmark as paid

    price_in, price_out = paid.price(MODEL, today)
    # A UTF-8 byte is an upper bound on text tokens.
    return sum((r["bytes"] * price_in + cap * price_out) / 1_000_000 for r in requests)


def decode_verdict(parsed, operations) -> str:
    """Whether a served answer passes the local typed contracts (code if not)."""

    from jarvis.hands.contracts import PlannerResponseError, decode_planner_envelope

    try:
        turn = decode_planner_envelope(parsed, tuple(operations))
    except PlannerResponseError as exc:
        return f"rejected:{exc.code}"
    if turn.action is not None:
        return f"action:{turn.action.operation}"
    return "clarification" if turn.clarification_question else "complete"


def classify(error: BaseException | None) -> dict[str, Any]:
    from jarvis.provider_resilience import provider_error_summary, received_http_status

    if error is None:
        return {"verdict": "accepted"}
    status = received_http_status(error)
    detail = provider_error_summary(error)
    if status == 400:
        verdict = "rejected_http_400"
    elif status is None and type(error).__name__ in {
        "StructuredOutputError",
        "PlannerResponseError",
        "ValidationError",
        "JSONDecodeError",
    }:
        # The provider served the schema and answered; only the content differed.
        verdict = "accepted"
    else:
        verdict = "inconclusive"
    return {"verdict": verdict, **detail}


async def run(args) -> int:
    import paid_planner_benchmark as paid

    today = dt.datetime.now().astimezone().date()
    requests = build_requests(args.all)
    maximum = max_cost_usd(requests, args.max_output_tokens, today)
    print(f"Planner schema probe: {len(requests)} requests to {MODEL} ({THINKING}).")
    for request in requests:
        print(
            f"  {request['label']}: {request['model'].__name__}, ~{request['bytes']} bytes"
        )
    print(f"MAXIMUM estimated cost: ${maximum:.4f} USD (upper bound).")
    if args.dry_run:
        print("Dry run: nothing was sent.")
        return 0
    if not os.environ.get(paid.PAID_REF, "").strip():
        print(f"{paid.PAID_REF} is not set in this session; nothing was sent.")
        return 2
    if args.max_usd is None or args.max_usd < maximum:
        print(f"Not sent: pass --max-usd of at least {maximum:.4f} to approve.")
        return 3
    adapter = paid.build_paid_adapter(MODEL, "interactions", args.max_output_tokens)
    adapter.plan_thinking_level = THINKING
    rows: list[dict[str, Any]] = []
    try:
        for index, request in enumerate(requests, 1):
            started = time.perf_counter()
            error: BaseException | None = None
            decoded = "-"
            try:
                telemetry = await adapter.parse_with_telemetry(
                    system_prompt=request["system_prompt"],
                    input_payload=request["payload"],
                    response_model=request["model"],
                )
            except Exception as exc:  # noqa: BLE001 - recorded as evidence
                error = exc
            else:
                decoded = decode_verdict(telemetry.parsed, request["operations"])
            row = {
                "label": request["label"],
                "schema": request["model"].__name__,
                "bytes": request["bytes"],
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
                **classify(error),
                "decoded": decoded,
            }
            rows.append(row)
            print(
                f"[{index}/{len(requests)}] {row['label']}: {row['verdict']}"
                f" (local decode: {row['decoded']})"
                + (
                    f" HTTP {row.get('http_status')} {row.get('provider_status', '')}"
                    f" {row.get('message', '')}"
                    if row["verdict"] != "accepted"
                    else ""
                ),
                flush=True,
            )
            await asyncio.sleep(args.interval)
    finally:
        await adapter.aclose()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    data = {"model": MODEL, "thinking": THINKING, "maximum_usd": maximum, "rows": rows}
    (args.out_dir / f"planner-schema-probe-{stamp}.json").write_text(
        json.dumps(data, indent=2, default=str), encoding="utf-8"
    )
    lines = [
        "# Planner schema probe (real provider)",
        "",
        f"Model {MODEL}, thinking {THINKING}, Interactions transport. Fictional goal.",
        "",
        "| request | schema | bytes | verdict | local decode | HTTP | provider status | message |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['label']} | {r['schema']} | {r['bytes']} | {r['verdict']} | "
            f"{r['decoded']} | "
            f"{r.get('http_status') or '-'} | {r.get('provider_status', '-')} | "
            f"{r.get('message', '-')} |"
        )
    out = args.out_dir / f"planner-schema-probe-{stamp}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(out)
    # 0 only when the provider served the envelope for every shortlist.
    return 0 if all(r["verdict"] == "accepted" for r in rows) else 5


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--max-usd", type=float, default=None)
    parser.add_argument("--max-output-tokens", type=int, default=512)
    parser.add_argument("--interval", type=float, default=1.5)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--all",
        action="store_true",
        help="every route group's shortlist plus the largest union (after targeted)",
    )
    args = parser.parse_args(argv)
    if not 64 <= args.max_output_tokens <= 2048:
        raise SystemExit("--max-output-tokens must be 64-2048")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
