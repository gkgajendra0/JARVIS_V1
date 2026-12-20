# Hands Planner Reliability: Research, Diagnostic and Evidence-Gated Fix (13 Dec 2026)

* **Branch:** `claude/planner-reliability-20261213`, based on exactly `dbe7a098cb808d6d75eb0324d6bae1b8fdb5e31f`.
* **Release state:** nothing merged, installed or deployed.
* **Production behaviour:** unchanged by default. Interactions API, model default thinking and 8 s / 11 s deadlines all stay as they were.
* **Multi-step implementation:** untouched.

## 1. Real evidence (Windows, dbe7a098)

* Multi-step requests admitted through the Live path succeeded, in about 577–593 ms when warm.
* The planner produced **zero successful responses** during the run.
  * Every request was fully sent: TCP 28–43 ms, TLS 51–86 ms, request sent at 52–87 ms on new connections and 1–2 ms on reused ones.
  * Response headers never arrived before the 8 s cancellation.
  * One HTTP 503 came back at 1.84 s. Its one-time re-issue then hung.
* Failures occurred on both new and reused connections. Connection setup and request sending are therefore **not** the problem. The provider was not answering within 8 s.

## 2. Research findings (sources at the end)

1. **The configured model is deprecated.** Google's documentation states that `gemini-3.5-flash` "is a deprecated earlier-generation Flash model … Requests to gemini-3.5-flash are automatically routed to Gemini 3.6 Flash". The newest Flash model is Gemini 3.8 Flash.
2. **Default thinking for 3.5 Flash is `medium`.** `minimal` and `low` are supported. Google recommends `minimal` (Flash-Lite) or `low` for latency-sensitive routing and classification.
3. **The Interactions API has a reported tail-latency problem compared with generateContent.** One third-party project, on a different model family, measured p99 672 s vs 216 s and 12 zero-chunk stalls of 600 s or more. The stall appeared after moving to `/v1beta/interactions` and was fixed by routing through `streamGenerateContent`. This is independent evidence, not Google's statement.
4. **503 "model is overloaded" means shed load on Google's side.** It is unrelated to tier, transient, and common on the free tier during busy hours. A forum report describes the same pattern on Windows/httpx for both Interactions and generateContent.
5. **SDK and HTTP behaviour in the pinned `google-genai` 2.22.0**, checked in its source:
   * The Interactions resource has its own retry policy: 408/409/429/5XX, 500 ms–8 s backoff, 30 s maximum. Jarvis disables it (`retry_config=None`), which is verified.
   * `HttpRetryOptions(attempts=0)` means a single attempt on `models.*`.
   * When `aiohttp` is installed and no custom httpx client is passed, the SDK sends `generate_content` through aiohttp. Interactions always uses httpx.
   * The pooled client is HTTP/1.1. Neither client has a timeout below the application deadline (`read=30 s` on the pooled client, `None` in the SDK).
6. **No application defect explains a missing response to a fully sent request.** I reviewed every Jarvis-side cause the brief listed:
   * request construction (about 2.7 k input tokens, small schema);
   * SDK retries (off);
   * connection reuse (failures also on fresh connections);
   * cancellation (clean, and logged);
   * the event loop (deadline timers fire on time);
   * routing calls (one route call per request, as designed).

   None of them produces "sent, no headers for 8 s". Model, transport and thinking level remain the candidates, and only provider measurements can decide between them.

## 3. What was built

