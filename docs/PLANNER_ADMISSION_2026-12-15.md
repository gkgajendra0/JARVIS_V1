# Paid planner admission and schema failure (15 Dec 2026)

Base `9570f317`. Windows acceptance failed before multi-step execution:
* scripted accuracy 8/27;
* free attempts 24, none successful;
* paid attempts 36 (20 denied locally), 15 successful;
* budget `blocked_reason=unknown_usage`.

The failure sequence was:
1. g01–g06 succeeded.
2. g07 failed with `completion_with_action`.
3. g08 got HTTP 400 for schema `HandsPlannerTurn_32122564dd`.
4. Every later paid admission was denied.

No feature, grammar or ledger redesign is included. Spending caps, Authority/OPA,
grounding and Live (free-only) are unchanged.

## A. HTTP 400: the g08 schema

**Reconstruction.** The schema name is a digest of the shortlist.
`open_app, close_app, execute_windows_plan` reproduces `HandsPlannerTurn_32122564dd`
exactly. A copy of that exact schema is in
`tools/windows/planner_schema_g08_9570f317.json`.

**Provider rules** (ai.google.dev structured output, Interactions):
* Oversized schemas are rejected with 400 INVALID_ARGUMENT for "too many states
  or too much branching".
* The listed causes include large nested `maxItems`, long runs of optional
  properties, and `anyOf` with many alternatives.
* `minLength`/`maxLength` are stripped, not enforced, so the string limits are
  not the cause.

**What made this schema unique.** It is the first schema to combine the
requirement list (up to 8 objects, each with five consecutive optional fields)
with the UI-plan array (12 items, a 12-way step union, nested inside the
actions array). Data points:

| Schema | Provider result | Proxy |
|---|---|---|
| g08 on 13 Dec (same plan union, no requirement list) | accepted | 10,560 |
| g01–g06 on 14 Dec (requirement list, no plan) | accepted | 49,296 (g01) |
| g08 on 14 Dec (both) | 400 | 75,904 |

"Proxy" is a local branching estimate, used for ranking only.

**Correction.** Every requirement field is now required, with null meaning "not
stated". Semantics are unchanged: null is dropped when the ledger is
materialised.
* g08 proxy: 24,320.
* Largest possible 5-group shortlist: 45,152, below the accepted 49,296.

**Provider evidence.** This environment cannot reach Gemini, so acceptance is
established on Windows with `tools/windows/planner_schema_probe.py`:
* one real request per schema: the old g08 schema, the new g08 schema, every
  route group's shortlist, and the largest 5-group union;
* each request is capped at 512 output tokens, and a maximum of $0.1428 is
  printed for approval first;
* each result is recorded as accepted, `rejected_http_400` or inconclusive,
  with the sanitized provider status and message.

**Sanitized error capture.** Every received provider HTTP error on the routed
path is now logged with its HTTP status, provider status (e.g.
`INVALID_ARGUMENT`), schema name and a redacted, truncated message. Quoted text
and key-like tokens are removed, and no request content is logged. Scripted
qualification rows carry the same details.

## B. Paid budget deadlock

**Root cause.** In `invoker.py`, any exception after dispatch without usage was
settled as `usage_complete=False`. That set the reservation to `uncertain` and
the budget to `blocked_reason=unknown_usage`. `budget.reserve()` then denied
everything ("requires reconciliation"). That is how one HTTP 400 blocked all
later paid planning.

**Billing rule** (ai.google.dev/gemini-api/docs/billing): "If your request fails
with a 400 or 500 error, you won't be charged for the tokens used" (it still
counts against quota).

**Correction.**
* A response the provider actually returned with HTTP 400 or 500 settles at
  zero, with audit evidence. "Received" means the SDK's HTTP error class carries
  the real `httpx` response.
* Unchanged, and still conservative (`uncertain`, then blocked): timeouts,
  connection errors, 429, 503, every other status, and errors without a
  received response.
* Owners can reconcile one uncertain reservation explicitly through
  `PaidBudgetGovernor.reconcile_uncertain`, using `-PaidReconcile` in the lab.
  * It requires a documented basis (`provider_usage_record` or
    `provider_confirmed_unbilled_http_status`) and a note.
  * It applies only to `uncertain` reservations, and the audit event is kept.
  * It never reduces an amount already accounted and never bulk-erases.

## C. Planner availability

**Root cause.** A free Hands failure of the one-shot kind (503, 5xx, bounded
timeout, connection) admitted one paid attempt. It deliberately recorded no free
health, so every later request tried free first, paid the same failure, and only
then reached paid.

**Correction (Hands only).** Those failures now feed the standard health policy
for the role-scoped `hands.gemini.free.*` target:
* the first failure marks it degraded;
* a second consecutive failure starts a cooldown of 30 s, doubling to at most
  300 s;
* the router restores the target when the cooldown ends;
* a free success clears the streak.

While free is cooling down, Hands goes straight to paid through the existing
`_hands_free_unusable` admission. A single invalid answer still causes no
cooldown. Live and other scopes are untouched.

**Paid-first diagnostic mode: considered, not implemented.** It would need a
paid admission path that bypasses the "free pressure" gate, which is a spending
control. With the fix above, free failures stop taxing each request. Scripted
rows already record per-attempt slot and failure, so planner correctness is
separable from free instability without weakening that gate.

## D. Response contract (`completion_with_action`)

`goal_complete=true` returned together with one action means "this action
finishes the goal". Completion is never taken from the planner (the ledger
proves it from verified effects), so the claim is now dropped and the action is
validated and executed normally. The planner prompt now says to use
`goal_complete=true` only with an empty action list. Still rejected:
* a completion with no action;
* a clarification combined with an action;
* multiple actions.

## E. Qualification harness

* `-PaidHandsCases g07,g08,g09` runs a targeted scripted qualification under the
  lab caps and never starts the voice test.
* **Early stop.** Qualification stops and the voice test is not started (exit 4)
  when any of these holds:
  * the paid budget is blocked;
  * the paid credential is blocked;
  * three consecutive cases had no provider answer and a denied paid admission.

  Remaining cases are marked `not_run`.

## Regression evidence (cloud, real OPA)

**Reproduced on the base code, fixed now:**
* `test_paid_success_then_provider_400_then_paid_keeps_working`: on the base, the
  budget ends `unknown_usage`.
* `test_hands_free_failures_are_bounded_and_recover`: on the base, free is
  retried on every request.

**Conservatism kept:** 429, 503, timeout, connection error, and a 400 without a
received response all still settle `uncertain` and block.

**Also covered:**
* the schema contract for every shortlist;
* the probe against the real SDK 400 class;
* owner reconciliation;
* the harness early stop and case selection.

**Unrelated time bomb fixed:** `test_paid_planner_benchmark` validated a
generated pricing candidate at a fixed date (14 Dec), so it failed from 15 Dec.

## Requires Windows (real provider)

1. Schema probe: the old g08 schema must be rejected with 400, and every current
   schema must be accepted.
2. Targeted g07, g08, g09 qualification under the lab caps.
3. Only after both pass: the full 27-case scripted run and the 17-line voice
   acceptance.
