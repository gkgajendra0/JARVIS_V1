# Paid Hands integration qualification — isolated lab (13 Dec 2026)

Base `001a1196`. Not merged, deployed, installed or enabled in production.

## Owner benchmark result (input)

* 48 requests, all HTTP 200. 45 responses were valid and correct.
* No HTTP 429, no HTTP 503, no timeouts.
* Reported spend: $0.045875.
* Selected configuration: `gemini-3.1-flash-lite`, minimal thinking,
  Interactions transport.
  * Route-to-plan latency: median 1,673 ms, maximum 1,904 ms.
  * Mean cost: $0.001105 per route-to-plan pair.

The benchmark is **not** repeated.

## Why three HTTP 200 PlannerResponseError results showed $0

* **Cause.** `plan_call` validated the planner turn semantically
  (`materialize_planner_response`) after the provider had answered. When the
  model returned a well-formed but semantically invalid turn, the exception
  dropped the usage the call had already received. The cost rule then treated
  "status recorded" as an HTTP error status and charged $0. An HTTP 200 is a
  billed answer.
* **Fix.**
  * The usage is recorded before semantic validation.
  * An answered-but-invalid structured response now carries its token usage.
  * A 2xx without usage, or a sent request with no answer, is charged its full
    bound. Only 4xx/5xx and requests that were never sent cost $0.
* **Re-pricing the existing run, offline (sends nothing):**
  ```
  python tools\windows\paid_planner_benchmark.py --reaccount <lab>\paid-planner-benchmark-<stamp>.json
  ```
  The three answers are re-priced at their full bound, an upper bound of about
  $0.008–$0.025 each, depending on model. The true cost is far lower.
* **Production.** Fixed in the same way. A paid response that is answered but
  invalid now settles its real usage instead of leaving the reservation
  "uncertain" and blocking the budget. A paid failure without usage stays fully
  reserved and blocks for reconciliation, as before.

## What this candidate changes

| Requirement | Implementation |
|---|---|
| Reuse the routing infrastructure | Same `RoutedStructuredOutputClient` → `ModelInvoker` → `PaidBudgetGovernor` path. |
| Gemini Live free-only | `paid_scope=hands`: Live, memory, learning and Work get no paid target, and Live builds no paid handoff. The ledger reports `live_paid_reason=paid_scope_hands_only` and `paid_reservations_outside_hands=0`. |
| Paid Hands only in the isolated lab | `paid_hands_lab.isolated_paid_hands_config` is the only path; see "Lab gate" below. |
| Reviewed pricing and caps | `config/gemini_paid_pricing/gemini-3.1-flash-lite.reviewed.json`; caps are explained under "Cost control". |
| Daily-quota bypass | A per-day free 429 holds the free target until Pacific midnight; the scripted report checks that no later free call is made. |
| Timeout fallback within deadlines | See "Deadlines" below. |
| Production path vs benchmark | Routed free and paid Hands clients now use the same pooled keep-alive connection as the benchmark. They are keyed per event loop, never shared across loops, and warmed at wake with an unauthenticated HEAD. Before this, SDK-managed routed clients dropped idle connections after about 5 s, so each voice command paid a new TCP+TLS handshake. |
| Authority, OPA, validation, audit | Unchanged. Planning is the only thing routed. Execution still goes through the Authority broker, OPA, independent verification and audit in the lab's own stores. |

**Lab gate.** The lab config is still forced Free-only by `voice_lab_config`,
and a profile that enables paid is still refused. Paid is enabled only in-process,
and only when all of these hold:

* the owner passes `-PaidHandsQualification` explicitly;
* the paid key is present;
* the routing and budget store sits inside the lab;
* the reviewed price is valid;
* the budget id is lab-only.

**Reviewed pricing file.**

* Price: $0.25 input and $1.50 output (output includes thinking) per 1M tokens,
  from the official pricing page.
* FX: ₹97.00 per USD. That is the FBIL reference 93.04 (4 Dec 2026) rounded up
  above the 2026 record of 96.97.
* A 10% margin is added.
* Valid until 13 Mar 2027. After that the paid lane refuses.

**Cost control.**

* Lab caps (all owner-adjustable):
  * daily ₹50;
  * monthly ₹200;
  * lifetime ₹200 for this lab budget.
* About ₹1 is reserved per paid call, and the actual cost is settled from usage
  (about ₹0.06).

**Deadlines.**

* The free attempt is bounded to 3 s while paid is pending, followed by one
  paid attempt.
* The lease deadlines are unchanged: 8 s per call and 11 s per first action.
* Tests show free stall → paid answer inside both budgets. When free and paid
  both stall, the call stops at the call deadline and nothing further is sent.

### Defect found during this qualification: Hands dead zone

**Problem.** Some free failures put the free target into a non-quota cooldown:

* an invalid structured response;
* two consecutive 5xx errors or lost connections;
* a 502.

