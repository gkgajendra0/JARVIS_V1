# Paid Hands planner qualification (13 Dec 2026)

Base `9703be85`. Branch `claude/paid-planner-20261213`. Not merged, deployed,
installed or enabled. Local LLMs, context expansion, Windows Hello redesign and
unrelated work stay deferred.

## Evidence that started this

The owner's free-tier standalone diagnostic: 14 requests, zero successful
responses. 4 × HTTP 503, 3 × HTTP 429, 5 timeouts and 2 × HTTP 400 (`minimal`
thinking is unsupported on Gemini 3.8 Flash). The affected free models allow
20 requests per day. The free tier cannot carry Hands planning today; a paid
account with balance exists.

## Research (official sources unless noted)

| Model | Paid input / output per 1M tokens (output includes thinking) | Thinking levels | Structured output |
|---|---|---|---|
| gemini-3.1-flash-lite | $0.25 / $1.50 | minimal (default), low, medium, high | yes |
| gemini-3.5-flash-lite | $0.30 / $2.50 | minimal (default), low, ... | yes |
| gemini-3.6-flash | $0.75 / $3.75 until 31 Dec 2026, then $1.50 / $7.50 | low, medium, high | yes |
| gemini-3.8-flash | $0.75 / $3.75 until 31 Dec 2026, then $1.50 / $7.50 | low, medium (default), high; **minimal returns HTTP 400** | yes; no Live API |
| gemini-3.5-flash (current planner) | $1.50 / $9.00 | medium default | yes; deprecated, routed to 3.6 Flash |

* Sources: ai.google.dev pricing page, the Gemini 3.8 model page and changelog,
  and the Gemini 3 developer guide. The 3.5 Flash-Lite price was also
  cross-checked against third-party price catalogues.
* Rate limits apply per project, not per API key.
* Requests-per-day quotas reset at midnight Pacific time.
* Tier 1 has a spend limit of $10 per rolling 10 minutes.

## Reusable infrastructure (kept, not rebuilt)

* The routing runtime and ModelRouter keep per-target health and cooldown. The
  target id carries credential slot and model.
* Free-first then paid ordering, with a once-only invocation claim and attempt
  accounting.
* Reviewed pricing (`PricingSnapshot`: price and FX with effective intervals,
  plus margin).
* `PaidBudgetGovernor`: atomic SQLite reservation before sending, then dispatch,
  settlement from observed usage including thinking tokens, and cancellation.
* The paid credential is disabled on a balance or authentication failure.
* Credential isolation: only allowlisted references
  (`GOOGLE_API_KEY`, `JARVIS_GEMINI_PAID_API_KEY`) are accepted.
* Explicit owner switches: `JARVIS_GEMINI_PAID_FALLBACK_ENABLED` and a reviewed
  pricing file. Without valid pricing, the paid lane refuses.

## Confirmed defects (fixed)

| # | Defect | Evidence | Fix |
|---|---|---|---|
| D3 | The planner's process-wide rate-limit gate was shared by the free and paid clients. A free 429 closed it, so the paid request was withheld locally. The routed classifier then saw an untyped error ("unknown") and the Hands request failed, paid unused. | Reproduced on `9703be85`: free Interactions 429 → `RoutedInferenceFailure: unknown`, calls = `[free]` | Gates are keyed by credential and model. `ProviderRateLimited` is typed (429, `quota_scope`, `retry_after_s`), so even a local withhold stays paid-eligible. |
| D2 | Daily-quota detection read only the GenerateContent `details`. Interactions (the default transport) carries the same `google.rpc` JSON in `body`, so a per-day 429 got a 60 s–15 min cooldown and the exhausted free key was re-probed all day. | Reproduced on `9703be85`: `quota_period=None` for an Interactions per-day 429 | `body` is read too, plus the typed planner scope. The free target is held until Pacific midnight; later requests go straight to paid. |
| D1 | A stalled free call consumed the whole 8 s planner deadline. Timeouts were never paid-eligible, so paid never ran. | Code path: the lease deadline cancels the invocation, and `TIMEOUT` is not admitted | When a paid target is pending, the Hands free attempt is bounded (`JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS`, default 3). The timeout is recorded as `hands_free_attempt_timeout` and admits one paid attempt (like a 503), with no persistent cooldown. |
| D4 | Paid used the same model as free (deprecated 3.5 Flash at $1.50/$9.00). The paid client also inherited the free thinking level, so `minimal` would be an HTTP 400 on 3.8 Flash. | Config and code | `JARVIS_GEMINI_PAID_HANDS_MODEL` (pairing kept by target id; requires a reviewed price for that model). Paid thinking comes only from `JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL`, and unsupported levels are refused locally. |
| D5 | Enabling paid fallback also enabled paid Gemini Live, memory, learning and Work. | Production wiring | `JARVIS_GEMINI_PAID_FALLBACK_SCOPE` = `hands` (owner default) \| `all`. With `hands`, only the Hands role gets a paid target; Live, memory, learning and Work keep the fallback-disabled path. Status reports `live_paid_reason=paid_scope_hands_only`. |
| D6 | The only spend limit was a lifetime ceiling per budget id. | `budget.py` | Optional `JARVIS_GEMINI_PAID_DAILY_CAP_INR_MINOR` and `..._MONTHLY_CAP_INR_MINOR` (local calendar), enforced atomically in `reserve()`. Outstanding reservations count in full. |

