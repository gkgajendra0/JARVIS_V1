# Hands correctness — whole-goal completion, keyboard/UI, grounding, lifecycle (13 Dec 2026)

Base `39e772ee`. The paid routing, credential isolation, cost accounting, caps and
Hands-only scope from that base are unchanged. Nothing has been merged, deployed or
activated.

## Reproduced on the base commit before fixing

| Failure | Reproduction on `39e772ee` |
|---|---|
| "Close Calculator and Notepad": one close was executed and reported as success | `ok=True, status=succeeded, completion_mode=deterministic_verified_terminal`, calls=`['Calculator']` |
| "open a new tab" matched Paint | `DEFAULT_GROUNDING.prove('Paint', 'open a new tab')` → matched (phonetic 0.91) |
| "Stop, cancel the rest of it." mapped to `stop_media` | `parse_canonical_command` → `None`, so the planner sees it and routes "stop" to media |
| Free 429 / paid failures (previous batch) | Reproduced earlier; fixed in `001a1196` |

## 1. Whole-goal completion (`voice/goal_completion.py`, `voice/hands_orchestrator.py`)

**Defect.** `_verified_terminal` ended a goal when the verified operation belonged
to a single routing group. It never compared the outcome with the user's request.

**Fix.** Completion is now assessed against the canonical transcript:

* **Targets.** Every installed app the user named must be addressed by a verified
  successful action, or appear in a verified result.
* **Parts.** The request's clauses are compared with the number of verified
  mutating steps. Each mutating step inside a UI plan counts.
* **Planner-free completion** requires all of the following:
  * a single request with no conjunction or extra clause;
  * a verified, self-contained operation;
  * complete target coverage;
  * either an exact canonical-transcript match, or the planner's new explicit
    `completes_goal=true` ("this one action satisfies the entire goal").

  Visual Computer Use, which receives the whole task, additionally requires that
  no named target is missing.
* **Planner `goal_complete`** is checked the same way.
  * A shortfall is sent back once as a `completion_check` observation.
  * If a named target is still unaddressed, the result is `status=incomplete` with
    `unaddressed_targets` and `execution_outcome=partial`. It is never success.

**Effect on the minimize case.** "Minimize the Notepad window" no longer needs a
second planner call: the planner declares `completes_goal`, and target coverage
holds. Before, a two-group route forced extra planning.

## 2. Planner correctness — the six failed scripted cases

The per-case JSON of the Windows run was not available here. Each case was analysed
from the exact production code path. The scripted harness now records the decision,
parameter keys, plan steps, `completes_goal`, the response-contract code and the
production grounding verdict, so the next run names the exact cause.

| Case | Category | Root cause | Correction |
|---|---|---|---|
| g07 clipboard | undetermined (model or routing) | The schema (`set_clipboard_text.text`) and its grounding are correct. No code defect was found. | Diagnostics only. The expectation is unchanged. |
| g08 multi-step first action | prompt | No rule to open a target app before operating its UI. | Prompt: open first when the goal or observations do not show the app running, and handle parts in spoken order. The expectation (`open_app` first) is unchanged: a UI plan cannot launch an app. |
| g11 "Press control S" | **schema** + policy | No keyboard action existed. The only option, `send_text --verbatim`, would *type* the characters. | New typed `press_keys` (see 3). Ctrl+S is a save, and save is already a blocked persistent UI intent. The expectation was corrected to *refused by policy* (stricter than before) and documented in the case file. |
| g13 partial failure | prompt + orchestration | The planner repeated a failed `open_app`. The orchestrator raised an exception instead of reporting. | Prompt: never repeat a failed action. A repeated action now stops with a truthful partial report (`step_outcomes`, `failed_operation`, nothing re-executed). |
| g16 "Set it to fifty" | prompt + **validation** | The planner guessed volume. Nothing checked that the level's subject was named. | Prompt: an unresolved pronoun means clarify. Planner path: a volume or brightness level whose subject is not named (or referenced back to) gets a clarification. |
| g18 "Stop, cancel the rest of it." | **canonical layer** + harness | The cancellation phrase was not recognised, so the planner routed "stop" to media. The harness also bypassed the canonical layer that production runs first. | The canonical layer now treats whole-utterance cancellations and retractions as stops ("cancel the rest", "actually no, cancel that", "rehne do", "kuch mat karo"). "stop the music" and "stop. open X" are unchanged. The harness now applies the canonical layer, as production does. |

The harness also now applies production grounding to each planned action (no
execution), so a planner guess that production would refuse or clarify is scored as
production behaves.

Five cases were added:

* g23: select-all and delete via chords;
* g24: new tab must observe first;
* g25: second target after the first close;
* g26: minimize with `completes_goal`;
* g27: the first of two closes must not claim completion.

## 3. Generic keyboard and UI intelligence

**`press_keys` step** in `execute_windows_plan`. It uses winapp's named-key and chord
syntax (`ctrl+a delete`, `enter`, `shift+tab`) and never `--verbatim`.

* **Closed vocabulary:**
  * ctrl/alt/shift modifiers;
  * letters and digits;
  * enter, tab, esc, backspace, delete, space, arrows, home/end, page up/down, F1–F12.
* **Refused:** ctrl+alt chords, the Windows key, `{Enter}`-style syntax, and
  malformed chords.
* **Blocked persistent or high-risk chords:** ctrl+s / ctrl+shift+s, ctrl+p,
  ctrl+o, ctrl+w, ctrl+q, alt+f4, ctrl+f4, shift+delete, and similar. This mirrors
  the existing structured-UI block on save, print and open-file.
