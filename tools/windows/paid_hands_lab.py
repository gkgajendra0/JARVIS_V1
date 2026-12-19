"""Isolated, owner-authorized paid Hands qualification for the acceptance lab.

The practical-acceptance lab is Free-only by construction (``voice_lab_config``
forces paid fallback off and the lab refuses a profile that enables it). This
module is the ONLY way to turn paid fallback on there, and only when the owner
passes ``-PaidHandsQualification`` explicitly. It never reads or changes the
production profile: the enabled configuration exists only in this process.

What it enables (and nothing else):
* paid fallback with scope ``hands`` - Gemini Live, memory, learning and Work stay
  on the Free-only path;
* the benchmark-qualified paid planner (default gemini-3.1-flash-lite, thinking
  minimal, Interactions transport);
* a lab-only budget id with a small lifetime ceiling plus daily and monthly caps;
* a reviewed pricing file copied into the lab (validated before use);
* the bounded free attempt (default 3 s) for deadline-aware fallback.

Routing state, the budget ledger and audit live in the lab profile's Work store,
never in the production store.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import replace
from pathlib import Path

PAID_KEY = "JARVIS_GEMINI_PAID_API_KEY"
DEFAULT_MODEL = "gemini-3.1-flash-lite"
DEFAULT_THINKING = "minimal"
DEFAULT_TRANSPORT = "interactions"
REVIEWED_PRICING = (
    Path(__file__).resolve().parents[2]
    / "config"
    / "gemini_paid_pricing"
    / "gemini-3.1-flash-lite.reviewed.json"
)


class PaidLabRefused(SystemExit):
    pass


def _minor(rupees: float, name: str) -> int:
    value = round(float(rupees) * 100)
    if not 100 <= value <= 100_000:  # Rs 1 - Rs 1,000
        raise PaidLabRefused(f"{name} must be between Rs 1 and Rs 1000")
    return value


def isolated_paid_hands_config(
    config,
    *,
    lab_root: Path,
    commit: str,
    pricing: Path | None = None,
    model: str = DEFAULT_MODEL,
    thinking: str = DEFAULT_THINKING,
    daily_cap_inr: float = 50.0,
    monthly_cap_inr: float = 200.0,
    ceiling_inr: float = 200.0,
    free_attempt_timeout_s: float = 3.0,
    environ=os.environ,
    now: float | None = None,
):
    """Return (config, summary) with paid Hands enabled for THIS lab process."""

    from jarvis.hands.provider_adapters import thinking_level_supported
    from jarvis.model_routing.gemini import GeminiFallbackConfig
    from jarvis.model_routing.runtime import _reviewed_prices
    from jarvis.work.store import default_work_store_path

    if config.gemini_fallback.enabled:
        # The lab config is Free-only by construction; anything else means the
        # production safety gate was bypassed somewhere. Refuse.
        raise PaidLabRefused("Lab configuration already enables paid fallback")
    if config.ai_provider != "gemini":
        raise PaidLabRefused("Paid Hands qualification requires the Gemini provider")
    if not str(environ.get(PAID_KEY, "")).strip():
        raise PaidLabRefused(f"{PAID_KEY} is not set in this session; nothing enabled")
    if not thinking_level_supported(model, thinking):
        raise PaidLabRefused(f"thinking {thinking} is not supported on {model}")
    lab = lab_root.resolve()
    work = default_work_store_path().resolve()
    if not work.is_relative_to(lab):
        raise PaidLabRefused("Routing/budget store is not inside the isolated lab")
    daily, monthly, ceiling = (
        _minor(daily_cap_inr, "daily cap"),
        _minor(monthly_cap_inr, "monthly cap"),
        _minor(ceiling_inr, "lab ceiling"),
    )
    if not daily <= monthly:
        raise PaidLabRefused("caps must satisfy daily <= monthly")
    source = (pricing or REVIEWED_PRICING).resolve(strict=True)
    copy = lab / "paid-hands-pricing.json"
    shutil.copyfile(source, copy)
    prices, error = _reviewed_prices(copy, time.time() if now is None else now)
    if error is not None or (model, "structured") not in prices:
        raise PaidLabRefused(
            f"Reviewed pricing for {model} is unavailable or expired ({error})"
        )
    fallback = GeminiFallbackConfig(
        enabled=True,
        budget_enforced=True,
        budget_id=f"lab-paid-hands-{commit[:12]}",
        ceiling_inr_minor=ceiling,
        pricing_path=copy,
        live_policy_mode="strict",
        paid_scope="hands",
        paid_hands_model=model,
        free_attempt_timeout_seconds=free_attempt_timeout_s,
        daily_cap_inr_minor=daily,
        monthly_cap_inr_minor=monthly,
    )
    environ["JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL"] = thinking
    environ.setdefault("JARVIS_HANDS_PLANNER_TRANSPORT", DEFAULT_TRANSPORT)
    price = prices[(model, "structured")]
    summary = {
        "paid_scope": "hands (Gemini Live, memory, learning, Work: free only)",
        "paid_hands_model": model,
        "paid_thinking": thinking,
        "transport": environ["JARVIS_HANDS_PLANNER_TRANSPORT"],
        "free_attempt_timeout_s": free_attempt_timeout_s,
        "budget_id": fallback.budget_id,
        "lifetime_ceiling_inr": ceiling / 100,
        "daily_cap_inr": daily / 100,
        "monthly_cap_inr": monthly / 100,
        "pricing_file": str(copy),
        "price_usd_per_1m": {
            "input": price.profile.input_usd_per_million_tokens,
            "output_incl_thinking": price.profile.output_usd_per_million_tokens,
        },
        "inr_per_usd": str(price.inr_per_usd),
        "margin_bps": price.margin_bps,
        "routing_store": str(work),
    }
    return replace(config, gemini_fallback=fallback), summary


def ledger_summary(config) -> dict:
    """Lab paid ledger and routing evidence (counts and money only, no content)."""

    from collections import Counter

    from jarvis.model_routing.runtime import build_production_routing_runtime
    from jarvis.model_routing.status import gemini_fallback_status

    runtime = build_production_routing_runtime(config)
    if runtime is None:
        return {"enabled": False}
    status = gemini_fallback_status(runtime)
    attempts = Counter()
    failures = Counter()
    latency = {"free": [], "paid": []}
    estimated_usd = 0.0
    with runtime.store.work_store.extension_transaction() as connection:
        decisions = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT decision_id FROM model_scoped_routing_attempts "
                "WHERE scope_kind='hands'"
            ).fetchall()
        ]
        reservations = connection.execute(
            "SELECT state, COUNT(*), COALESCE(SUM(reserved_minor),0), "
            "COALESCE(SUM(accounted_minor),0) FROM paid_fallback_reservations "
            "WHERE budget_id=? GROUP BY state",
            (config.gemini_fallback.budget_id,),
        ).fetchall()
        non_hands = connection.execute(
            "SELECT COUNT(*) FROM paid_fallback_reservations "
            "WHERE budget_id=? AND scope_kind!='hands'",
            (config.gemini_fallback.budget_id,),
        ).fetchone()[0]
    for decision_id in decisions:
        for attempt in runtime.store.list_scoped_attempts(decision_id):
            slot = "paid" if ".gemini.paid." in attempt.target_id else "free"
            attempts[slot] += 1
            if attempt.failure_class:
                failures[f"{slot}:{attempt.failure_class}"] += 1
            elif attempt.latency_ms:
                latency[slot].append(float(attempt.latency_ms))
            if slot == "paid" and attempt.estimated_cost_usd is not None:
                estimated_usd += float(attempt.estimated_cost_usd)
    keep = (
        "paid_scope",
        "paid_hands_model",
        "free_attempt_timeout_seconds",
        "daily_cap_inr_minor",
        "monthly_cap_inr_minor",
        "live_paid_available",
        "live_paid_reason",
        "paid_credential_blocked",
        "valid_price_count",
        "pricing_error",
        "target_health",
    )
    return {
        "enabled": True,
        "status": {k: status.get(k) for k in keep},
        "budget": {
            k: v
            for k, v in status.items()
            if any(word in k for word in ("spent", "reserved", "ceiling", "blocked"))
        },
        "paid_reservations_outside_hands": non_hands,
        "hands_attempts": dict(attempts),
        "paid_estimated_usd_from_usage": round(estimated_usd, 6),
        "hands_failures": dict(failures),
        "hands_success_latency_ms": {
            slot: {
                "n": len(values),
                "median": sorted(values)[len(values) // 2] if values else None,
                "max": max(values) if values else None,
            }
            for slot, values in latency.items()
        },
        "reservations_by_state": [
            {
                "state": state,
                "count": count,
                "reserved_inr": reserved / 100,
                "accounted_inr": accounted / 100,
            }
            for state, count, reserved, accounted in reservations
        ],
    }


def write_ledger(config, path: Path) -> dict:
    summary = ledger_summary(config)
    path.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    return summary


def write_consolidated_report(
    *, lab_root: Path, log_path: Path, ledger: dict, out: Path
) -> Path:
    """Voice run + latest scripted qualification + paid ledger in one report.

    Called from the lab's own ``finally`` so a normal Ctrl+C still produces it.
    """

    import practical_acceptance_report as report

    parts = ["# Paid Hands acceptance - consolidated report", ""]
    if log_path.exists():
        parts.append(report.render(log_path.name, report.summarise(log_path)))
        parts.append(report.render_perf(log_path))
    else:
        parts.append("(no voice log was written)")
    scripted = sorted(
        lab_root.parent.glob("paid-hands-qualification-*.md"),
        key=lambda item: item.stat().st_mtime,
    )
    parts += ["", "## Scripted production-routing qualification", ""]
    parts.append(
        scripted[-1].read_text(encoding="utf-8")
        if scripted
        else "(no scripted qualification report found)"
    )
    parts += [
        "",
        "## Paid Hands ledger after the voice run",
        "",
        "```json",
        json.dumps(ledger, indent=2, default=str),
        "```",
    ]
    out.write_text("\n".join(parts), encoding="utf-8")
    return out
