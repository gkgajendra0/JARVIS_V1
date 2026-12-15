# Hands planning fallback

When Gemini paid fallback is enabled and the paid credential is available,
a Hands planning request that receives HTTP 503 from the free-configured
credential proceeds directly to one paid planning attempt. It does not first
retry the free request. This uses standard processing; it does not enable
Priority inference.

The 503 is recorded as `service_unavailable_http_503` for exact admission
evidence. It does not establish quota exhaustion or put subsequent requests
into paid-only routing. The next independent request starts with free again,
subject to existing quota state.

Existing quota/rate-limit fallback remains in place. The new 503 edge applies
only to Hands planning, not realtime voice, Work, or memory. Paid failure stops
the current invocation. Existing once-only invocation and action protections
remain in force. With fallback disabled or the paid target unavailable,
existing free transient-error handling remains in place.

Paid service can also fail. This fallback provides another attempt, without
guaranteeing availability or eliminating time spent on the initial free request.

## 13 Dec 2026 additions (paid planner qualification)

* **Bounded free attempt.** While a paid target is pending, a Hands free attempt
  is bounded by `JARVIS_GEMINI_FREE_ATTEMPT_TIMEOUT_SECONDS` (default 3, range
  1-6). Exceeding it is recorded as `hands_free_attempt_timeout` and admits one
  paid attempt for that invocation only, exactly like a 503: no free cooldown, no
  persistent paid routing. Without a pending paid target nothing is bounded.
* **Daily quota.** A free 429 whose `google.rpc.QuotaFailure` names a per-day
  quota holds that free target until Pacific midnight for both transports (the
  Interactions error body is now read as well as the GenerateContent details).
* **Per-credential cooldown.** The planner's own rate-limit gate is keyed by
  credential and model; a free 429 never withholds the paid request.
* **Paid model.** `JARVIS_GEMINI_PAID_HANDS_MODEL` lets paid Hands planning use a
  different (cheaper) model than the free one; a reviewed price for exactly that
  model is required. Paid thinking comes only from
  `JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL` (never the free settings); levels a
  model does not support are refused locally.
* **Scope.** `JARVIS_GEMINI_PAID_FALLBACK_SCOPE` = `hands` (default) | `all`. With
  `hands`, enabling paid fallback adds a paid target for Hands only; Gemini Live,
  memory, learning and Work keep their fallback-disabled path.
* **Spending periods.** Optional `JARVIS_GEMINI_PAID_DAILY_CAP_INR_MINOR` and
  `JARVIS_GEMINI_PAID_MONTHLY_CAP_INR_MINOR` (local calendar) on top of the
  lifetime `JARVIS_GEMINI_PAID_CEILING_INR_MINOR`; outstanding reservations count
  in full until settled.

See `docs/PAID_PLANNER_2026-12-13.md`.

## 13 Dec 2026, second pass (isolated lab qualification)

* Hands one-shot paid triggers now include any free 5xx, lost connection, bounded
  timeout and invalid structured response (no free cooldown recorded). A free
  target already in an active non-quota cooldown also admits paid for Hands, so
  Hands is never left without a usable target. 4xx rejections never reach paid.
* An answered-but-invalid paid response settles its observed usage.
* Routed Hands clients use pooled keep-alive connections per event loop.
* The practical-acceptance lab enables paid only through the explicit, isolated
  `-PaidHandsQualification` switch. See `docs/PAID_HANDS_LAB_2026-12-13.md`.
