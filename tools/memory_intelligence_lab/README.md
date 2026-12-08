# Memory Intelligence Lab — initial diagnostic fixtures

Status: M1 started; fixture inputs and separate rubric only. No runner, real provider calls, model scores, or production integration yet.

The first screen isolates four observed failures (D19, D25, D28, D30). See [the V2 charter](../../docs/MEMORY_INTELLIGENCE_V2.md) for the full planned 12-case panel, experiments, and acceptance gates.

- `screening_cases.json`: synthetic source corpus, exact diagnostic questions, fixed clocks, oracle packets and history views. For list cases the oracle/history views expose only the recorded released subset (16/45 and 32/40); full corpus is setup data for later retrieval experiments, never direct answer input. List source text is reconstructed from fictional seed labels, not copied from original archive bytes.
- `screening_rubric.json`: evaluation-only expectations, independent of input. Do not pass the rubric, full fixture, or future/current expected mutation to the answer model. Separate actual learning/release/answer outcomes; oracle experiments cannot establish storage or permit behavior.
- D28 choice step deliberately uses the observed missed-question history and pre-choice state, not an oracle containing the desired post-choice result. D30 includes separate relevant and noisy historical views; the new session has no active question. Historical source passages are not current state.

Before calls, implement a runner with explicit variant/step projection, fixture validation, immutable prompt and input hashes, free-only client, bounded pacing/retry, and complete per-attempt logs. First compare the same answer task using oracle versus source history; make noisy-history experiments explicit, not silent fallbacks. Add the other eight development scenarios and paraphrases before declaring M1 complete. Freeze the full manifest and rubric before collecting scores. Reuse the approved provider path and do not send private user data, credentials or the sealed held-out. Use a separate integration experiment for mutation/clarification and actual authorization. Never treat a manual expected-answer rubric or keyword match as a verified semantic grade.

Initial structural validation at authoring checked case IDs, matching rubric IDs, 45/40 source counts, 16/32 visible counts, unique record IDs, D19 distractor count and D28/D30 pre-answer state. This is not Python runner or actual-model validation.