| Item | Description |
|---|---|
| `tools/windows/planner_diagnostic.py` | Standalone and read-only. It captures the REAL route and plan requests by running the production planner against this PC's capability catalogue. It sends them through the production adapter (`parse_with_telemetry`) in a paced matrix of about 19 requests: minimal vs real payload; Interactions vs GenerateContent; default vs minimal/low thinking; pooled vs SDK client; configured model vs up to two available free-tier alternatives (listed via `models.list`, no generation quota). The observation deadline is 30 s. Per request it records outcome, HTTP status, attempts, new connection, TCP/TLS/sent/headers times, total time, the `server-timing` header, tokens (in, out, thought), schema validity, and route / first-action correctness. Output is a Markdown and JSON report. `planner-recommendation.json` is written only if a configuration answers route AND plan correctly within 8 s per call and 11 s to the first action; otherwise a stale file is deleted. The API key is never printed (only "present: yes/no", plus key-pattern redaction of error text). |
| `GeminiStructuredOutputClient(transport=…)` | A `generate_content` transport that sends the identical system prompt, input and JSON schema (`response_json_schema`, `thinking_config`). It is selected by `JARVIS_HANDS_PLANNER_TRANSPORT`. Default: `interactions` (unchanged). It shares telemetry, cooldown and failure classification with the existing path, and a 429 on this transport is parsed from `APIError.code`. |
| Lab wiring | `-PlannerDiagnostic` runs the tool inside the lab environment, with no voice, Hello, Authority or execution. Later acceptance runs apply `planner-recommendation.json` to the **lab only**: model, transport and thinking levels. Use `-NoPlannerRecommendation` to opt out; explicit `-RouteThinking`/`-PlanThinking` switches win. |
| Logs | The provider lines now carry `transport` and `model`. |

Tests:
* `tests/test_planner_reliability.py` adds 13 tests. They cover transport payload equality, default thinking, the 429 path, configuration, failure classification, recommendation logic (keep, change, refuse), key redaction, probe recording (timeout, 503, daily quota), phase and status telemetry against a real local HTTP server, an end-to-end run with a fake provider, and the lab wiring.
* Full suite with real OPA 1.0.1: **5,248 passed, 16 skipped**. ruff is clean.
* An early version made the shared 429 parser read `APIError.code` for every caller. That broke 64 routed and paid-fallback tests. I scoped it to the new transport, and those tests pass again.

## 4. Why no production default was changed

The evidence so far shows *that* the provider does not answer in time, not *which* configuration does. Switching the model, transport or thinking level blind would be the speculative fix the brief rules out. The diagnostic measures exactly these alternatives with the real payloads, and the recommendation is applied automatically in the next lab run. This needs one diagnostic run (about 4–10 minutes, about 19 requests) and one confirming acceptance run, not repeated failing trials.

## 5. Decision rules for the report

| Evidence | Meaning | Action |
|---|---|---|
| Production replica answers, but after 8 s | Provider latency with the current settings | The recommendation picks the measured faster setting (thinking, transport or model) |
| GenerateContent answers in time and Interactions does not (same model and thinking) | Interactions-path latency | `transport=generate_content` |
| Only minimal/low thinking answers in time | Thinking cost | Set the thinking levels |
| Only an alternative model answers in time | Capacity of the deprecated or routed model | Change the model (quota is per model) |
| Nothing answers, including minimal requests, or there are 503s | Provider incident or overload | No change; re-run later |
| 429 with quota IDs | Quota | Report the quota ID; no paid fallback |

## 6. Deferred

* Production adoption of the recommended configuration: an owner decision after the confirming lab run.
* Any deadline change.
* A per-model cooldown key.
* Streaming transport.
* Typed Live action schema.
* V1 research authorization and native Chrome remain separately deferred.

## 7. Commands

See §8 of the reply: one command for the diagnostic, then the acceptance run.

## Sources

* Gemini 3.5 Flash status, thinking levels and defaults: https://ai.google.dev/gemini-api/docs/whats-new-gemini-3.5
* Gemini 3.5 Flash-Lite thinking guidance: https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-5-flash-lite
* Interactions vs streamGenerateContent tail latency (third-party report): https://github.com/NousResearch/hermes-agent/issues/157372
* Intermittent 503 on Interactions and generateContent (forum): https://discuss.ai.google.dev/t/intermittent-http-503-on-interactions-and-generatecontent-while-models-list-and-short-requests-succeed/186825
* 503 overload behaviour (forum): https://discuss.ai.google.dev/t/error-the-model-is-overloaded/48410?page=4
* Rate limits: https://ai.google.dev/gemini-api/docs/rate-limits