## Fallback chain after the fixes

1. **Local fast path and verified Gemini Live proposals.** Unchanged, with no
   provider call.
2. **Free Gemini planner.** Skipped without a call while its target is cooling
   down (until Pacific midnight for a daily quota). Bounded to 3 s when paid is
   pending.
3. **Paid Gemini planner.** At most one attempt per planner call, and only
   after:
   * typed free quota or rate pressure, a Hands 503, or a bounded free timeout;
   * an atomic budget reservation against the lifetime, daily and monthly caps,
     using reviewed pricing.

   A paid failure stops the invocation. The voice lease re-issues at most once,
   only after a transient "unavailable".

Worst case per first action: free route (3 s) + paid route + free plan (3 s) +
paid plan, all within the 11 s first-action budget when paid route + plan ≤ 5 s.
This is the benchmark's qualification bar.

## Paid benchmark procedure

Run `tools/windows/paid_planner_benchmark.py`, also reachable as
`planner_diagnostic.py --paid` and through the launcher's
`-PaidPlannerBenchmark`.

* **Credential.** Only `JARVIS_GEMINI_PAID_API_KEY`. The free key is not read.
  No voice, camera, Windows Hello, Authority or desktop execution.
* **Requests.** The real route and plan requests, captured by running the
  production planner against this PC's catalogue, are sent through the
  production adapter.
* **Plan.** Models (3.1 Flash-Lite, 3.5 Flash-Lite, 3.6 Flash, 3.8 Flash) ×
  supported low-latency thinking (lites: minimal and low; Flash: low) × both
  transports (GenerateContent, Interactions) × repeats (default 2). Each repeat
  is a route then a plan. The default is 24 pairs = 48 requests.
* **Records.** Outcome, HTTP status, phases (TCP, TLS, sent, headers), latency,
  input/output/thinking tokens, cost per request, correctness (route group and
  first action) and route→plan latency.
* **Qualification.** Every repeat valid and correct, each call ≤ 8 s, and
  route→plan ≤ 5 s. The cheapest qualified configuration is chosen, then the
  fastest worst case.
* **Outputs.**
  * `paid-planner-benchmark-*.md` and `.json`;
  * `paid-planner-recommendation.json`, only when a configuration qualifies;
  * with `-InrPerUsd`, `paid-planner-pricing-candidate.json`. This is in the
    reviewed-pricing format, expires when the introductory price ends
    (fail-closed), and includes a 10% margin. The owner reviews it before use.

## Cost methodology

* **Maximum, shown before sending.** For each request: (UTF-8 bytes of prompt +
  payload + schema + 1 KiB, an upper bound on tokens) × input price + output cap
  (default 2,048 tokens) × output price. The maximums are summed over the plan.
  **Nothing is sent unless `--max-usd` (or `-PaidMaxUsd`) is at least that
  maximum.** The hard cap is $5.
* **While running.** Each request is admitted only if spent + max(its bound, the
  largest cost seen so far for that model) ≤ the limit.
  * Actual cost comes from usage, output plus thinking.
  * An HTTP error status counts $0.
  * A request that was sent but got no answer counts its full bound.
  * 401, 402 or 403 stops the run; a 429 skips that model.
* **Expected size.** The real route request is about 2.7k input tokens, the
  plan a few thousand. With the default plan the maximum is about $0.5–0.6, and
  actual spend is expected well under $0.10.
* **Production.** INR reservations of input bound + 4,096 output tokens per call
  are settled from observed usage including thinking. Lifetime, daily and
  monthly caps cut off automatically.

## Regression results

* Full suite with real OPA: **5,276 passed, 16 skipped**. The skips are
  Windows-only, Chromium and sqlcipher tests.
* `ruff check` and `ruff format --check`: clean.
* New tests:
  * `tests/test_paid_planner.py` (18): D1–D6;
  * `tests/test_paid_planner_benchmark.py` (10): approval gate, dry run, missing
    key, cost math, thinking support, spend stop, recommendation, and
    pricing-candidate compatibility with the production loader.

## Not changed / known limits

* `JARVIS_HANDS_PLANNER_TRANSPORT` is process-wide, so free and paid use the
  same transport.
* The routed path builds SDK-managed (non-pooled) clients, so an idle
  connection may need a new TLS handshake. This is unchanged and measured by
  the benchmark.
* Paid Live admission (`operational_v1`) does not use the new daily and monthly
  caps. Under the `hands` scope it is not reachable.

## Go / No-Go

* **Go:** run the bounded paid benchmark on Windows.
* **No-Go:** enabling production paid Hands fallback now. It needs:
  1. a qualified configuration from the owner's paid benchmark;
  2. an owner-reviewed pricing file for that model;
  3. a lab acceptance run with `JARVIS_GEMINI_PAID_FALLBACK_ENABLED=true`,
     `JARVIS_GEMINI_PAID_FALLBACK_SCOPE=hands`, `JARVIS_GEMINI_PAID_HANDS_MODEL`,
     `JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL` and daily and monthly caps.
