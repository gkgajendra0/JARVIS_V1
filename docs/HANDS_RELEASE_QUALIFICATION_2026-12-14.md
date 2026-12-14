# Hands correctness and release qualification (14 Dec 2026)

Branch `claude/hands-release-20261214`, based on `ebcd3ebd` (ChatGPT's semantic
completion correction, which was based on `8d97a23c`). It supersedes
`docs/HANDS_SEMANTIC_COMPLETION_2026-12-13.md` and the completion sections of
`docs/HANDS_CORRECTNESS_2026-12-13.md`. It does not merge, deploy or activate
anything. Providers, the paid Hands configuration (`gemini-3.1-flash-lite`,
minimal thinking, Interactions), routing, quotas, caps, credential isolation,
Authority/OPA, permits, cancellation and audit are unchanged.

## 1. Architectural assessment

Before this branch, the system decided whether the *user's goal* was achieved
using English text heuristics over the transcript and the planner's own
`evidence` string. Both earlier designs had that flaw:

* **`8d97a23c` (mine):** per-clause requirements, with satisfaction partly judged
  from planner evidence words.
* **`ebcd3ebd` (ChatGPT):** stricter, but built on the same foundation. It used:
  * English regex verb tables;
  * a word-subset check of clause words against evidence words;
  * token-normalised literal comparison;
  * forced ordering for every compound.

That foundation cannot be repaired by adding vocabulary. It is replaced:

1. **Requirement ledger.** On its first turn the planner declares
   `goal_requirements`. Each requirement carries:
   * a verbatim span of the user's words;
   * the operation;
   * `kind` (change or read);
   * `target`, `text` and `keys`, only when the user stated them;
   * `order_free`.
2. **Language-agnostic validation.** JARVIS validates the ledger against the
   transcript (`goal_completion.build_ledger`). It checks only structure, never
   vocabulary:
   * spans verbatim and non-overlapping;
   * every clause of the request covered;
   * the operation is a candidate;
   * the target lies inside its span, and an ambiguous target triggers a
     clarification;
   * text is verbatim and exact in case and punctuation;
   * keys are valid, not blocked, and spoken;
   * every clause the deterministic grammar can derive agrees with a requirement,
     and its parameters (e.g. a percentage) are inherited.
3. **Transcript ledger.** When every clause derives deterministically, JARVIS
   builds the ledger itself and needs no planner declaration. Requirements on
   pairwise-distinct named targets are order-free; anything sharing a target or
   an unnamed device keeps the spoken order. A planner ledger can replace a
   transcript ledger only by adding parts, never by relaxing it.
4. **Effect evidence.** A requirement is satisfied only by an executed effect:
   * matching operation and target, and the exact literal for text;
   * for UI plans, judged from the executor's own step records (index, action,
     exit code).

   Evidence levels:
   * **verified:** the executor's own verification, a read-only step, or a later
     `verify_value` record that verified the same literal;
   * **performed:** executed but unconfirmed.

   Planner evidence and planner claims are never proof. One effect satisfies one
   requirement. Spoken order is enforced unless `order_free`.
5. **Outcomes:**
   * all verified → `succeeded` (planner-free as soon as it is established);
   * all performed, some unconfirmed → `unverified` (ok false, truthful guidance);
   * missing parts → claim refused once, then `incomplete`;
   * no valid ledger → claim refused once, then `unverified`.

   A verified individual operation never implies the whole goal.

There are no application workflows: calculation, editing and tabs go through
generic UIA:
* observe;
* invoke observed controls or spoken/observed keys;
* read back.

## 2. Confirmed defects and root causes

| # | Defect | Root cause | Correction |
|---|--------|------------|------------|
| D1 | Hindi/Hinglish typing never completes ("Notepad mein hello likho") | English regex verb table in `_semantic_positions` | Ledger: operation declared, validated structurally |
| D2 | Case-only literal mismatch accepted (typed `hello` for "Type Hello") | Literal compared after token normalisation | Exact literal compare (NFKC + whitespace only) |
| D3 | Dictated text containing "and" never completes ("type salt and pepper") | Clause splitting on conjunctions inside dictation | Planner span covers the dictation; text verbatim |
| D4 | Unordered compound in other order rejected ("Open Calculator and Notepad") | Order forced for every compound | Order from dependence; `order_free` |
| D5 | Result without step records accepted as typed and verified | Plan-level `verification_passed` trusted | UI plans judged only from executor step records |
| D6 | A mutating UIA plan followed by any inspect is marked verified | `hands_transaction._normalize_read_observation` promotes `post_mutation_observation` | Ledger ignores that flag (it is kept only as a planner/escalation hint) |
| D7 | `step_outcomes.verified` defaulted to `result.ok` | `.get("verification_passed", ok)` | Same effect level as the ledger |
| D8 | Media next/previous/toggle reported verified without observing a change | No post-condition for those operations | Track/state change polled (≤1 s); else `verification_passed: false` |
| D9 | Live plan and fast path reported an accepted-but-unobserved effect as `failed` | Binary status | New `unverified` status with spoken guidance |
| D10 | `unverified_parts` never reached the voice model | Missing from the compact whitelist | Whitelisted, plus "never say it succeeded" guidance |
| D11 | A refused later step (ungrounded typed text) raised an exception and lost the report of work already done | `HandsOrchestrationError` not handled in the loop | Fed back once; then a truthful `failed` with the per-step report |
| D12 | A planner ledger could relax the order of a deterministic ledger | Ledger replacement by size only | Transcript ledger kept unless the planner's is larger |
| D13 | CI failed at Ruff formatting | Formatting | Formatted; lint clean |
| D14 | 135 Windows CI failures (paid planner, Gemini fallback/Live/operational) | `budget._period_caps` used naive `fromtimestamp(now).astimezone()`, which raises `OSError 22` on Windows for test-clock timestamps; introduced with the 13 Dec spending caps and never run on Windows CI | Aware UTC conversion. Emulating the error on Linux reproduces exactly the same 135 failing tests (set difference empty) |

