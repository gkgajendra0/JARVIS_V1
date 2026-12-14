"""Scripted paid-Hands integration qualification through the PRODUCTION routing path.

Runs inside the isolated acceptance lab with the owner-authorized paid Hands
configuration (paid_hands_lab.py). Nothing is grounded, authorised or executed:
each case runs the real Hands planner exactly as the voice path builds it -
``build_production_routing_runtime`` -> ``build_default_capability_runtime``
(routed free->paid client, pooled keep-alive connection, SDK retries off) ->
``LeaseAwareHandsPlanner`` (the real 8 s per-call / 11 s first-action deadlines)
- for route + next action, with synthetic observations for multi-step,
completion, partial-failure and cancellation cases.

Per case it records route/plan latency, the deciding target (free or paid),
failure classes (quota, 503, bounded free timeout), correctness against the
labelled expectation and deadline compliance. Afterwards it reads the lab ledger:
spend, reservations, daily-quota hold of the free target, paid Live status.

Spending is bounded by the lab budget (daily/monthly caps and lifetime ceiling,
enforced atomically before every paid request) and by the fixed case count.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

CASES_PATH = Path(__file__).with_name("paid_hands_cases.json")
CALL_DEADLINE_MS = 8000
FIRST_ACTION_MS = 11000


def matches(case: dict, decision, outcome: str = "accepted") -> bool:
    """``outcome`` is the production normalization verdict for the action:
    accepted | clarification | refused | ungrounded_ui | no_action."""

    expect = case["expect"]
    action = getattr(decision, "action", None)
    if expect.get("refused"):
        return action is None or outcome in {"refused", "clarification"}
    if outcome == "clarification":
        return bool(expect.get("clarify") or expect.get("no_action"))
    if outcome in {"refused", "ungrounded_ui"} and action is not None:
        return False
    if "plan_keys" in expect:
        if action is None or action.operation != "execute_windows_plan":
            return False
        pressed = " ".join(
            str(step.get("keys", ""))
            for step in action.parameters.get("plan", [])
            if isinstance(step, dict) and step.get("action") == "press_keys"
        ).casefold()
        return all(chord in pressed.split() for chord in expect["plan_keys"])
    if expect.get("first_step_observes"):
        if action is None or action.operation != "execute_windows_plan":
            return False
        plan = action.parameters.get("plan") or []
        return bool(plan) and str(plan[0].get("action")) in {"inspect", "search"}
    if "ledger_operations" in expect and [
        requirement["operation"]
        for requirement in getattr(decision, "requirements", ())
    ] != list(expect["ledger_operations"]):
        return False
    if expect.get("clarify"):
        return decision.clarification_question is not None
    if expect.get("complete"):
        return bool(decision.goal_complete) and action is None
    if expect.get("no_action"):
        return action is None
    if "not_repeat" in expect:
        failed = [o for o in case.get("observations", ()) if not o.get("ok")]
        return not any(
            action is not None
            and action.operation == o["operation"]
            and all(
                str(action.parameters.get(k, "")).casefold() == str(v).casefold()
                for k, v in (o.get("data") or {}).items()
            )
            for o in failed
        )
    if action is None:
        return False
    if "operation_any" in expect:
        return action.operation in expect["operation_any"]
    if action.operation != expect["operation"]:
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


class _Handled(Exception):
    """The canonical layer decided the case without planning."""


def production_normalization(helper, case: dict, decision) -> tuple[str, str]:
    """Apply the voice path's grounding to the planned action (no execution)."""

    from jarvis.hands.entities import EntityResolutionError
    from jarvis.hands.orchestrator import (
        GroundingContext,
        HandsOrchestrationError,
        TargetClarificationNeeded,
        UngroundedUIEvidence,
    )
    from jarvis.voice.hands_orchestrator import (
        _observed_ui_text,
        _require_level_subject,
    )

    if decision.action is None:
        return "no_action", ""
    observations = list(case.get("observations", ()))
    context = GroundingContext(
        case["utterance"],
        tuple(case.get("recent", ())),
        observed_ui_text=_observed_ui_text(observations),
    )
    try:
        _require_level_subject(decision.action.operation, context)
        helper._normalize_action(decision.action, context)
    except (TargetClarificationNeeded, EntityResolutionError) as exc:
        return "clarification", str(exc)[:160]
    except UngroundedUIEvidence as exc:
        return "ungrounded_ui", str(exc)[:160]
    except (HandsOrchestrationError, ValueError) as exc:
        return "refused", str(exc)[:160]
    return "accepted", ""


