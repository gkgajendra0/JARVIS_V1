"""Bounded paid Hands planner benchmark (owner-run on Windows; standalone).

Qualifies a paid Gemini model for Hands planning with the REAL route and plan
requests (captured from the production planner against this PC's catalogue),
sent through the PRODUCTION adapter with ONLY the paid credential
``JARVIS_GEMINI_PAID_API_KEY``. The free credential is never read or used.

Cost control
------------
* A fixed request plan (models x supported thinking levels x transports x
  repeats, each repeat = one route call followed by one plan call) is built
  first and its MAXIMUM cost is printed before anything is sent:
  ``input bound (UTF-8 bytes of prompt + payload + schema + 1 KiB, an upper
  bound on tokens) x input price + output cap x output price`` per request.
  Output prices include thinking tokens (Google pricing page).
* Nothing is sent unless ``--max-usd`` is given and is at least that maximum.
  ``--dry-run`` only prints the plan and the maximum.
* While running, the spend is re-checked before every request against
  ``--max-usd`` using actual token usage (or the full bound when usage is
  missing). A billing/authentication error (401/402/403) stops everything; a
  429 skips that model.
* SDK retries are off; every request is sent once.

Never: voice, camera, microphone, Windows Hello, Authority, permits, desktop
execution, production configuration changes or printing the key.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import platform
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import planner_diagnostic as diag

PAID_REF = "JARVIS_GEMINI_PAID_API_KEY"
DEFAULT_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
)
# Thinking levels benchmarked per model: the cheapest/fastest documented levels.
# "minimal is not supported on Gemini 3.8 Flash" (ai.google.dev, Dec 2026).
THINKING = {
    "gemini-3.1-flash-lite": ("minimal", "low"),
    "gemini-3.5-flash-lite": ("minimal", "low"),
    "gemini-3.6-flash": ("low",),
    "gemini-3.8-flash": ("low",),
}
TRANSPORTS = ("generate_content", "interactions")
# USD per 1M tokens, Standard paid tier, text, prompts <= 200k (output includes
# thinking). Sources: ai.google.dev/gemini-api/docs/pricing and the model pages,
# checked 13 Dec 2026. (until_exclusive, input, output)
PRICES = {
    "gemini-3.1-flash-lite": ((None, 0.25, 1.50),),
    "gemini-3.5-flash-lite": ((None, 0.30, 2.50),),
    "gemini-3.6-flash": ((dt.date(2027, 1, 1), 0.75, 3.75), (None, 1.50, 7.50)),
    "gemini-3.8-flash": ((dt.date(2027, 1, 1), 0.75, 3.75), (None, 1.50, 7.50)),
    "gemini-3.5-flash": ((None, 1.50, 9.00),),
}
PRICE_SOURCE = "ai.google.dev/gemini-api/docs/pricing (checked 2026-12-13)"
# Paid answer budget inside the voice deadline: free attempt bound (3 s) for
# route and plan + paid route + paid plan must fit the 11 s first-action budget.
QUALIFY_PAIR_MS = 5000
QUALIFY_CALL_MS = diag.PRODUCTION_CALL_DEADLINE_S * 1000


def price(model: str, today: dt.date) -> tuple[float, float]:
    for until, inp, out in PRICES[model]:
        if until is None or today < until:
            return inp, out
    raise KeyError(model)


def request_bytes(request: dict) -> int:
    schema = request["response_model"].model_json_schema()
    return (
        len(
            (
                request["system_prompt"]
                + json.dumps(
                    request["input_payload"],
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                + json.dumps(schema, ensure_ascii=False)
            ).encode()
        )
        + 1024
    )


@dataclass
class Config:
    model: str
    thinking: str
    transport: str

    @property
    def label(self) -> str:
        return f"{self.model} / {self.thinking} / {self.transport}"


@dataclass
class Pair:
    config: Config
    run: int
    route: dict[str, Any] = field(default_factory=dict)
    plan: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(
            r.get("outcome") == "ok" and r.get("correct") is True
            for r in (self.route, self.plan)
        )

    @property
    def total_ms(self) -> float | None:
        if self.route.get("outcome") != "ok" or self.plan.get("outcome") != "ok":
            return None
        return float(self.route["total_ms"]) + float(self.plan["total_ms"])


def build_plan(models, repeat: int, thinking_override: str | None) -> list[Pair]:
    from jarvis.hands.provider_adapters import thinking_level_supported

    pairs = []
    for run in range(1, repeat + 1):
        for model in models:
            levels = (thinking_override,) if thinking_override else THINKING[model]
            for level in levels:
                if not thinking_level_supported(model, level):
                    continue  # documented HTTP 400; never paid for
                for transport in TRANSPORTS:
                    pairs.append(Pair(Config(model, level, transport), run))
    return pairs


def max_cost_usd(
    pairs: list[Pair], route_bytes: int, plan_bytes: int, cap: int, today
) -> float:
    total = 0.0
    for pair in pairs:
        inp, out = price(pair.config.model, today)
        for size in (route_bytes, plan_bytes):
            total += (size * inp + cap * out) / 1_000_000
    return total


def actual_cost_usd(usage: dict | None, model: str, today, bound: float) -> float:
    """Cost from observed usage; the full bound when usage is incomplete."""

    if not usage or "input_tokens" not in usage or "output_tokens" not in usage:
        return bound
    inp, out = price(model, today)
    incoming = int(usage["input_tokens"])
    generated = int(usage["output_tokens"]) + int(usage.get("reasoning_tokens", 0))
    total = usage.get("total_tokens")
    if isinstance(total, int) and total >= incoming:
        generated = max(generated, total - incoming)
    return (incoming * inp + generated * out) / 1_000_000


def request_cost_usd(record: dict, model: str, today, bound: float) -> float:
    """Conservative per-request cost.

    * usage reported (including answered-but-invalid responses) -> priced usage;
    * HTTP 2xx without usage, or sent without any answer -> the full bound
      (13 Dec: three HTTP 200 PlannerResponseError results had been counted as $0);
    * HTTP error status (4xx/5xx: not billed) or never sent -> $0.
    """

    if record.get("usage"):
        return actual_cost_usd(record["usage"], model, today, bound)
    status = record.get("status")
    if record.get("outcome") == "ok":
        return bound
    if isinstance(status, int):
        return bound if 200 <= status < 300 else 0.0
    return bound if "sent_ms" in record else 0.0


def reaccount(path: Path) -> dict[str, Any]:
    """Re-price an existing benchmark JSON conservatively; sends nothing."""

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    meta = data.get("captured", {})
    sizes = {
        "route": int(meta["route_input_bound_bytes"]),
        "plan": int(meta["plan_input_bound_bytes"]),
    }
    cap = int(
        str(data.get("environment", {}).get("output cap per request", "2048")).split()[
            0
        ]
    )
    stamp = data.get("environment", {}).get("benchmark date")
    today = dt.date.fromisoformat(stamp) if stamp else dt.date(2026, 12, 13)
    before = after = 0.0
    changed = []
    for pair in data.get("pairs", []):
        model = pair["config"].split(" / ")[0]
        inp, out = price(model, today)
        for kind in ("route", "plan"):
            record = pair.get(kind) or {}
            if not record:
                continue
            bound = (sizes[kind] * inp + cap * out) / 1_000_000
            old = float(record.get("cost_usd", 0.0))
            new = request_cost_usd(record, model, today, bound)
            before += old
            after += new
            if abs(new - old) > 1e-12:
                changed.append(
                    {
                        "config": pair["config"],
                        "run": pair.get("run"),
                        "call": kind,
                        "outcome": record.get("outcome"),
                        "status": record.get("status"),
                        "reported_usd": old,
                        "conservative_usd": new,
                    }
                )
    return {"reported_usd": before, "conservative_usd": after, "changed": changed}


def build_paid_adapter(model: str, transport: str, cap: int):
    from jarvis.hands.provider_adapters import build_structured_output_client

    adapter = build_structured_output_client(
        provider="gemini",
        model=model,
        provider_retries=False,
        pooled_connection=True,
        credential_ref=PAID_REF,
        max_output_tokens=cap,
    )
    adapter.transport = transport
    diag.instrument(adapter._http_client)
    return adapter


def summarize(pairs: list[Pair]) -> list[dict[str, Any]]:
    rows = []
    for label in dict.fromkeys(p.config.label for p in pairs):
        group = [p for p in pairs if p.config.label == label]
        done = [p for p in group if p.route or p.plan]
        if not done:
            continue
        totals = [p.total_ms for p in done if p.total_ms is not None]
        routes = [
            float(p.route["total_ms"]) for p in done if p.route.get("outcome") == "ok"
        ]
        plans = [
            float(p.plan["total_ms"]) for p in done if p.plan.get("outcome") == "ok"
        ]
        costs = [p.route.get("cost_usd", 0) + p.plan.get("cost_usd", 0) for p in done]
        qualified = (
            len(done) == len(group)
            and all(p.ok for p in done)
            and all(
                float(p.route["total_ms"]) <= QUALIFY_CALL_MS
                and float(p.plan["total_ms"]) <= QUALIFY_CALL_MS
                and p.total_ms is not None
                and p.total_ms <= QUALIFY_PAIR_MS
                for p in done
            )
        )
        c = group[0].config
        rows.append(
            {
                "config": label,
                "model": c.model,
                "thinking": c.thinking,
                "transport": c.transport,
                "pairs": len(done),
                "correct_pairs": sum(p.ok for p in done),
                "route_ms_median": statistics.median(routes) if routes else None,
                "plan_ms_median": statistics.median(plans) if plans else None,
                "route_to_plan_ms_median": statistics.median(totals)
                if totals
                else None,
                "route_to_plan_ms_max": max(totals) if totals else None,
                "cost_usd_per_pair_mean": sum(costs) / len(costs) if costs else None,
                "errors": sorted(
                    {
                        f"{r.get('outcome')}:{r.get('status', '-')}"
                        for p in done
                        for r in (p.route, p.plan)
                        if r and r.get("outcome") != "ok"
                    }
                ),
                "qualified": qualified,
            }
        )
    return rows


def choose(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    qualified = [r for r in rows if r["qualified"]]
    if not qualified:
        return None
    # Cheapest first, then fastest worst case.
    qualified.sort(
        key=lambda r: (r["cost_usd_per_pair_mean"], r["route_to_plan_ms_max"])
    )
    return qualified[0]


def pricing_candidate(model: str, today: dt.date, inr_per_usd: float) -> dict:
    """Reviewed-pricing CANDIDATE for JARVIS_GEMINI_PAID_PRICING_FILE.

    It expires when the price period ends (fail-closed: paid stops), and the
    FX rate is the owner-supplied value. The owner reviews before use.
    """

    inp, out = price(model, today)
    until = next(u for u, i, o in PRICES[model] if (u is None or today < u))
    start = dt.datetime.combine(today, dt.time(), tzinfo=dt.UTC).timestamp()
    end_date = until or (today + dt.timedelta(days=90))
    end = dt.datetime.combine(end_date, dt.time(), tzinfo=dt.UTC).timestamp()
    fx_end = dt.datetime.combine(
        today + dt.timedelta(days=31), dt.time(), tzinfo=dt.UTC
    ).timestamp()
    return {
        "schema_version": 1,
        "prices": [
            {
                "schema_version": 1,
                "profile": {
                    "profile_id": f"{model}-standard-{today:%Y%m%d}",
                    "version": 1,
                    "effective_from_epoch": start,
                    "effective_to_epoch": end,
                    "input_usd_per_million_tokens": inp,
                    "output_usd_per_million_tokens": out,
                },
                "model_id": model,
                "service_key": "structured",
                "source": PRICE_SOURCE,
                "inr_per_usd": str(inr_per_usd),
                "fx_source": "owner-supplied (--inr-per-usd)",
                "fx_version": f"owner-{today:%Y%m%d}",
                "fx_effective_from_epoch": start,
                "fx_effective_to_epoch": min(end, fx_end),
                "margin_bps": 1000,
            }
        ],
    }


def report(env, meta, pairs, rows, chosen, spent, limit) -> str:
    lines = [
        "# Paid Hands planner benchmark",
        "",
        (
            "Paid credential only; no voice, Hello, Authority or desktop execution; "
            "SDK retries off; one send per request."
        ),
        "",
        "## Environment",
        "",
        *[f"- {k}: {v}" for k, v in env.items()],
        "",
        "## Captured real requests",
        "",
        *[f"- {k}: {v}" for k, v in meta.items()],
        "",
        f"## Spend: ${spent:.4f} of the ${limit:.4f} limit (token-usage based)",
        "",
        "## Per configuration",
        "",
        "| configuration | pairs | correct | route ms (median) | plan ms (median) | route->plan ms (median / max) | $ per pair | errors | qualified |",
        "|---|---|---|---|---|---|---|---|---|",
    ]

    def fmt(value, digits=0):
        return "-" if value is None else f"{value:.{digits}f}"

    for r in rows:
        lines.append(
            f"| {r['config']} | {r['pairs']} | {r['correct_pairs']} | "
            f"{fmt(r['route_ms_median'])} | {fmt(r['plan_ms_median'])} | "
            f"{fmt(r['route_to_plan_ms_median'])} / {fmt(r['route_to_plan_ms_max'])} | "
            f"{fmt(r['cost_usd_per_pair_mean'], 5)} | {', '.join(r['errors']) or '-'} | "
            f"{'YES' if r['qualified'] else 'no'} |"
        )
    lines += [
        "",
        "## Every request",
        "",
        "| run | configuration | call | outcome | status | total ms | sent | headers | tokens in/out/thought | $ | correct |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for p in pairs:
        for kind, r in (("route", p.route), ("plan", p.plan)):
            if not r:
                continue
            u = r.get("usage") or {}
            lines.append(
                f"| {p.run} | {p.config.label} | {kind} | {r.get('outcome')} | "
                f"{r.get('status', '-')} | {r.get('total_ms', '-')} | "
                f"{r.get('sent_ms', '-')} | {r.get('headers_ms', '-')} | "
                f"{u.get('input_tokens', '-')}/{u.get('output_tokens', '-')}/"
                f"{u.get('reasoning_tokens', '-')} | {fmt(r.get('cost_usd'), 5)} | "
                f"{r.get('correct', '-')} |"
            )
    errors = [
        (p, kind, r)
        for p in pairs
        for kind, r in (("route", p.route), ("plan", p.plan))
        if r.get("error")
    ]
    if errors:
        lines += ["", "## Provider errors (redacted)", ""]
        lines += [f"- {p.config.label} {kind}: {r['error']}" for p, kind, r in errors]
    lines += ["", "## Qualification", ""]
    lines.append(
        f"Qualified = every repeat valid and correct, each call <= "
        f"{QUALIFY_CALL_MS / 1000:.0f} s and route->plan <= {QUALIFY_PAIR_MS / 1000:.0f} s "
        "(worst case with the 3 s free-attempt bound on both calls stays inside the "
        "11 s first-action budget)."
    )
    if chosen is None:
        lines.append(
            "\nNo configuration qualified: no recommendation written. Do not enable "
            "paid Hands fallback."
        )
    else:
        lines += ["", "```json", json.dumps(chosen, indent=2), "```"]
        lines.append(
            "Written to paid-planner-recommendation.json (evidence only; production is "
            "not changed)."
        )
    return "\n".join(lines)


async def run(args) -> int:
    import google.genai
    import httpx

    today = dt.datetime.now().astimezone().date()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    unknown = [m for m in models if m not in PRICES or m not in THINKING]
    if unknown:
        print("No reviewed price/thinking plan for:", ", ".join(unknown))
        return 2
    # The paid planner never inherits free-tier thinking settings.
    os.environ.pop("JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL", None)
    key_present = bool(os.environ.get(PAID_REF, "").strip())
    env = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "google-genai": getattr(google.genai, "__version__", "?"),
        "httpx": httpx.__version__,
        f"{PAID_REF} present": "yes" if key_present else "NO",
        "free credential": "not read, not used",
        "price source": PRICE_SOURCE,
        "output cap per request": f"{args.max_output_tokens} tokens",
        "pacing": f"{args.interval:.1f} s between requests",
        "benchmark date": today.isoformat(),
    }
    route_request, plan_request, meta = await diag.capture_real_requests(args.goal)
    route_bytes, plan_bytes = request_bytes(route_request), request_bytes(plan_request)
    meta["route_input_bound_bytes"] = route_bytes
    meta["plan_input_bound_bytes"] = plan_bytes
    pairs = build_plan(models, args.repeat, args.thinking)
    requests = 2 * len(pairs)
    maximum = max_cost_usd(
        pairs, route_bytes, plan_bytes, args.max_output_tokens, today
    )
    print(f"Paid benchmark plan: {len(pairs)} route->plan pairs = {requests} requests")
    for model in models:
        inp, out = price(model, today)
        print(f"  {model}: ${inp}/1M input, ${out}/1M output (incl. thinking)")
    print(
        f"MAXIMUM estimated cost: ${maximum:.4f} USD (upper bound; typical is far lower)"
    )
    if args.dry_run:
        print("Dry run: nothing was sent.")
        return 0
    if not key_present:
        print(f"{PAID_REF} is not set in this session; nothing was sent.")
        return 2
    if args.max_usd is None or args.max_usd < maximum:
        print(
            f"Not sent: pass --max-usd of at least {maximum:.4f} to approve this "
            "maximum (the run also stops early if actual spend would exceed it)."
        )
        return 3
    adapters: dict[tuple[str, str], Any] = {}
    available: set[str] | None = None
    try:
        first = build_paid_adapter(models[0], "interactions", args.max_output_tokens)
        adapters[(models[0], "interactions")] = first
        names: set[str] = set()
        pager = await first._client.aio.models.list(config={"page_size": 200})
        async for item in pager:
            names.add(str(getattr(item, "name", "")).removeprefix("models/"))
        available = names
    except Exception as exc:  # noqa: BLE001 - listing is optional evidence
        print("model listing unavailable:", type(exc).__name__)
    if available is not None:
        missing = [m for m in models if m not in available]
        env["models not offered to this key"] = ", ".join(missing) or "none"
    spent = 0.0
    observed_max: dict[str, float] = {}
    skipped: set[str] = set(env.get("models not offered to this key", "").split(", "))
    stop_reason = None
    from jarvis.hands.provider_limits import reset_planner_cooldowns

    for index, pair in enumerate(pairs, 1):
        c = pair.config
        if c.model in skipped:
            continue
        key = (c.model, c.transport)
        if key not in adapters:
            adapters[key] = build_paid_adapter(
                c.model, c.transport, args.max_output_tokens
            )
        adapter = adapters[key]
        await adapter.warm_connection(min_interval_seconds=0)
        inp, out = price(c.model, today)
        for kind, request, size in (
            ("route", route_request, route_bytes),
            ("plan", plan_request, plan_bytes),
        ):
            bound = (size * inp + args.max_output_tokens * out) / 1_000_000
            # Never assume a request costs less than the most expensive one already
            # observed for this model (e.g. thinking beyond the output cap).
            next_cost = max(bound, observed_max.get(c.model, 0.0))
            if spent + next_cost > args.max_usd:
                stop_reason = (
                    f"spend limit: ${spent:.4f} spent, next request up to "
                    f"${next_cost:.4f}"
                )
                break
            call = (
                diag.route_call(
                    adapter, request, c.thinking, meta["app_lifecycle_group"]
                )
                if kind == "route"
                else diag.plan_call(adapter, request, c.thinking)
            )
            reset_planner_cooldowns()
            probe = diag.Probe(kind, kind, c.model, c.transport, c.thinking, "pooled")
            await diag.run_probe(probe, call, deadline_s=args.observe)
            record = probe.record
            cost = request_cost_usd(record, c.model, today, bound)
            record["cost_usd"] = cost
            observed_max[c.model] = max(observed_max.get(c.model, 0.0), cost)
            spent += record["cost_usd"]
            setattr(pair, kind, record)
            print(
                f"[{index}/{len(pairs)}] {c.label} {kind}: {record.get('outcome')} "
                f"status={record.get('status', '-')} {record.get('total_ms')} ms "
                f"correct={record.get('correct', '-')} ${record['cost_usd']:.5f} "
                f"(total ${spent:.4f})",
                flush=True,
            )
            status = record.get("status")
            if status in (401, 402, 403):
                stop_reason = f"HTTP {status}: paid credential/billing refused"
                break
            if status == 429:
                skipped.add(c.model)
                break
            if record.get("outcome") != "ok":
                break  # a plan without a usable route is not a pair
            await asyncio.sleep(args.interval)
        if stop_reason:
            print("Stopped:", stop_reason)
            break
    for adapter in adapters.values():
        try:
            await adapter.aclose()
        except Exception:  # noqa: BLE001, S110 - best-effort close
            pass
    env["stop reason"] = stop_reason or "completed"
    rows = summarize(pairs)
    chosen = choose(rows)
    recommendation = None
    if chosen is not None:
        recommendation = {
            "paid_hands_model": chosen["model"],
            "paid_thinking_level": chosen["thinking"],
            "transport": chosen["transport"],
            "evidence": chosen,
            "spend_usd": round(spent, 6),
            "benchmark_date": today.isoformat(),
        }
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_md = args.out_dir / f"paid-planner-benchmark-{stamp}.md"
    out_md.write_text(
        report(env, meta, pairs, rows, recommendation, spent, args.max_usd),
        encoding="utf-8",
    )
    out_md.with_suffix(".json").write_text(
        json.dumps(
            {
                "environment": env,
                "captured": meta,
                "pairs": [
                    {
                        "run": p.run,
                        "config": p.config.label,
                        "route": p.route,
                        "plan": p.plan,
                    }
                    for p in pairs
                ],
                "summary": rows,
                "recommendation": recommendation,
                "spend_usd": spent,
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    rec_path = args.out_dir / "paid-planner-recommendation.json"
    price_path = args.out_dir / "paid-planner-pricing-candidate.json"
    if recommendation is not None:
        rec_path.write_text(json.dumps(recommendation, indent=2), encoding="utf-8")
        if args.inr_per_usd:
            price_path.write_text(
                json.dumps(
                    pricing_candidate(chosen["model"], today, args.inr_per_usd),
                    indent=2,
                ),
                encoding="utf-8",
            )
    else:
        for stale in (rec_path, price_path):
            if stale.exists():
                stale.unlink()
    print(out_md)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--reaccount"]:
        if len(argv) != 2:
            raise SystemExit("--reaccount <paid-planner-benchmark-*.json>")
        result = reaccount(Path(argv[1]))
        print(json.dumps(result, indent=2))
        return 0
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--models", default=",".join(DEFAULT_MODELS))
    parser.add_argument("--thinking", default=None)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--max-output-tokens", type=int, default=2048)
    parser.add_argument("--max-usd", type=float, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--interval", type=float, default=1.5)
    parser.add_argument("--observe", type=float, default=20.0)
    parser.add_argument("--goal", default=diag.GOAL)
    parser.add_argument("--inr-per-usd", type=float, default=None)
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= 3:
        raise SystemExit("--repeat 1-3")
    if not 256 <= args.max_output_tokens <= 4096:
        raise SystemExit("--max-output-tokens 256-4096")
    if args.max_usd is not None and not 0 < args.max_usd <= 5:
        raise SystemExit("--max-usd must be in (0, 5]")
    if args.thinking is not None and args.thinking not in diag_levels():
        raise SystemExit("--thinking minimal|low|medium|high")
    if args.interval < 1:
        raise SystemExit("--interval must be >= 1 s")
    if not 10 <= args.observe <= 60:
        raise SystemExit("--observe must be 10-60 s")
    if args.inr_per_usd is not None and not 50 <= args.inr_per_usd <= 200:
        raise SystemExit("--inr-per-usd must be 50-200")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    return asyncio.run(run(args))


def diag_levels() -> frozenset[str]:
    from jarvis.hands.provider_adapters import THINKING_LEVELS

    return THINKING_LEVELS


if __name__ == "__main__":
    raise SystemExit(main())