All except D13 were reproduced before fixing:
* D1–D5 against `ebcd3ebd` with a script at the `assess()` boundary: 5 defects
  observed, each confirmed (D2 returned `complete=True` for typed `hello` against
  "Type Hello").
* D6–D12 by inspection and by new tests that fail without the fix (D12 was
  checked by reverting the fix).

## 2a. Independent review of `c05cc11c` (14 Dec, evening)

The ledger architecture is retained unchanged in shape. Three review concerns
were investigated in `goal_completion.py`. All three reproduced as false
successes, and two adjacent defects were found in the same code.

| # | Defect (reproduced on `c05cc11c`) | Root cause | Correction |
|---|---|---|---|
| D15 | "Open Notepad and type hello in Notepad" with only `Open Notepad` declared was accepted and completed as verified | `_overlaps` treated any shared word ("notepad") as coverage | Positional coverage: a clause is covered only when spans contain most of its content tokens, located in the transcript; the agreement check uses the same rule |
| D16 | "Add a new tab": invoke `AddTabButton`, then `verify_value(TitleBar, "Notepad")` was verified | `_verified_by_check` accepted any later passed check | The check must read the control the effect changed (its selector, or the control focused before untargeted typing/keys); without a literal it must expect a value from that requirement's own span that is not merely the target |
| D17 | Typed into `Editor`, verified `hello` in `SearchBox`: verified | Same as D16 | Same; a literal into an unknown (focused) control is still proven by its literal |
| D18 | "Close Notepad, then open Paint" (also "phir", "before", "after that") was order-free; reverse execution completed | Independence of targets overrode explicit sequencing | Explicit sequencing connectors keep the spoken order across different apps; pure coordination ("and", "aur", ",") of distinct apps stays order-free |
| D19 | "Open Notepad or Calculator" demanded both; "Open Paint after close Notepad" demanded the reverse of the meaning | Connectors ignored | `or`/`या` and inverting `after` yield no deterministic ledger; the planner states the requirements (or asks) |

Reproduction script results on `c05cc11c`, then on the fix:
* **D15:** complete and verified → `uncovered_part`.
* **D16 and D17:** verified → performed (`unverified`).
* **D18:** reverse order completes → incomplete.
* **D19:** both / the wrong order required → no deterministic ledger.

Deliberate consequences:
* A UI effect whose result appears in a different control (e.g. Calculator's
  display after pressing keypad buttons) is `unverified`, even when the user
  spoke the value. Accepting checks of other controls is what D16 exploited
  ("Close the Draft tab" proven by reading "Draft").
* Mixed connectors ("open A and B, then close C") keep the spoken order for all
  parts (conservative).
* A planner span covering two clauses with one single-effect operation is still
  the planner's segmentation. Derivable parts are cross-checked; the rest is a
  residual limitation.

The planner prompt now states that the read-back must read the same control.

New adversarial and positive regressions are in `tests/test_hands_ledger_review.py`
(25 tests).

## 3. Evidence semantics that intentionally changed

* An unconfirmed effect is `unverified`, no longer `succeeded` (D5/D6) or
  `failed` (D9). One test contract was updated for this deliberately
  (`test_unverified_fast_execution_returns_failure_without_fallback_replay`: it
  is still never success and never replayed).
* A calculation such as "Calculate 12 times 7 in Calculator" ends `unverified`,
  and the observed display is reported. The governance layer refuses a
  verification value the user never said, and re-reading a value JARVIS just
  observed would be circular. Since D16, even a spoken value read from the
  display does not prove it, because the display is not the control acted on.
* The fabricated-selector scenario now ends `unverified`: inspect, then invoke,
  with no read-back available.

## 4. Regression results (cloud, real OPA)

* Ruff format and lint: clean (1,243 files).
* New/rewritten suites: 77 tests.
  * `test_hands_semantic_completion.py` (28): ChatGPT's six scenarios, ported,
    plus literal, Hindi/Hinglish, conjunction, mock and ledger-rejection codes.
  * `test_hands_release_scenarios.py` (14): open/close any order, wrong order,
    select-all-delete, calculation, literal mismatch, failed read-back, wrong
    app, invented ledger, partial failure, refused later step, order relaxation,
    spoken outcome.
  * `test_hands_correctness.py` (35).
* Full suite: **5,403 passed, 16 skipped, 0 failed** (after D15–D19).

## 5. Requires Windows (not provable in the cloud)

* The real planner's ledger quality (spans, `order_free`, text literals), for
  free and paid models. The prompt and schema changed, so the 27-case scripted
  qualification must be rerun. The provider benchmark is not rerun.
* winapp `verify_value` read-back on real Notepad and Calculator controls.
* Media change detection timing (1 s settle).
* Spoken truthfulness of `unverified` and `incomplete` in Gemini Live.

## 6. Remaining limitations

* Without a readable control (or a value the user said), a UI change can only
  be `unverified`. That is truthful, but a correct outcome is not reported as
  success.
* `_normalize_read_observation` still labels post-mutation observations as
  verified for the planner and visual escalation. Completion no longer trusts it.
* Ledger quality depends on the planner. An invalid ledger is refused (one
  `requirement_check`), and the result is then `unverified`, never success.
