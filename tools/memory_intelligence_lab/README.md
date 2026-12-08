# Memory Intelligence Lab

> **PAUSED — owner decision, 9 December 2026.** Read [the pause and preservation record](../../docs/MEMORY_INTELLIGENCE_PAUSE_2026-12-09.md). This material is historical and non-executable while paused. Do not resume any implementation, experiment, test, CI, provider call or old continuation instruction unless the owner explicitly reopens the memory workstream. No completion or promotion is implied.

M1 isolated development. See [the V2 charter](../../docs/MEMORY_INTELLIGENCE_V2.md). No production memory database, profile, voice runtime, paid routing or held-out cases are used.

## Inputs and protocol

- `screening_cases.json`: twelve fictional development scenarios (fourteen answer steps), exact fixed clocks, English source history, compact oracle context and relevant/noisy history views; Hindi and Hinglish question paraphrases test cross-language recall, not full multilingual learning.
- `screening_rubric.json`: independent manual grading requirements. It is not sent to the answer model. Learning and authorization/release requirements remain untested by this static answer lab.
- `lab.py`: deterministic projection, validation, schedule, exact clean source guard, bounded free credential provider calls and append-only attempt log. Only clock, active session, question and selected context are transmitted. No tool loop or evidence-claim reference arrays; the existing SDK adapter returns a single answer field in JSON. This is not the same schema or native voice path as the old controlled harness.
- `test_lab.py`: offline standard-library unittest cases, no provider access.

Default first screen: D19/D25/D28/D30, five steps × three context variants × three independent fresh trials, **45 logical jobs; at most 45 new API attempts per authorized invocation**. Fixed model `gemini-3.5-flash-lite`, 2048 output-token limit, 6 seconds between calls, 90 second job deadline, SDK retries disabled, existing JARVIS transient-only bounded retry policy, no fallback. At most three attempts per job, including prior attempts, with at least six seconds between calls. Nontransient failures and exhausted retry/attempt budgets end the batch. All attempts and missing states are retained. Provider sampling defaults are held unchanged across variants; the adapter exposes configured model name and usage, not a verified backend revision. A Free credential is selected explicitly; the owner must ensure it belongs to a non-billed Free project before running. No Paid credential is selected. No real run without local preflight and explicit approval.

List histories are reconstructed from synthetic seed labels; their visible subsets mirror observed D19/D25 coverage (16/45, 32/40). D28 uses the missed-question antecedent and pre-choice state. D30 tests the new session without a valid open question. D6-A2 uses a supplied delivered question as the fixed antecedent; generated trial replies do not become history. These are controlled answer diagnostics, not end-to-end dialogue, learning, permissions, or actual retrieval tests.

## Commands (from exact isolated worktree)

Use the existing Python environment. No new dependency installation. For offline checks:

```powershell
& $python -m unittest discover -s tools/memory_intelligence_lab -p test_lab.py -v
& $python tools/memory_intelligence_lab/lab.py preflight
```

Use pinned Ruff on the lab files and verify clean exact source before live execution. If formatting corrections are needed, review and record their exact commit before use. Do not start the installed app from R4.

For an approved Free-only screen, set PYTHONPATH to the isolated worktree's src so the existing provider adapter is imported from that exact source; use a new output directory outside that worktree. The runner expects the existing Free credential environment configuration, not a key pasted into the terminal or chat.

```powershell
& $python tools/memory_intelligence_lab/lab.py run-free --expected-commit $head --out $output
```

The runner writes plan.json (all projected inputs and hashes), events.jsonl (started and final attempts, natural response, answer hash, configured model from the plan, observed usage and latency), review.json (answer-bound manual grading template), and run-error.json if setup/cleanup fails. Missing usage is unknown, not zero. All evidence is fictional; never upload credentials, environment dumps or unrelated logs.

Review each answered step independently against the rubric and actual input; write pass/fail/review and specific evidence into review.json. Then:

```powershell
& $python tools/memory_intelligence_lab/lab.py grade --out $output
```

A single approved legacy checkpoint can be continued with `--resume-from $priorRun`: the exact inspected plan, events and review bytes are hash-checked and copied unchanged into the new output. Existing answered jobs are skipped. Previous transport failures and every new attempt remain in events.jsonl; the grader uses only the final attempt per logical job and reports attempt counts. Further checkpoint continuation is not yet implemented. Review/missing/error is not PASS; learning and release checks are explicitly untested. The summary reports raw counts per variant and per-job usage/latency. Compare matched variants at the same language; default English screen has no language variation between repetitions. Expand in separately approved batches with --case, --variant and --language only after review; a full twelve-case panel is 126 calls per language, so exceeds a single batch limit. Do not retry incorrect answers to manufacture a pass.

## Completion boundary

M1 passed exact Windows offline verification at 5e2bc97f. M2 returned one answer and encountered intermittent provider errors; this continuation repair needs its own offline verification before live calls. No inference or production integration performed.

## Focused M2 diagnostics after the first six responses

The original screen remains frozen and incomplete. Do not repeat its six answered jobs.
Two separately named diagnostics are available through `--experiment`:

- `coverage-v2`: six matched D19/D25 trial-1 inputs, all three variants, one revised general coverage instruction only, at most nine API attempts. Compare against the original six responses; do not replace their grades. A single paired draw is screening, not qualification.
- `decision-oracle`: original prompt, D28-first/D28-choice/D30 oracle packets, three independent trials per step (nine jobs, at most twelve attempts). The previous timeout is retained separately. This diagnoses model interpretation only, not delivery, learning or lifecycle.

Preflight and run-free accept the same fixed experiment name. No custom case/variant/language or resume is allowed with these experiments. Each has a separate output directory, actual prompt hash, original rubric and fixed attempt budget; grade verifies the named experiment. Complete and review the first diagnostic before interpreting results. No inference without owner approval.

## Session boundary diagnostic

`--experiment session-boundary` holds the original model, fixture inputs and
rubric fixed. Only the general ambiguity instruction changes. It uses five
oracle steps, three trials each, 15 logical jobs and at most 18 API attempts.
The first two steps of every trial compare the identical ambiguous user text:
D30 (no live antecedent) and D6-A2-confirm (a delivered active question).
D28 explicit choice, PROJECT explicit cross-session recall, and D28's fresh
unresolved alternatives serve as positive controls. Keep all original results.
This is a single follow-up instruction experiment, not qualification or a
production change. If the boundary still fails, stop prompt-only tuning and
evaluate a bounded application-managed clarification path.

## Application-managed response boundary (offline prototype)

`response_boundary.py` separates semantic proposals from runtime-owned question
eligibility. It is an isolated lab module, not a replacement board, memory writer
or native voice implementation. `snapshot_from_board` targets the preserved
coordinator's newer clarification receipts, not R4's dispatch-only board. Only
the application may supply the binding, receipt snapshot and current offered
notes. The caller must obtain live authority/currentness and actual dispatch/
delivery state and prevent replay; this pure router does not establish them.
The English rendering helper is only for lab checks. Ordinary and explicit
requests delegate; the accuracy of that semantic routing is still unmeasured.

Run all lab offline tests with the existing Python environment:

```powershell
& $python -m unittest discover -s tools/memory_intelligence_lab -p 'test_*.py' -v
```

No API call is needed to test this module. The interrupted session-boundary
experiment is preserved; do not rerun the failed prompt arm.

## Real board/admission probe

`board_integration.py` is deliberately excluded from regular R4 discovery.
Run it with PYTHONPATH pointing only to the clean preserved coordinator
`f85fdf88a83280f8960e5f9cfa1610650bac9b16` worktree's src, using the existing
Python environment. It calls real ConversationSession, ClarificationBoard
and PersonalLearningRuntime.observe_turn; the authority/service and _route
are mocked to capture the admission source without queueing, writing or
dispatching inference. It does not claim authorization, voice delivery or
write qualification.

```powershell
& $python -m unittest discover -s tools/memory_intelligence_lab -p board_integration.py -v
```

The probe tests 11 lifecycle cases, including dispatch versus completed
question attribution, intervening turns, new sessions, expired source
evidence, replacement identity, new speech activity and fresh offered notes.
The pre-reply adapter refuses obsolete owner turns and narrows eligibility
without granting new receipts. It does not handle production post-reply
follow-ups or ensure exactly-once delivery by itself; reuse the actual
follow-up owner and protected delivery gates during later integration.

## Semantic-intent diagnostic

`semantic_probe.py` uses the same Free-only provider client and bounded retry
runner, with a closed label schema instead of natural prose. The classifier
receives the latest utterance, bounded same-session turns and only eligible
delivered/fresh alternatives; no historical question identities, case IDs,
expected actions or grader are supplied. The application attaches a single
eligible ID, never a model-selected ID. Eight fictional scenarios in English,
Hindi and Hinglish (24 jobs, maximum 30 API attempts) measure exact label and
application route separately. Preceding turns are English. Snapshots are
controlled fixtures, not live admission or storage evidence. Explicit requests
and choices delegate; their eventual answer and writes are not graded here.

Use `semantic_probe.py preflight` offline, then `run-free --expected-commit
<exact SHA> --out <new directory>` only with the owner's Free-only approval.
Grade is deterministic against the fixed separate expected labels/actions;
provider completion is not correctness. Retain partial evidence and do not
rerun successful labels. No production voice or storage is invoked.

## Compact structured-list retrieval experiment

`list_packet.py` consumes only the existing signed-token list reads. The
single-scope collector is lab-only: no model request, new permit, or actual
provider/voice delivery. It preserves released facts and counts omitted
details separately; never use it for a relevance or mixed/named request.
`packet_integration.py` is a separate pytest probe, not a unittest file.
Run with the exact preserved coordinator src and tests/learning on
PYTHONPATH; reuse its fictional SQLite fixture and existing scope/query
helpers. Collect output with `-s` for D19/D25 coverage, raw payload sizes and
local query time. This does not measure token usage or first-audio latency.
No actual owner database or real OPA is exercised. Do not promote this
prototype without the existing protected release path and qualification.

## Named evidence representation probe

`provenance_integration.py` uses the same preserved reference fixture and
pytest invocation as packet_integration.py. It prints fictional matched
structured, linked-source and combined packets for named D13/D15/D16-style
questions. It also verifies stale/forgotten/ambiguous reads cannot produce
new packets. Direct canonical seeds isolate retrieval from learning. This
only compares already authorized minimal excerpts, not full archive
search. Save the console results for independent assessment. No inference.