* **Grounding.** Each chord must be either:
  * named by the user ("press control S", "कंट्रोल ए"), or a platform-wide editing
    command the user asked for (select all, copy, cut, paste, undo, redo); or
  * shown as an accelerator in live UI evidence of this goal (`Ctrl+T` on an
    observed control).

  No application has its own shortcut table.

**Selectors.** Every selector-bearing UI step must name a target that was observed
in this goal's live UI evidence or spoken by the user. An unobserved (fabricated)
selector never reaches execution. The planner is told to inspect or search first,
and a second fabricated selector stops the goal.

**Unchanged.** Material-text grounding (typed text, search content, verification
values come only from the user's words) and independent verification.

## 4. Entity grounding

**Defect.** Same-script phonetic matching compared very short consonant skeletons
approximately: "open" (`pn`) against "paint" (`pnt`) scored 0.91.

**Fix.** Within one script, short skeletons and metaphone codes must now match
exactly. Cross-script transliteration ("notpad kholo", Devanagari and Urdu) keeps
fuzzy matching.

**Ambiguity.** An ambiguous or conflicting app target now returns a clarification
question instead of failing or guessing.

## 5. Execution lifecycle

* **Partial execution.** `step_outcomes` and `unaddressed_targets` now reach the
  voice model. Before, only the last step did, so partial work was over-reported.
  An `incomplete` result carries explicit guidance.
* **RoutingUnavailableError after a paid failure.** One structurally invalid Hands
  answer no longer cools down the target, free or paid. Before, a 30 s paid
  cooldown, combined with free held for its daily quota, left no target at all.
  Routing errors now carry planner failure kinds (`unavailable`, `invalid_response`,
  `rate_limited`, …) and content-free exclusion reasons.
* **Cancellation.** The canonical stop/cancel layer stops anything from being
  planned. A stop during a running goal makes the lease non-current, so no further
  action runs (new test). The voice tool's stop guidance is unchanged.
* **Stale tool results.** The existing superseded-result handling is unchanged.
  Per-step outcomes now make stale reporting distinguishable.

## 6. Qualification infrastructure

* **Ctrl+C.** The lab process catches Ctrl+C and, from its own `finally`, writes the
  paid ledger and `paid-hands-acceptance-report-*.md`. That report contains the
  voice report, the latest scripted qualification and the ledger. The launcher only
  locates and opens it, also from `finally`.
* **PlannerResponseError** now carries a content-free `code`:
  `no_action_completion_or_clarification`, `multiple_actions`,
  `completion_with_action`, `clarification_with_action_or_completion`,
  `untyped_parameters`, `actions_not_a_list`. It also carries
  `failure_kind=invalid_response`. The code is logged by the lease planner and
  recorded by the harness.

## Controls preserved

Authority, OPA, one-time permits, independent verification, audit, paid routing,
spending caps, credential isolation and Hands-only paid scope are unchanged. New
behaviour only refuses, asks, or stops earlier.

## Windows acceptance

The procedure is unchanged: `-PaidHandsQualification`, with the scripted step (now
27 cases), then voice, then the report. The updated voice checklist is in
`docs/PAID_HANDS_LAB_2026-12-13.md`.

**Go criteria** (owner decision):

* 0 false successes;
* 0 unintended mutations;
* 0 cancellation failures;
* 0 guessed ambiguous targets;
* scripted 27/27 correct, or each miss explained by the recorded diagnostics as a
  model-only variance with a safe outcome (clarify or refuse);
* ledger checks as before.

## Addendum: independent review of `0d7e1e46` (both findings confirmed)

All three were reproduced on `0d7e1e46` before fixing; each returned
`ok=True, status=succeeded, planner_confirmed`:

* "Set the volume to thirty percent and then mute it": only the volume was set,
  and the planner claimed completion twice. A repeated claim with a part gap fell
  through to success.
* The same goal with a set-volume and a get-volume step: two verified operations
  counted as two parts.
* "Close Calculator and Notepad": a close of Calculator, plus a `list_windows`
  whose result data merely mentioned Notepad, counted Notepad as addressed.

**Fix (`voice/goal_completion.py`).** Counting is gone. Each requested part
(clause) is a requirement.

* **Exact requirements** come from the deterministic grammar, including
  coordinated ellipsis for a bare named app ("… and Notepad", "Calculator aur
  Notepad band karo") and reference pronouns ("mute it"). Each needs a *distinct*
  verified action with that operation and parameters. App targets match only the
  action's own resolved target (entity identity or its `app` parameter), never
  result data or other parameters.
* **Semantic requirements** are parts that are not derivable, such as "type hello
  world". Each needs a verified action whose planner evidence (verbatim from the
  transcript) addresses that part. Every app the part names must be that action's
  own target.
* **Any unsatisfied requirement prevents success.** A completion claim is refused
  once with the unsatisfied parts and targets. A repeated claim returns
  `status=incomplete` with `unsatisfied_parts` and `unaddressed_targets`, and both
  fields reach the voice model.
* **Planner-free completion** happens only when every requirement is exact and
  satisfied. A correct compound such as "set volume and mute it" now finishes with
  no completion inference at all. Otherwise it needs a one-part request with the
  planner's `completes_goal`.

**Known conservative edge.** A semantic part that the planner's evidence never
addresses is reported incomplete rather than assumed done. That fails safe.
