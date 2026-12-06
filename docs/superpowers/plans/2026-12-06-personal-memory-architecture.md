# Bounded personal memory architecture implementation plan

> **For agentic workers:** Use superpowers:executing-plans; implement A, B and C sequentially with RED/GREEN evidence and an applicable offline suite after each. Preserve the uncommitted patch for review.

**Goal:** Separate identity, relevance and listing, then share request-time grounding across evidence and answer generation.

**Architecture:** Keep canonical storage, authorized snapshots and the existing release ledger. Introduce backwards-compatible purpose metadata, bounded lexical ranking over eligible snapshot records, and one immutable temporal context per request. Retain D15 identity rules and mutation/pronoun isolation.

**Tech Stack:** Existing Python, SQLite/FTS5, pytest and LiveKit/Gemini adapter contracts. No new dependency.

**Spec:** Approved architecture decision report and bounded A/B/C implementation requirements in this chat, 2026-12-06.

## Constraints and review focus

- Exact base b17d8a0c; existing isolated worktree only. No main/Release 5/live database changes, migration, provider calls, downloads, commits, push or deployment.
- Frozen acceptance/amendments and sealed held-out data stay unchanged. Earlier acceptance failures remain failures until their requirements are verified.
- Restrict before ranking; similarity cannot establish identity or authorize mutation.
- Purpose, query and clock remain bound through paging/replay/currentness; relevance must not imply exhaustive absence.
- Dates preserve source anchor, precision, absolute year and inference basis; real-clock and simulated-clock drift must be testable.
- Verify model-facing serialization and supported blocking function results, not an assumed chat-context synchronization capability.

## Stage A — Retrieval contract

Files: projection/request model, question tool schema, project answer wire schema, session result metadata, new generalized regression module.

- [x] Add failing tests for identify/relevant/list, compatibility defaults, invalid combinations, scope conflicts, model-facing schemas and replay binding.
- [x] Implement explicit purposes with deterministic metadata; keep relevant unavailable until B rather than releasing an unranked category.
- [x] Preserve D15 exact/attribute identity and all old tests; run focused and applicable offline suites.

## Stage B — Lexical relevance

Files: small read-time search feature/lexical helper, projection, session query binding, instructions and new relevance regressions.

- [x] Add RED cases for unfamiliar descriptors, multilingual tokens, corrected/forgotten data, permission/scope/sensitivity boundaries, ranking order and bounded coverage.
- [x] Reuse safe FTS tokenization and SQLite FTS5 over only the already authorized current snapshot's derived descriptors; do not query a broader index then filter.
- [x] Return relevance evidence as ranked subsets with unresolved identity. Lists retain full paging semantics. Dense remains disabled with an explicit capability label.
- [x] Run focused and applicable offline suites; measure representative local ranking overhead without model calls.

## Stage C — Shared request clock

Files: immutable request-clock helper, temporal presentation, personal session, acceptance driver, agent/provider/voice result boundaries and temporal graders/tests.

- [x] Add RED tests for frozen vs wall clock, year boundaries, precision/inference, per-request replay, multilingual temporal grading and actual model-facing instructions/tool payloads.
- [x] Bind one clock to the request; use it for projection and answer context. Include canonical absolute temporal wording without dropping raw evidence or uncertainty.
- [x] Deliver current request context through supported blocking tools and text provider payloads; initial voice instructions get calendar context, refreshed memory tool results carry the request clock. Do not claim arbitrary mid-session context synchronization.
- [x] Strengthen temporal grading without changing frozen requirements; unsupported wording stays REVIEW, recognized contradictions fail.
- [x] Run focused and applicable offline suites, independent review, lint/diff checks and export exact patch with performance/limitations.

## Execution evidence

- A: baseline RED replay 6 failed / 8 passed; page-MAC RED 1 failed / 14 passed. Targeted GREEN 146 passed / 1 skipped. Applicable offline suite 2,095 passed / 9 skipped (203.22 s).
- B: RED 9 failed / 3 passed; index-key regression RED 1 failed. Targeted GREEN 80 passed. Applicable offline suite 2,108 passed / 9 skipped (204.04 s).
- C: initial RED 13 failed; additional boundary, transport, precision and review failures reproduced before their corrections. Final targeted GREEN 82 passed. Final applicable suite: **2,212 passed / 9 skipped / 4 dependency warnings, exit 0, 203.09 s**, retained in `.superpowers/verification/stage-c-final-offline.txt`. The empty-archive first-turn assertion was updated to allow only public clock fields while retaining saved-once/audible/no-repair checks; the 29-test native subset passed.
- Independent review found identity metadata, asynchronous clock binding, empty-preload delivery and grader event-binding defects. Regression tests reproduce them; all reported Important findings were resolved and independently rechecked.
- Lexical ranking benchmark: 50 samples after 5 warmups, synthetic authorized descriptors, 100 / 500 / 2,000 records: median 1.23 / 4.61 / 17.77 ms; p95 1.33 / 4.96 / 19.07 ms. Ranking only, not consent, database or provider latency.
- No provider-backed acceptance was run. Frozen original acceptance/amendment/held-out files are unchanged; past failed requirements remain unqualified. The older D15-only 2,080-test result is historical, not the A/B/C qualification.
- Native fast-path calendar reuse is allowed only while local date and UTC offset match the delivered preload; a boundary requires fresh blocking preparation. Installed SDK user/model serialization is tested offline. This is calendar grounding, not a guarantee of the current wall-clock time or model interpretation.


## Bounded independent-review correction — relevance selection

The approved follow-up keeps the same three purposes. A category noun is not
lexical evidence that a particular record is descriptively relevant. The
read-time search descriptor now removes whole-word entries from the existing
per-scope `CATEGORY_HEAD_NOUNS` vocabulary using basic NFKC/case normalization.
The authorized snapshot supplies canonical scopes, including registered text
corrections. The FTS query grammar and canonical storage are unchanged.

Advice that needs available possessions requests an explicit `list` inventory
of applicable registered scopes, rather than requiring item descriptors to
contain the question's category words. Native, controlled-text and project
answer instructions and tool descriptions now make this distinction explicit.
A relevant miss never silently widens into a list; inventory does not establish
suitability or current ownership without the returned status evidence.

- RED: 14 failed / 4 passed in the original-question and generalized category
  matrix before production edits. A separate token-semantics guard failed when
  an overly broad normalizer rewrote number words; basic Unicode normalization
  removes that unnecessary rewrite and its cost.
- Targeted GREEN: **135 passed**, including all 20 new category-selection
  scenarios plus the retained relevance, identity and provider-contract tests.
- Final exact-delta independent review: no unresolved Critical or Important
  issue. No new subsystem, category vocabulary, provider call or schema change.
- Final offline evidence: **2,232 passed / 9 skipped / 4 dependency warnings, exit 0, 227.06 s** in `.superpowers/verification/relevance-categories-final-offline.txt`.
- Updated ranking-only benchmark (50 samples after 5 warmups): median
  2.00 / 8.22 / 32.15 ms and p95 2.69 / 10.91 / 39.17 ms for
  100 / 500 / 2,000 short synthetic descriptors. No consent/database/provider
  latency or model-quality claim is inferred from this local benchmark.
- Original acceptance criteria, amendments and held-out data remain unchanged;
  provider-backed purpose choice and answer quality remain unqualified.
