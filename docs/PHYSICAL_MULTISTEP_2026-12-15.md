# Physical multi-step failure: "Open Notepad and then type Hello World." (15 Dec 2026)

Base `2c7a3564`. The provider envelope is unchanged; it passed all 21 schema probes.

**Evidence.** `profile-2c7a3564d9a5/acceptance-g09-recovery-20261215-151055.jsonl`
from the lab, read in full. Planner content is not logged by design, so planner
ledgers were reconstructed and reproduced locally.

## Root causes (each reproduced on `2c7a3564`)

| # | Symptom | Root cause | Correction |
|---|---|---|---|
| P1 | Ledger rejected three times with `contradicts_transcript`. The log printed `ledger_requirements=2` after each rejection. | Transcript parsing, not the planner. With the production app catalogue, fuzzy entity grounding "mentions" apps named **Word** (world) and **Hello** inside "type hello world". The coordinated-ellipsis rule only asked whether a clause *mentions* an app, so it derived `open_app "type hello world"`. Every correct planner ledger then contradicted that impossible requirement. | Ellipsis applies only when every content word of the clause belongs to one mentioned app's name. Exact-literal validation is unchanged. Rejections now log the failing part's position (content-free). |
| P2 | `text_not_verbatim` at step 4 | Not reconstructible: planner content isn't logged. It followed three bogus rejections, and the planner rewrote its ledger. Literal validation is kept exactly; a later failure keeps the accepted ledger. | P1 removes the trigger. The rejection log now names the failing part. |
| P3 | `element_not_found`, selector `Document` | `Document` is the editor's UIA control **type**. Selector grounding accepted any substring of the raw observation JSON dump, including `"type": "Document"`. winapp selectors are only an element's `selector`: its unique AutomationId, or a `prefix-name-hash` slug. A name works only as a fuzzy plain-text search. Large inspect payloads were also truncated into a text preview, which could hide real selectors. | **Executable element contract.** See below. |
| P4 | A failed UI step ended the goal | There was no way to tell that nothing had changed. | **Bounded no-effect recovery.** See below. |
| P5 | Owner command silently discarded after the wake acknowledgement (`stale_explicit_reply_outstanding`), then a 15 s timeout | The wake acknowledgement's `generate_reply` was bound as an explicit reply *with tool authority* and registered as an outstanding cause. Owner speech before its audio made that cause stale. It was interrupted before receiving a generation, so it could never retire, and the conversation stayed contested until a provider-session boundary. | **System replies.** See below. |
| P6 | 5 paid planner calls, 20.1 s | Results of P1, P3 and P4: the planner spent a round trip on observing, plus retries. | JARVIS observes locally. See below. |

### P3 correction: executable element contract

* Observing steps (`inspect`, `search`) extract each element's `selector`
  (falling back to an `automationId` that is unique in that observation)
  *before* any compaction. The raw tree is replaced by the element list, the
  window titles and the element count.
* Observations carry `app` and `ui_elements` outside the truncated preview.
* A UI selector is grounded only when it is an observed `selector` **for the
  same app** in this goal, or words the user said. A control's type or name is
  refused before execution.

### P4 correction: bounded no-effect recovery

* winapp's error envelope code is kept on the exception.
* A failed plan reports `failed_step` (index, action, `error_code`) and
  `effect`. `effect` is `none` only for documented pre-action codes
  (`element_not_found`, `stale_element`, `ambiguous_selector`,
  `invalid_arguments`, `no_interactive_desktop`) and only if no earlier step of
  that plan changed content. Focus is not a content change.
* On `effect: none`, the goal re-observes once and continues.
* Anything else is `unknown` and is never retried, so a mutation is never
  replayed.

### P5 correction: system replies

* Wake acknowledgements and proactive prompts are marked as system replies, so
  their handle never gains authority and registers no cause.
* A later provider generation is bound by the unchanged fail-closed rules.
* Stale tool results and stale replies to an earlier request still contest
  exactly as before (tested).

### P6 correction: fewer planner round trips

* After an app is verified open or focused, while a UI requirement is still
  unmet, JARVIS runs a read-only `inspect` itself.
* When the planner proposes an unobserved target, JARVIS observes once instead
  of spending a planner turn on it.
* Both observations go through the normal Authority, OPA and permit path.
* They are excluded from the repeated-action guard.

Expected path for the physical command: route, then plan (open plus ledger),
open, local inspect, plan (type plus verify), type. That is **2 planner turns**
instead of 5, with deadlines and spending controls unchanged.

## Evidence for the executable-selector rules

Microsoft's winapp docs (ui-automation) list three kinds of selector:
* the AutomationId, shown when unique;
* a semantic slug, `prefix-name-hash`, which may go stale after UI changes;
* a plain-text case-insensitive substring match on Name or AutomationId.

The JSON elements carry `selector`, `type`, `name` and `automationId`. A
`--target` focuses the element before sending keys. `element_not_found` and
`stale_element` fail without acting.

The exact JSON element schema is in a linked reference this environment could
not read. The extractor therefore accepts only the `selector` field (or a
unique `automationId`). **The physical run must confirm the field name.** If
no elements are extracted, the planner sees `element_count: 0` and the goal
fails safely; it never types into a guessed control.

## Regression (cloud, real OPA)

* `tests/test_hands_physical_20261215.py` runs end to end through the real
  voice orchestrator, the real app resolver (with Word and Hello installed), the
  real structured executor and the real winapp CLI adapter, against a fake
  winapp *process* that follows the documented selector rules. It covers:
  * the physical command, with 2 planner turns and the exact literal typed once
    into the observed slug;
  * a control type refused before execution;
  * a stale slug recovering once with nothing typed by the failed attempt;
  * an uncertain effect never retried;
  * the executor's error code and `effect`;
  * selectors surviving a ~57 KB tree;
  * extraction rules and the error envelope.
* Ledger: `tests/test_hands_ledger_review.py` (fuzzy mentions, the physical
  ledger accepted, bare-app coordination kept, exact literals kept).
* Wake race: `tests/test_response_chain_identity.py` covers the old behaviour
  reproduced, the owner command kept, and real stale causes still contesting.
* Base reproductions:
  * the old grounding accepted `Document`;
  * the old transcript ledger was `[open_app notepad, open_app "type hello world"]`;
  * the unmarked acknowledgement contests the conversation.
* Full suite: 5,473 passed, 16 skipped.

## Short physical acceptance

1. Run the launcher with `-PaidHandsQualification -PaidHandsCases g07,g08,g09
   -ThenVoice`. It runs the three targeted cases, stops before voice if
   planning is blocked, and then starts voice.
2. Say these (Notepad closed first):
   1. "Jarvis" and immediately "Open Notepad and then type Hello World." with no
      pause. Expected: it executes, and is not discarded.
   2. "Jarvis", wait for "Yes?", then "Type Good Morning in Notepad." Expected:
      typed and verified.
   3. "Notepad mein namaste likho." Expected: typed and verified.
   4. "Select all and delete the text in Notepad." Expected: done, reported as
      unconfirmed unless read back.
   5. "Open Calculator and Notepad." Expected: both open, in any order.
3. Press Ctrl+C. Pass when, in the log:
   * no `Response ownership contested` and no discarded command;
   * `Hands requirement ledger accepted` with no `contradicts_transcript`;
   * no `element_not_found` on a type name;
   * the command in step 2.1 has at most 2 `Hands planning latency` lines;
   * text typed exactly once.