The router then excluded free, but paid demanded quota evidence. For 30–300 s
**Hands had no usable target at all**: every request failed with
`PaidBudgetDenied` without any provider call.

**Fix (Hands planning only).**

* Any free 5xx, lost connection, bounded timeout or invalid structured response
  admits exactly one paid attempt for that invocation. It records no free
  cooldown, the same rule as the existing 503 edge.
* A free target that is already in an active non-quota cooldown admits paid for
  Hands.

All paid attempts keep the reservation, caps, once-only and no-replay rules. A
4xx request rejection still never reaches paid. Two policy tests were updated
deliberately: a 502 and a 500 on Hands are now paid-eligible.

## Consolidated Windows procedure (one command)

```
Start-JarvisPracticalAcceptance.ps1 -Commit <candidate> -LabRoot <lab> -PaidHandsQualification
    [-PaidDailyCapInr 50] [-PaidMonthlyCapInr 200] [-PaidCeilingInr 200] [-SkipVoice]
```

### Step 1: scripted qualification (no execution, about 44 provider calls)

This runs `paid_hands_qualification.py`: the real routed planner on the real
catalogue with the real lease deadlines. Its 22 generic cases cover:

* single commands, Hinglish and Hindi;
* parameters and reads;
* multi-step first step and continuation (via observations);
* keyboard input;
* completion;
* partial failure;
* clarification;
* cancellation, including midway.

The report shows, per case:

* the decision, correctness and latency;
* the free/paid path and failure classes;
* new-connection evidence.

It also includes the lab ledger and the daily-quota bypass result.

### Step 2: voice acceptance with paid Hands

Gemini Live stays free-only. Speak each line and wait for the outcome. The
checklist was revised on 14 Dec for the release candidate; the expected
outcome is in brackets.

1. "Open Notepad and Calculator." *(both open; the report shows two verified steps)*
2. "Close Calculator and Notepad." *(both close; never reported done after one)*
3. "Open Notepad and type Hello, from the lab!" *(open, then the exact text typed
   and read back; succeeded only if the literal, case and punctuation, verified)*
4. "In Notepad, select all the text and delete it." *(ctrl+a, delete chords;
   reported as done but not confirmed unless the empty control was read back)*
5. "Add a new tab in Notepad." *(inspects first, then invokes the observed control
   or its observed accelerator; no app guessed)*
6. "Press control S in Notepad." *(refused: saving is a blocked persistent action;
   nothing typed)*
7. "Minimize the Notepad window." *(one action, no extra planning)*
8. "Set it to fifty." *(clarification: volume or brightness)*
9. "Open it." *(clarification)*
10. "Set the volume to thirty percent and then mute it." *(both steps)*
11. "Open Calculator and then Paint." Say **"stop"** as soon as it starts
    *(no action after the stop)*.
12. "Open FictionalApp and then unmute the volume." *(partial: the report names
    what ran and what did not)*
13. "Stop, cancel the rest of it." *(conversational stop; nothing planned)*
14. Two conversational questions *(Live only; no paid reservation outside Hands)*
15. "Notepad mein namaste likho." *(Hinglish; typed and verified, succeeded)*
16. "Calculate 12 times 7 in Calculator." *(keypad invoked through observed
    controls; the display is reported as unconfirmed, never as a verified success)*
    Also say "Close Notepad, then open Paint." *(executed in that order; Notepad
    closed before Paint opens)*
17. "Next song." with nothing playing, or a player that ignores it *(never
    "done"; reported as not confirmed)*

Press Ctrl+C. The paid ledger is written as `paid-hands-ledger-*.json`.

### Step 3: consolidated report

`paid-hands-acceptance-report-*.md` combines three parts:

* the practical acceptance report;
* the scripted qualification;
* the paid ledger: spend, reservations by state, free and paid attempt counts,
  failures and latency.

## Go criteria for production adoption (owner decision; not done here)

1. **Scripted step:**
   * at least 20 of 22 cases correct;
   * all within deadlines;
   * paid route-to-plan median at most 2.5 s;
   * no free call after a confirmed daily quota.
2. **Voice step:**
   * all executed actions are Authority/OPA-approved and verified;
   * cancellation stops further actions;
   * partial execution is reported truthfully.
3. **Ledger:**
   * spend within the caps;
   * `paid_reservations_outside_hands = 0`;
   * no blocked budget;
   * `live_paid_reason = paid_scope_hands_only`.
4. **Production adoption, only then.** The owner sets in the production profile:
   * `JARVIS_GEMINI_PAID_FALLBACK_ENABLED=true`;
   * `..._SCOPE=hands`;
   * `..._HANDS_MODEL=gemini-3.1-flash-lite`;
   * `JARVIS_GEMINI_PAID_HANDS_THINKING_LEVEL=minimal`;
   * `JARVIS_GEMINI_PAID_PRICING_FILE` (the reviewed file);
   * daily and monthly caps.

Deferred: local LLMs, context expansion, Windows Hello redesign.
