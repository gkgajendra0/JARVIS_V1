"""Hands planner benchmark: thinking levels and routing modes vs accuracy (owner-run).

Runs ONLY the planner (route + first next_action) against the real capability
catalogue of this machine; nothing is grounded, authorised or executed. Uses the
owner's Free-tier Gemini key through the existing credential path with SDK retries
disabled, paced by ``--interval`` to stay inside free-tier request limits.

For each configuration (thinking level x routing mode) and each labelled case it
records route/plan latency, thought tokens (from the provider parse log), whether
the routed groups contain the expected operation, and whether the first planned
action matches the expected operation and parameter subset (or the expected
clarification). Report: accuracy and p50/p95 latency per configuration.

Usage (inside the acceptance lab environment, see Start-JarvisPracticalAcceptance):
  python planner_benchmark.py --out report.md --levels default,minimal,low \
      --modes semantic,hint --interval 6
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

CASES_PATH = Path(__file__).with_name("planner_benchmark_cases.json")


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))]


def _matches(case: dict, decision) -> bool:
    expect = case["expect"]
    if expect.get("clarify"):
        return decision.clarification_question is not None
    action = decision.action
    if action is None or action.operation != expect["operation"]:
        return False
    for key, value in (expect.get("parameters") or {}).items():
        actual = action.parameters.get(key)
        if isinstance(value, str):
            if str(actual or "").casefold().strip() != value.casefold():
                return False
        elif actual != value and not (
            isinstance(actual, (int, float)) and float(actual) == float(value)
        ):
            return False
    return True


async def _run(args) -> list[dict]:
    from jarvis.capabilities.runtime import build_default_capability_runtime
    from jarvis.hands.planner import HandsSemanticPlanner
    from jarvis.hands.provider_adapters import build_structured_output_client
    from jarvis.voice.hands_latency_tool import LatencyOptimizedVoiceHandsOrchestrator

    runtime = build_default_capability_runtime(hands_provider_retries=False)
    runtime.refresh_catalog()
    client = build_structured_output_client(
        provider="gemini", model=args.model, provider_retries=False
    )
    planner = HandsSemanticPlanner(client)
    orchestrator = LatencyOptimizedVoiceHandsOrchestrator(runtime, planner)
    groups = orchestrator._route_groups(orchestrator._available_operations())
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    rows = []
    for level in args.levels.split(","):
        thinking = None if level == "default" else level
        client.route_thinking_level = thinking
        client.plan_thinking_level = thinking
        for mode in args.modes.split(","):
            for case in cases:
                if mode == "hint" and not case.get("hint"):
                    continue
                row = {"level": level, "mode": mode, "id": case["id"]}
                try:
                    started = time.perf_counter()
                    hinted = (
                        orchestrator._hinted_route_group(case["hint"], groups)
                        if mode == "hint"
                        else None
                    )
                    selected = (
                        (hinted,)
                        if hinted
                        else await planner.route(
                            goal=case["utterance"],
                            recent_user_turns=tuple(case.get("recent", ())),
                            route_groups=groups,
                        )
                    )
                    row["route_ms"] = (
                        0.0 if hinted else (time.perf_counter() - started) * 1000
                    )
                    candidates = orchestrator._candidate_operations(selected, groups)
                    expected_op = case["expect"].get("operation")
                    row["route_ok"] = expected_op is None or any(
                        item.operation == expected_op for item in candidates
                    )
                    if not hinted:
                        await asyncio.sleep(args.interval)
                    started = time.perf_counter()
                    decision = await planner.next_action(
                        goal=case["utterance"],
                        recent_user_turns=tuple(case.get("recent", ())),
                        candidate_operations=candidates,
                        observations=(),
                    )
                    row["plan_ms"] = (time.perf_counter() - started) * 1000
                    row["plan_ok"] = _matches(case, decision)
                except Exception as exc:  # noqa: BLE001 - record and continue
                    row["error"] = type(exc).__name__
                rows.append(row)
                print(json.dumps(row))
                await asyncio.sleep(args.interval)
    await client.aclose()
    runtime.close()
    return rows


def _report(rows: list[dict]) -> str:
    lines = [
        "# Hands planner benchmark",
        "",
        (
            "| thinking | routing | n | route ok | plan ok | errors | route p50/p95 ms | "
            "plan p50/p95 ms | first-action p50/p95 ms |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    configs = sorted({(row["level"], row["mode"]) for row in rows})
    for level, mode in configs:
        subset = [row for row in rows if row["level"] == level and row["mode"] == mode]
        ok = [row for row in subset if "error" not in row]
        route = [row["route_ms"] for row in ok]
        plan = [row["plan_ms"] for row in ok]
        total = [row["route_ms"] + row["plan_ms"] for row in ok]
        lines.append(
            f"| {level} | {mode} | {len(subset)} | "
            f"{sum(row.get('route_ok', False) for row in ok)}/{len(subset)} | "
            f"{sum(row.get('plan_ok', False) for row in ok)}/{len(subset)} | "
            f"{len(subset) - len(ok)} | "
            f"{_percentile(route, 0.5):.0f}/{_percentile(route, 0.95):.0f} | "
            f"{_percentile(plan, 0.5):.0f}/{_percentile(plan, 0.95):.0f} | "
            f"{_percentile(total, 0.5):.0f}/{_percentile(total, 0.95):.0f} |"
        )
    lines += [
        "",
        (
            "Thought tokens per call are in the run log (`Hands provider parse ... "
            "thought_tokens=`). Choose a level only if its plan accuracy equals the "
            "default's on this set."
        ),
    ]
    if rows:
        lines.append(
            f"\nmean plan latency overall: {statistics.mean(r.get('plan_ms', 0) for r in rows):.0f} ms"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", default=str(CASES_PATH))
    parser.add_argument("--levels", default="default,minimal,low")
    parser.add_argument("--modes", default="semantic,hint")
    parser.add_argument("--model", default="gemini-3.5-flash")
    parser.add_argument("--interval", type=float, default=6.0)
    args = parser.parse_args()
    if args.interval < 4.0:
        raise SystemExit("--interval below 4 s risks free-tier rate limits")
    rows = asyncio.run(_run(args))
    args.out.write_text(_report(rows), encoding="utf-8")
    args.out.with_suffix(".json").write_text(
        json.dumps(rows, indent=2), encoding="utf-8"
    )
    print(args.out)


if __name__ == "__main__":
    main()
