# Release 4 plan attribute retrieval implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task. Preserve the uncommitted patch for independent review.

**Goal:** Identify an authorized current plan through confirmed structured destination evidence independently of its display label.

**Architecture:** Derive registered identity features at read time; destination identifies a plan, vehicle only qualifies an already named identity. Resolve label and attribute conflicts across canonical records before release. Keep mutation matching and pronoun resolution unchanged.

**Tech Stack:** Existing Python, pytest/asyncio and SQLite test fixtures.

**Spec:** Owner-approved D15 proposal and implementation requirements in this chat (2026-12-06). D14 is excluded.

## Global constraints

- Base b17d8a0c1019b80db02e042a7edcbb2c7883c686; isolated worktree only.
- No main/Release 5 changes, live database, provider calls, migrations, persisted aliases, push, merge or deployment.
- Whole words, original question grounding, scope/authority/currentness/paging checks remain intact.
- Shared vehicles never identify a plan; unresolved and tentative values never become decided identities.

## Review focus

- Exact label conflicting with another record's confirmed destination must clarify.
- Vehicle-only references must not select a trip even if only one trip uses it.
- Options, old values and unknown slot fields must not become search features.
- Corrections/forget invalidate cached release and page tokens, including unselected records becoming matches.
- Historical mutation-target and pronoun matching must not inherit broader read matching.

## Task 1: Regressions and read-time identity correction

Files: new `tests/learning/test_plan_attribute_retrieval.py`; production `src/jarvis/memory/personal_context_projection.py`.

- [x] Establish baseline with existing projection/session tests.
- [x] Add RED tests for recorded D15, arbitrary labels/destinations, exact/partial label conflicts, common vehicles, malformed/tentative/options, normalization and scoped mixed results.
- [x] Execute tests and retain actual failure evidence before production edits.
- [x] Add private registered feature derivation and conflict-aware plan matching, preserving exact names and legacy reference/mutation paths.
- [x] Run targeted tests GREEN.

## Task 2: Lifecycle, authority and paging verification

Files: new regression module; existing session helpers and fixtures unchanged.

- [x] Add real temporary-database tests for recorded D15 slot values, correction, forgetting, duplicate attributes, grant revocation, suppression, and pagination/currentness.
- [x] Run targeted and applicable offline suites with sockets blocked, isolated machine profile and credentials removed.
- [x] Review other structured categories and record findings without changing their matching rules.
- [x] Run Ruff, formatting and diff checks; inspect final diff.
- [x] Prepare exact patch and evidence for independent review; do not commit/push/merge.

## Execution record

- Native managed worktree created at the exact Release 4 base; original checkout left unchanged.
- Ruling: destination is the registered plan identity attribute; vehicle is a qualifier only. An attribute qualifies only a non-generic label/alias or destination from that same plan. This prevents shared possessions from becoming trip identities.
- Ruling: no new plan status interpretation; only current canonical snapshots participate, and released status/certainty remain authoritative. Structured features require confirmed plan and slot certainty, with no options. Historical labels remain usable as names, never evidence of a current destination decision.
- Baseline: 30 existing projection/session tests passed before product changes.
- RED: initial new matrix had 16 expected missing-feature failures and 20 passing guards (4.36s). An initial setup error was corrected before implementation; it is not counted as feature-failure evidence.
- Ruling: category suppression stops future learning and invalidates in-flight release; it does not itself delete previously stored facts or ban general speech. The regression exercises its existing currentness boundary rather than inventing a stronger read prohibition.
- Independent review found two P2 defects: exact names with no recognized word tokens lost their matches; the legacy reverse name-subset rule could ignore a conflicting vehicle qualifier. Ten review regressions failed before the correction. Both findings were repaired in one pass.
- Ruling: plan references must account for every discriminating query word through a name or registered confirmed features. Unlike other categories, a shorter name no longer ignores arbitrary extra words. Exact names (including single letters/punctuation), current name/alias subsets and the separate pronoun path remain supported. This deliberately returns a miss for unregistered descriptive qualifiers rather than guessing their meaning.
- Final focused result after review: 96 passed (52 new cases plus existing projection/session and D11/D15 regressions), 5.16s. Repository Ruff, scoped formatting and diff checks passed.
- The first broad attempt failed collection because the isolated runner omitted the repository root from its import path. The runner was corrected; no product change was needed. A subsequent intermediate broad run was interrupted to apply the review fixes and is not counted as a completed result. The final applicable suite is recorded separately.
- The first completed broad run found one legacy clarification regression: two saved names wholly inside a longer plan quote returned a miss. The existing test failed (2,079 others passed, nine skipped). The correction preserves clarification for multiple incomplete names without ever selecting an incomplete match. The original regression and all review cases then passed in the 96-case focused run; the applicable suite was rerun on that correction.
- Final applicable offline result: **2,080 passed, nine skipped, four Google Python-version dependency warnings**, exit 0, in 205.61s. Covers all `tests/learning` plus personal-context runtime/relevance/production, personal time, memory query/plan/interpreters/coordinator, retrieval/constraints, lifecycle, service and service authority. Output: `.superpowers/verification/applicable-offline-final-rerun.txt`; exit marker: adjacent `.exit` file. External sockets/DNS were blocked, provider credentials removed, machine configuration isolated and `GIT_CONFIG_COUNT=0`.
- Final patch export: `.superpowers/verification/release4-plan-attribute-retrieval.patch` includes production, new tests and this plan. Read-only forward applicability against the unchanged Release 4 checkout and reverse applicability against this worktree are checked separately. No index changes or commit were made.

## Other structured categories (review only)

The shared `_name_words` function remains label/alias-only for all other scopes.
Offline projection probes confirmed `no_named_match` for an event labelled
`visit` with location Kyoto queried as Kyoto, a personal fact labelled
`employment` whose value mentions Acme queried as Acme, and a vehicle labelled
`car` with details `diesel sedan` queried as diesel. These are the same structural
limitation, not proof that every detail is a safe identity. No other category has
received broader lookup behavior. They need separate identity-versus-qualifier
decisions; scalar preferences also intentionally prohibit target quotes.

## Limits and security assessment

- Registered features are destination (identity) and vehicle (qualifier).
  Schedule, companions, accommodation, arbitrary details and provenance are not
  searched; no extra model call or natural-language/fuzzy parser is introduced.
- Only active canonical rows with confirmed plan and slot certainty and empty
  option lists provide structured features. Old/superseded rows, options and
  rejected free-text values do not supply features. Cancelled/completed plans
  retain their released status; finding a named plan does not promote it to an
  upcoming decision. Existing display names remain names, not evidence of a
  destination, vehicle or outcome.
- Matching sees only the already authorized requested scope. Exact-label and
  structured matches are unioned by assertion ID before releasing one plan;
  multiple current plans require clarification. No unrestricted fallback exists.
- Mutation matching (`learning_catalog_page.unique_reference`) and reference
  resolution (`_referent`) are unchanged; tests pin their isolation. Scope
  signatures already include complete current records and provenance, so an
  attribute correction or another record becoming a match invalidates cached
  release and page tokens without a signature/schema change.
- Offline fixtures and recorded-state/request replay do not qualify Gemini
  answer quality, extraction reliability, or physical voice acceptance. D14 is
  untouched. No provider calls, installation, merge or push were performed.


## Subsequent approved scope

The D14-untouched statement above describes the original D15-only checkpoint.
The subsequently approved A/B/C implementation, including temporal grounding,
is documented in `2026-12-06-personal-memory-architecture.md`. The D15 tests and
implementation are retained within that consolidated uncommitted patch.