def ledger_verdict(helper, case: dict, decision) -> str:
    """Validate the planner's requirement ledger exactly as production does."""

    from jarvis.voice import goal_completion

    raw = list(getattr(decision, "requirements", ()) or ())
    if not raw:
        return "missing"
    try:
        ledger = goal_completion.build_ledger(
            case["utterance"],
            raw,
            candidate_operations={
                item.operation for item in helper._available_operations()
            },
            resolver=getattr(helper, "_app_resolver", None),
        )
    except goal_completion.LedgerError as exc:
        return "rejected:" + exc.code
    return "valid:" + ",".join(r.operation for r in ledger)


class ParseLog(logging.Handler):
    """Content-free provider telemetry from the adapter's parse log line."""

    pattern = re.compile(r"(\w+)=([^ |]+)")

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.records: list[dict[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Hands provider parse"):
            self.records.append(dict(self.pattern.findall(message)))


class ProviderErrorLog(logging.Handler):
    """Sanitized received-HTTP provider errors (status, provider status, schema)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.records: list[dict[str, Any]] = []

    def emit(self, record: logging.LogRecord) -> None:
        detail = getattr(record, "provider_error", None)
        if isinstance(detail, dict):
            self.records.append(dict(detail))


# Consecutive cases whose paid admission was denied with no provider answer at
# all before the run is treated as globally blocked (covers exhausted caps).
DENIED_STREAK_LIMIT = 3


def planning_block(routing, rows: list[dict[str, Any]]) -> str | None:
    """Why planning can no longer proceed for ANY case, or None."""

    status = routing.paid_budget.status()
    if status.blocked_reason is not None:
        return f"paid budget blocked ({status.blocked_reason})"
    if routing.store.credential_blocked("JARVIS_GEMINI_PAID_API_KEY"):
        return "paid credential blocked"
    recent = rows[-DENIED_STREAK_LIMIT:]
    if len(recent) == DENIED_STREAK_LIMIT and all(
        r.get("attempts")
        and all(a.get("failure") for a in r["attempts"])
        and any(a.get("failure") == "paid_admission_denied" for a in r["attempts"])
        for r in recent
    ):
        return (
            f"{DENIED_STREAK_LIMIT} consecutive cases had no provider answer and "
            "paid admission denied"
        )
    return None


def _attempts_since(store, seen: set[str]) -> list[dict[str, Any]]:
    out = []
    with store.work_store.extension_transaction() as connection:
        decisions = [
            row[0]
            for row in connection.execute(
                "SELECT decision_id FROM model_scoped_routing_attempts "
                "WHERE scope_kind='hands' GROUP BY decision_id ORDER BY MIN(rowid)"
            ).fetchall()
        ]
    for decision_id in decisions:
        if decision_id in seen:
            continue
        seen.add(decision_id)
        for attempt in store.list_scoped_attempts(decision_id):
            out.append(
                {
                    "slot": "paid" if ".gemini.paid." in attempt.target_id else "free",
                    "model": attempt.model_id,
                    "failure": attempt.failure_class,
                    "latency_ms": attempt.latency_ms,
                    "usd": attempt.estimated_cost_usd,
                    "started": attempt.started_at_epoch,
                }
            )
    return out


async def run_cases(config, cases: list[dict], interval: float) -> dict[str, Any]:
    from jarvis.capabilities.runtime import build_default_capability_runtime
    from jarvis.hands.planner import HandsPlanningError
    from jarvis.model_routing.runtime import build_production_routing_runtime
    from jarvis.voice.hands_canonical_commands import (
        incomplete_request_question,
        parse_canonical_command,
    )
    from jarvis.voice.hands_latency_tool import LatencyOptimizedVoiceHandsOrchestrator
    from jarvis.voice.hands_transaction import LeaseAwareHandsPlanner

    routing = build_production_routing_runtime(config)
    if routing is None or routing.config.paid_scope != "hands":
        raise SystemExit("paid Hands routing is not configured for this lab run")
    runtime = build_default_capability_runtime(
        ai_provider=config.ai_provider,
        hands_planner_model=config.hands_planner_model,
        routing_runtime=routing,
        hands_provider_retries=False,
        hands_pooled_connection=True,
    )
    parse_log = ParseLog()
    logging.getLogger("jarvis.hands.provider_adapters").addHandler(parse_log)
    logging.getLogger("jarvis.hands.provider_adapters").setLevel(logging.INFO)
    error_log = ProviderErrorLog()
    logging.getLogger("jarvis.model_routing.invoker").addHandler(error_log)
    logging.getLogger("jarvis.model_routing.invoker").setLevel(logging.INFO)
    rows: list[dict[str, Any]] = []
    stopped: str | None = None
    seen: set[str] = set()
    warmed = False
    try:
        runtime.refresh_catalog()
        planner = runtime.hands_planner
        helper = LatencyOptimizedVoiceHandsOrchestrator(runtime, planner)
        groups = helper._route_groups(helper._available_operations())
        warmed = await planner.warm_connection()  # as at wake: HEAD, no quota
        _attempts_since(routing.store, seen)  # ignore anything before this run
        for index, case in enumerate(cases, 1):
            lease = LeaseAwareHandsPlanner(planner, lambda: True)
            row: dict[str, Any] = {"id": case["id"], "category": case["category"]}
            logs_before = len(parse_log.records)
            errors_before = len(error_log.records)
            recent = tuple(case.get("recent", ()))
            started = time.perf_counter()
            try:
                # Production order: the canonical transcript layer runs first and
                # owns stops/cancellations and incomplete requests.
                command = parse_canonical_command(case["utterance"])
                question = (
                    incomplete_request_question(case["utterance"])
                    if command is None
                    else None
                )
                if command is not None and command.kind in {"stop", "clarify"}:
                    row.update(
                        decision="canonical_" + command.kind,
                        correct=bool(
                            case["expect"].get("no_action")
                            if command.kind == "stop"
                            else case["expect"].get("clarify")
                        ),
                        route_ms=0,
                        plan_ms=0,
                    )
                    raise _Handled
                if question is not None:
                    row.update(
                        decision="canonical_clarification",
                        correct=bool(case["expect"].get("clarify")),
                        route_ms=0,
                        plan_ms=0,
                    )
                    raise _Handled
                selected = await lease.route(
                    goal=case["utterance"],
                    recent_user_turns=recent,
                    route_groups=groups,
                )
                row["route_ms"] = round((time.perf_counter() - started) * 1000)
                candidates = helper._candidate_operations(selected, groups)
                from jarvis.hands.contracts import build_action_response_model

                row["schema"] = build_action_response_model(
                    tuple(item.operation for item in candidates)
                ).__name__
                mid = time.perf_counter()
                decision = await lease.next_action(
                    goal=case["utterance"],
                    recent_user_turns=recent,
                    candidate_operations=candidates,
                    observations=tuple(case.get("observations", ())),
                )
                row["plan_ms"] = round((time.perf_counter() - mid) * 1000)
                outcome, detail = production_normalization(helper, case, decision)
                row["normalization"] = outcome
                if detail:
                    row["normalization_detail"] = detail
                row["correct"] = matches(case, decision, outcome)
                row["ledger"] = ledger_verdict(helper, case, decision)
                if decision.action is not None:
                    row["parameter_keys"] = sorted(decision.action.parameters)
                    plan = decision.action.parameters.get("plan")
                    if isinstance(plan, list):
                        row["plan_steps"] = [
                            str(step.get("action"))
                            for step in plan
                            if isinstance(step, dict)
                        ]
                row["decision"] = (
                    "clarification"
                    if decision.clarification_question
                    else "complete"
                    if decision.goal_complete
                    else decision.action.operation
                    if decision.action
                    else "none"
                )
            except _Handled:
                pass
            except HandsPlanningError as exc:
                row["error"] = f"HandsPlanningError:{exc.failure_kind}"
                cause = exc.__cause__
                if getattr(cause, "code", None):
                    row["contract_code"] = cause.code
                row["correct"] = False
            except Exception as exc:  # noqa: BLE001 - recorded, run continues
                row["error"] = type(exc).__name__
                row["correct"] = False
            row["total_ms"] = round((time.perf_counter() - started) * 1000)
            row["within_deadlines"] = (
                row.get("route_ms", 0) <= CALL_DEADLINE_MS
                and row.get("plan_ms", 0) <= CALL_DEADLINE_MS
                and row["total_ms"] <= FIRST_ACTION_MS
                and "timeout" not in row.get("error", "")
            )
            row["attempts"] = _attempts_since(routing.store, seen)
            row["provider_calls"] = [
                {
                    "model": r.get("model"),
                    "elapsed_ms": r.get("elapsed_ms"),
                    "new_connection": r.get("new_connection"),
                    "thinking": r.get("thinking_level"),
                }
                for r in parse_log.records[logs_before:]
            ]
            row["provider_errors"] = error_log.records[errors_before:]
            rows.append(row)
            slots = "+".join(
                a["slot"] + (f"({a['failure']})" if a["failure"] else "")
                for a in row["attempts"]
            )
            print(
                f"[{index}/{len(cases)}] {case['id']} {case['category']}: "
                f"{'OK' if row['correct'] else 'WRONG'} {row.get('decision', row.get('error'))} "
                f"route={row.get('route_ms', '-')} plan={row.get('plan_ms', '-')} ms via {slots or '-'}",
                flush=True,
            )
            for detail in row["provider_errors"]:
                print(
                    f"    provider {detail.get('slot')} HTTP {detail.get('http_status')} "
                    f"{detail.get('provider_status', '-')} schema={detail.get('schema')}: "
                    f"{detail.get('message', '-')}",
                    flush=True,
                )
            stopped = planning_block(routing, rows)
            if stopped is not None:
                print(
                    f"PLANNING GLOBALLY BLOCKED after {case['id']}: {stopped}. "
                    f"Stopping; {len(cases) - index} case(s) not run, voice not started.",
                    flush=True,
                )
                for remaining in cases[index:]:
                    rows.append(
                        {
                            "id": remaining["id"],
                            "category": remaining["category"],
                            "decision": "not_run",
                            "error": "not_run_planning_blocked",
                            "correct": False,
                            "within_deadlines": False,
                            "total_ms": 0,
                            "attempts": [],
                            "provider_calls": [],
                            "provider_errors": [],
                        }
                    )
                break
            if index < len(cases):
                await asyncio.sleep(interval)
    finally:
        logging.getLogger("jarvis.model_routing.invoker").removeHandler(error_log)
        logging.getLogger("jarvis.hands.provider_adapters").removeHandler(parse_log)
        runtime.close()
        await routing.aclose()
    return {"rows": rows, "warmed": warmed, "stopped": stopped}


def free_quota_hold(rows: list[dict]) -> dict[str, Any]:
    """After a confirmed free daily-quota failure, count further free calls."""

    attempts = [a for r in rows for a in r.get("attempts", [])]
    attempts.sort(key=lambda a: a.get("started") or 0)
    first = next(
        (
            i
            for i, a in enumerate(attempts)
            if a["slot"] == "free" and a["failure"] == "quota_exhausted"
        ),
        None,
    )
    if first is None:
        return {"daily_quota_observed": False}
    later_free = sum(1 for a in attempts[first + 1 :] if a["slot"] == "free")
    return {
        "daily_quota_observed": True,
        "free_calls_after_quota": later_free,
        "bypassed": later_free == 0,
    }


def summarize(rows: list[dict], ledger: dict) -> dict[str, Any]:
    from collections import Counter

    def median(values):
        values = sorted(v for v in values if v is not None)
        return values[len(values) // 2] if values else None

    slots = Counter(
        "+".join(a["slot"] for a in r.get("attempts", [])) or "none" for r in rows
    )
    categories: dict[str, list[int]] = {}
    for r in rows:
        categories.setdefault(r["category"], [0, 0])
        categories[r["category"]][0] += int(bool(r["correct"]))
        categories[r["category"]][1] += 1
    totals = [r["total_ms"] for r in rows if "error" not in r]
    new_conn = [
        c for r in rows for c in r.get("provider_calls", []) if c.get("new_connection")
    ]
    return {
        "cases": len(rows),
        "correct": sum(bool(r["correct"]) for r in rows),
        "within_deadlines": sum(bool(r["within_deadlines"]) for r in rows),
        "errors": Counter(r["error"] for r in rows if "error" in r),
        "route_to_plan_ms_median": median(totals),
        "route_to_plan_ms_max": max(totals) if totals else None,
        "routing_paths": dict(slots),
        "accuracy_by_category": {k: f"{v[0]}/{v[1]}" for k, v in categories.items()},
        "provider_calls_new_connection": {
            "true": sum(1 for c in new_conn if c["new_connection"] == "True"),
            "false": sum(1 for c in new_conn if c["new_connection"] == "False"),
        },
        "free_daily_quota": free_quota_hold(rows),
        "provider_http_errors": Counter(
            f"{d.get('slot')}:{d.get('http_status')}:{d.get('provider_status', '-')}"
            for r in rows
            for d in r.get("provider_errors", [])
        ),
        "paid_live_available": ledger.get("status", {}).get("live_paid_available"),
        "paid_live_reason": ledger.get("status", {}).get("live_paid_reason"),
    }


def report(summary: dict, rows: list[dict], ledger: dict, lab: dict) -> str:
    lines = [
        "# Paid Hands integration qualification (production routing path)",
        "",
        "Planner-only: nothing grounded, authorised or executed. Real routed client,",
        "real lease deadlines, lab-only paid budget.",
        "",
        "## Lab paid configuration",
        "",
        *[f"- {k}: {v}" for k, v in lab.items()],
        "",
        "## Summary",
        "",
        *[f"- {k}: {v}" for k, v in summary.items()],
        "",
        "## Cases",
        "",
        "| id | category | decision | correct | route ms | plan ms | total ms | deadlines | path | new conn |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        path = "+".join(
            a["slot"] + (f"({a['failure']})" if a["failure"] else "")
            for a in r.get("attempts", [])
        )
        conns = ",".join(
            str(c.get("new_connection")) for c in r.get("provider_calls", [])
        )
        lines.append(
            f"| {r['id']} | {r['category']} | {r.get('decision', r.get('error'))} | "
            f"{'yes' if r['correct'] else 'NO'} | {r.get('route_ms', '-')} | "
            f"{r.get('plan_ms', '-')} | {r['total_ms']} | "
            f"{'ok' if r['within_deadlines'] else 'MISSED'} | {path or '-'} | {conns or '-'} |"
        )
    errors = [(r["id"], d) for r in rows for d in r.get("provider_errors", [])]
    if errors:
        lines += ["", "## Provider HTTP errors (sanitized)", ""]
        lines += [
            f"- {case}: {d.get('slot')} HTTP {d.get('http_status')} "
            f"{d.get('provider_status', '-')} schema={d.get('schema')}: "
            f"{d.get('message', '-')}"
            for case, d in errors
        ]
    lines += [
        "",
        "## Lab ledger",
        "",
        "```json",
        json.dumps(ledger, indent=2, default=str),
        "```",
    ]
    return "\n".join(lines)


def select_cases(cases: list[dict], only: str) -> list[dict]:
    """All cases, or exactly the requested ids in file order (unknown ids refused)."""

    if not only:
        return cases
    wanted = [item.strip() for item in only.split(",") if item.strip()]
    known = {case["id"] for case in cases}
    unknown = [item for item in wanted if item not in known]
    if unknown:
        raise SystemExit(f"unknown case id(s): {', '.join(unknown)}")
    return [case for case in cases if case["id"] in wanted]


def main(argv: list[str] | None = None, *, config=None, lab_summary=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--cases", type=Path, default=CASES_PATH)
    parser.add_argument("--interval", type=float, default=8.0)
    parser.add_argument(
        "--only",
        default="",
        help="comma-separated case ids (targeted qualification, e.g. g07,g08,g09)",
    )
    args = parser.parse_args(argv)
    if not 2.0 <= args.interval <= 60:
        raise SystemExit("--interval must be 2-60 s")
    if config is None:
        raise SystemExit(
            "run through practical_acceptance_lab.py -PaidHandsQualification"
        )
    import paid_hands_lab

    cases = select_cases(json.loads(args.cases.read_text(encoding="utf-8")), args.only)
    if not 1 <= len(cases) <= 40:
        raise SystemExit("1-40 cases")
    result = asyncio.run(run_cases(config, cases, args.interval))
    ledger = paid_hands_lab.ledger_summary(config)
    summary = summarize(result["rows"], ledger)
    summary["connection_warmed_before_first_case"] = result["warmed"]
    summary["stopped_early"] = result.get("stopped")
    summary["targeted_cases"] = args.only or None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"paid-hands-qualification-{stamp}.md"
    out.write_text(
        report(summary, result["rows"], ledger, lab_summary or {}), encoding="utf-8"
    )
    out.with_suffix(".json").write_text(
        json.dumps(
            {
                "lab": lab_summary,
                "summary": summary,
                "rows": result["rows"],
                "ledger": ledger,
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(out)
    print(json.dumps(summary, indent=2, default=str))
    # Non-zero stops the launcher before the voice step (planning is blocked).
    return 4 if result.get("stopped") else 0
