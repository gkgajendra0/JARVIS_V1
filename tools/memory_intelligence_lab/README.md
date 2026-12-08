# Memory Intelligence Lab

M1 isolated development. See [the V2 charter](../../docs/MEMORY_INTELLIGENCE_V2.md). No production memory database, profile, voice runtime, paid routing or held-out cases are used.

## Inputs and protocol

- `screening_cases.json`: twelve fictional development scenarios (fourteen answer steps), exact fixed clocks, English source history, compact oracle context and relevant/noisy history views; Hindi and Hinglish question paraphrases test cross-language recall, not full multilingual learning.
- `screening_rubric.json`: independent manual grading requirements. It is not sent to the answer model. Learning and authorization/release requirements remain untested by this static answer lab.
- `lab.py`: deterministic projection, validation, schedule, exact clean source guard, bounded free credential provider calls and append-only attempt log. Only clock, active session, question and selected context are transmitted. No tool loop or evidence-claim reference arrays; the existing SDK adapter returns a single answer field in JSON. This is not the same schema or native voice path as the old controlled harness.
- `test_lab.py`: offline standard-library unittest cases, no provider access.

Default first screen: D19/D25/D28/D30, five steps × three context variants × three independent fresh trials, **45 maximum calls**. Fixed model `gemini-3.5-flash-lite`, 2048 output-token limit, 6 seconds between calls, 90 second timeout, provider retries disabled, no automatic retry or fallback. A failed provider call ends the batch and retains attempted/missing states. Provider sampling defaults are held unchanged across variants; the adapter exposes configured model name and usage, not a verified backend revision. A Free credential is selected explicitly; the owner must ensure it belongs to a non-billed Free project before running. No Paid credential is selected. No real run without local preflight and explicit approval.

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

Review/missing/error is not PASS; learning and release checks are explicitly untested. The summary reports raw counts per variant and per-job usage/latency. Compare matched variants at the same language; default English screen has no language variation between repetitions. Expand in separately approved batches with --case, --variant and --language only after review; a full twelve-case panel is 126 calls per language, so exceeds a single batch limit. Do not retry incorrect answers to manufacture a pass.

## Completion boundary

M1 source prepared, exact Windows pinned lint/format and offline preflight pending. M2 actual-model evidence is pending. No inference or production integration performed.
