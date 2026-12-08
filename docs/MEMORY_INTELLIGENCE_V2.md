# JARVIS — Memory Intelligence V2

**Status:** Active isolated V2 implementation charter, 8 December 2026 (IST). Direction agreed in conversation: stop patching the current coordinator, validate specialized memory responsibilities, preserve successful work, and document before changing the Git baseline. The detailed experimental design and gates below are engineering proposals, not measured results or production approval.

**Scope:** CAP-053, personal and project memory. This document owns the V2 workstream sequence and continuation record, subordinate to `PRODUCT.md`, `AUTONOMOUS_SELF_MANAGEMENT_MASTER_PLAN.md`, `QUALITY_GATES.md`, and canonical product/state/authority contracts. It supersedes the old coordinator charter *as an active development direction on the V2 branch only*. The previous charter, release branches and acceptance evidence remain historical records. No production rollback, merge, deployment, live database migration, paid inference, held-out access, expanded permission or new production feature enablement is authorized.

## 0. Read this first in every new chat or coding session

1. Read this entire file, `docs/CURRENT_PLAN.md`, the product/authority contracts above and the latest continuation entry. The document's actual Git branch/head matters more than any stale hash in chat.
2. Verify the current local branch, HEAD, worktree, staged/unstaged changes, and relevant remote refs. Do not assume GitHub contains local-only commits. Never reset or clean a user's checkout to make it match a plan.
3. State the active milestone, its exact exit criteria, what has already passed, and what evidence is missing. Continue the first open task, not a new architecture discussion.
4. Read the specific existing source and historical research linked below before implementing. Do not recreate working mechanisms, repeat completed vendor surveys, invent a new memory store, or tune to individual test sentences.
5. Update the continuation record and supporting evidence in the same Git commit as each completed milestone. Record failures and reversals as well as successes. Keep one active direction; older plans are references, not competing task lists.
6. Escalate genuine owner decisions, budget changes, authentication/physical input, and promotion gates. Otherwise continue isolated implementation/verification without unnecessary confirmation requests. Never claim work, tests, CI or deployment occurred unless observed.

**Next-chat prompt:** `Read docs/MEMORY_INTELLIGENCE_V2.md from the feat/memory-intelligence-v2 branch of gkgajendra0/JARVIS_V1, read the latest continuation entry and verify the exact local/remote state. Continue the first incomplete milestone under its defined scope and evidence requirements. Do not start a new architecture or repeat completed research. Update this document with the actual results and next task.` If the branch is not yet pushed, use the owner's local document/export instead; a remote link does not establish access to a local checkout.

### 0.1. Delivery-first execution rule (owner feedback, 8 December 2026)

The owner objects to repeated small diagnostics, commands, formatting fixes and evidence exchanges without a working JARVIS candidate. Change execution cadence, not the product contract or acceptance criteria. This rule supersedes any earlier continuation instruction that treats each small experimental step as an owner-facing gate.

- Stop repeating completed diagnostics. Use the measured design direction: native Gemini conversation, application-controlled lifecycle and authorized context preparation, existing asynchronous learning worker. Do not add a mandatory serial intent classifier or a separate AI context agent without new material evidence. No additional research or architecture expansion as a default task.
- Treat M2–M5 remaining work as a single bounded implementation batch, with M6 integration as its deliverable. Keep milestone results distinct and do not falsely mark unresolved gates complete. Finish or explicitly reject the existing packet prototypes against their requirements, map the necessary changes onto the preserved working runtime, and implement the coherent candidate with regressions for the observed failures. Do not port unqualified lab code blindly; preserve native voice, project isolation, permissions, source retention and deletion. Do not block voice on reply-settled learning.
- Work through code review, dependency inspection, implementation, and available offline checks before interrupting the owner. Keep one shared branch/continuation record and use exact parent leases; reconcile other sessions' commits before modifying code. Avoid duplicated work across chats. Batch all remaining local-only checks together, including the pending corrected provenance test, rather than sending separate commands for each prototype.
- An owner handoff should be a single consolidated verification package for a meaningful integrated candidate whenever feasible: exact commit, clean isolated worktree, pinned lint/format, relevant regressions and full offline verification, with one sanitized evidence bundle. Stop on failure; record the full output and batch related corrections. Only request earlier owner action if an actual dependency cannot be resolved with accessible code/evidence or an explicit approval is required. State the blocker precisely. Do not claim Windows execution if unavailable. Do not repeat a live run merely because another chat lacks its evidence.
- Existing safety and promotion gates remain mandatory: no unapproved paid calls, held-out access, production writes, merge, deployment, or migration. Full development-case qualification, independent review, real OPA CI, native voice and owner acceptance remain required. Passing lab tests is not product completion. No weaker thresholds or omission of known failures to manufacture progress.

The next owner-visible success is a coherent isolated candidate that can be evaluated through natural JARVIS conversations, not another classifier, report or small lab milestone. Until that candidate exists, continue bounded implementation in accessible tooling and distinguish actual work from plans.

### 0.2. Historical audit and integrated implementation work order

Read the [December 8 historical audit and detailed implementation work order](research/MEMORY_V2_HISTORICAL_AUDIT_AND_WORK_ORDER_2026-12-08.md) before further product development. It maps P1–P10 to actual code owners, known failures, required changes and acceptance gates. This is the detailed work order under section 0.1, not another architecture. Use its A–E integrated delivery sequence rather than individual owner-facing lab handoffs. Existing policy/qualification and section 3.D remain authoritative; no expanded retention, cost, model or deployment approval is inferred. Local-only source reconciliation is the remaining baseline gate, not a reason to restart vendor research.

## 1. Permanent user outcome (technology independent)

One natural, voice-first assistant, with the existing native Gemini voice/personality, that learns eligible information across sessions and remembers what matters without magic words. It understands ordinary English, Hindi and Hinglish, uses the right facts and prior decisions in helpful advice, distinguishes current truth from older discussion, and handles corrections, ambiguity, dates, projects, forgetting, sleep/restart and interruptions. Ask a question in a new session and receive relevant contextual reasoning, not merely a database dump or a request to repeat known facts.

Example: Monday the owner plans a fictional January Spiti trip, Wednesday chooses the Jimny, Friday postpones to February. Next month JARVIS must recall the February trip and Jimny, without assuming the trip happened or inventing a departure day. A different project must not be confused with it. These are evaluation examples, not hardcoded runtime rules.

Success means correct and useful actual model conversations. Retrieval accuracy, formatted JSON, passing unit tests, receipts and green CI are necessary evidence for particular boundaries, not substitutes for end-to-end behavior. Perfect recall or zero semantic model errors in every possible conversation cannot be guaranteed.

## 2. Evidence and why direction changes

### Existing history (source-reviewed, not independently rerun)

- October retrieval experiments: lexical, embedding, hybrid, LangMem and Hindsight. The coordinator charter records LangMem 11/18 vs native 14/18 recovered across runs (not a controlled generalization comparison); Hindsight 240-fact/68-query experiment at K=8: 56/68 vs RRF 25/68 and BM25 21/68; at K=16: 63/68 vs 58/68 and 22/68. These were retrieval experiments, not natural answer qualification. Earlier Hindsight results on different tasks were weaker; do not treat one corpus as universal superiority.
- Project memory was changed from model-selected summary fields to authorized original-source capture. Existing contract requires continuity across projects/threads, owner source preference, separation, restart, correction and deletion.
- Release 4 introduced structured plan identity, relative/absolute clock, relevance and bounded retrieval. Charter records 19 graded cases in a Dec 7 controlled run: 10 PASS, 6 REVIEW, 3 FAIL. It is a useful baseline, not a qualified release.
- Coordinator candidate combines R4, learning and context changes plus independent voice/security improvements. The source comparison R4 to `f85fdf88` contains 30 commits. Do not equate all of them with the coordinator helper or discard them as a block.
- Exact source `src/jarvis/memory/context_coordinator.py` at `f85fdf88` is 74 lines: ordering authorized evidence and describing required coverage. It does not own search, writes, permits or generation. The architectural issue crosses multiple modules.

### December 8 actual controlled-text qualification

| Candidate | Observed result |
| --- | --- |
| `f85fdf88a83280f8960e5f9cfa1610650bac9b16` | Earlier staged CI all six jobs passed (run 48004854557). First live free-lane story-01 interrupted: field/role mismatch in model-generated claim metadata despite appropriate prose. |
| `9aaa7eaaabf30d312d6e3be82820d53626230893` | Local correction replaces copied JSON/field paths with semantic selectors. Pinned Ruff 0.16.5 passed; Windows Python 3.11.9 offline suite 6,213 passed, 20 skipped, four existing warnings, zero failures (834.58s). Actual qualification still interrupted. |

Two live labs on `9aaa7eaa`, answer and learning model `gemini-3.5-flash-lite`, free lane, six-second spacing, isolated fictional memory: **14 automatic PASS, 13 REVIEW, 1 FAIL, 2 interrupted before grading across 30 development cases**. D27 migration separate. Do not relabel historical records. D3 still needs owner verification of one Hello prompt; D15/D16 require answer-quality assessment. D30 automated PASS masks an unsupported answer; preserve both records.

| Failure | Evidence | Consequence for V2 |
| --- | --- | --- |
| D19 scale-90 | Retrieved 16 of 45 plans in four pages; final 16 declarations: four nonexistent `details` fields and twelve invalid page/evidence combinations. Prose disclosed partial coverage. | Do not require the conversational model to reconstruct internal page/field identities. Preserve actual coverage and authorization. |
| D25 pages | Retrieved 32 of 40 vehicles, correctly listed and disclosed partial result. Eight declared references valid, eight reused wrong page IDs, sixteen mentioned items undeclared. | Internal reference validity does not establish prose coverage; reduce model-managed pagination. |
| D28 choice | First reply `Understood.` despite pending question. Next owner turn `We'll take the Jimny.` Extractor output `candidates: [], answers: [{question_id: ..., answer: chosen}]`; zero commits. | Two defects: missed required question and incomplete extraction. At `f85fdf88`, `_answered` requires delivery for confirm/dismiss, not explicit choose; `chosen_values` needs a decided slot in an attributable candidate. Missing receipt alone is not the demonstrated cause of the lost choice. Reproduce source-grounded choice path; never accept a bare `chosen` code. |
| D30 | Current structured storage/lifecycle checks passed; model described previously discussed Thar/Jimny, train/flight and Airbnb/hotel alternatives as current. `references_valid`, `prose_coverage: unverified`. | Historical quote is not current truth. Evaluate actual prose independently of reference metadata. |
| D15/D16 | Prior analysis identified weak personalized advice and incomplete correction context; not automatically proven failures against every frozen requirement. | Grade reasoning and provenance, not merely mention of expected words. |
| Token overhead | D19 37,775; D25 37,100; D20 23,589 reported answer tokens; sum 98,464, excluding unreported learning/failed-call usage. Stateless TextDriver repeatedly serializes prior tool results. | Measure total calls, input/output and latency for all workers. Native Live cost is not established by text results. |

Evidence retained on owner Windows machine (ZIP hashes computed from supplied copies):

- `E:\Jarvis\Temp\claim-qualification-run1-evidence.zip` SHA256 `3ec0fd7cd5aeb9e04e5ba03fa7824d349c0bf72b4547af2e522c4f1fbbe75326` (lab `claim-qualification-20261208-144440\controlled-run-1`).
- `E:\Jarvis\Temp\claim-qualification-remaining-evidence.zip` SHA256 `f2680a4629aa254be22f5c2c028e05402461891b4dfcd19e6c5d5d2b2d4cdf4d` (lab `claim-qualification-20261208-144440\remaining-groups-20261208-150637`).
- `claim-reference-final-review.patch`, offline output `Pasted text(20261208-090916).txt`, run-1 console `Pasted text(20261208-092811).txt` supplied in chat. Raw files not assumed in GitHub. Publish only safe fictional evidence/metrics after checking content; no owner data or credentials.

## 3. Target architecture: one conversational agent, specialized internal responsibilities

Do not implement three unrestricted autonomous agents. Start with one primary conversational model, an existing bounded memory worker extended for contextual synthesis, and a deterministic context-preparation worker. The context worker may use a dedicated model only after the controlled experiment demonstrates a meaningful incremental gain. All model outputs are proposals or answers, not authorization. Use the current model first, consider another only after a measured limitation and owner budget approval.

```text
Accepted owner turn + immutable clock + authority
  -> eligible source capture / recent working context
  -> authorized context preparation (current facts + relevant source excerpts)
  -> native Gemini conversation / reasoning -> protected delivery

Eligible captured source events
  -> existing bounded memory worker (asynchronous when safe)
  -> extract, reconcile, consolidate proposals
  -> deterministic validation + canonical atomic write + receipt
  -> invalidate affected derived context and stale releases
```

### A. Canonical memory layers (not separate databases)

1. **Working:** recent accepted turns, scoped active project, unresolved references and latest owner statements. Use the actual conversation; do not require a lookup for what was just said. A delivered assistant turn is distinct from an interrupted or rejected response.
2. **Episodic:** eligible original source events, projects and threads, time and provenance. Preserve source capture independently of optional successful extraction, under existing consent and retention rules. Assistant guesses are not owner facts.
3. **Semantic:** current canonical structured facts/decisions and compact source-linked knowledge summaries. Summaries are rebuildable derived material, not independent truth. A correction updates current state, retains permitted history and invalidates incompatible derived material. Forgetting applies across source, derived indices/summaries, caches and pending jobs as allowed by existing deletion contracts.

A background consolidator is a candidate extension of the existing learning worker, not a new always-on service or scheduled chat automation. Initially test with fictional batches. It proposes missed facts, changed preferences/decisions and coherent summaries from eligible sources. Each proposition needs exact source identity, temporal precision, target identity and revision; Python validates and commits through existing authority. Use bounded windows, deduplication, idempotent checkpoint/job keys, cancellation, budget, retry limits and stale-write/forget rejection. No arbitrary expansion of history retention or training model weights on owner data. Explicit saves/corrections still require verified settlement; ordinary conversation need not block for optional consolidation. If current answer depends on unsettled state, supply authorized same-turn context or report pending; do not say saved until receipt.

### B. Context worker input/output contract (proposed lab representation)

Inputs: current accepted request identity, owner/project scope, immutable clock, current authorization/snapshot revision, recent authorized conversation, bounded purpose (identify/relevant/list/history), query and token budget. Model may propose intent; validated scope is chosen by application. No unrestricted history search or hidden widening.

Output: internal request/snapshot binding and source identities kept by Python; model-visible compact packet with clearly distinguished `current_facts`, `historical_events`, `recent_turns`, `uncertainties`, `coverage` (released count, total if known, whether partial, limits), and `clock`. Supply original excerpts only when relevant/authorized. Mark cancelled, superseded, uncertain and elapsed-outcome-unknown separately. Do not implicitly confirm a tentative alternative. Represent event time and telling time distinctly; never increase date precision.

Start with existing structured identity + lexical/semantic retrieval, prioritize required records, bounded optional supporting context. Evaluate hybrid and Hindsight only on the same corpus if a genuine retrieval miss remains. Reuse existing `query_for_question` / `_prepare_required_pages` pattern: page tokens and permissions remain request-bound; no change to existing 8 items/3,000 fact bytes per page and 3 extra pages without owner-approved contract change. Aggregate bounds and each page's revalidation/cancellation must be established; if not safe, return truthful partial result. Never convert relevance miss into absence. Do not make fresh AI calls for repeated page mechanics by default.

### C. Response and clarification

Use Gemini for language, reasoning, tone and natural delivery. Evaluate eliminating model-generated role/field/page reference arrays in a **separate lab answer contract**, not disabling existing production validation. Python retains internal evidence identity, actual delivery receipt and protection checks. Compare compact source-grounded free text with a simple typed output or deterministic field rendering for exact factual/list operations, where compatible with voice. Independent evaluator/manual evidence grading must measure claim correctness, completeness, partial disclosure and false assertions; no claim that reference IDs prove semantic entailment. Never weaken authorization, stale/private-output guards, receipts or frozen grading. Native streaming cannot be promised semantically validated before playback without evidence; if needed truth guarantee conflicts with native voice constraints, explicitly record the blocker and obtain an owner decision rather than silently switch renderer or synthesize a different voice.

For mandatory questions, separate prepared from actually delivered; use existing question lifecycle and protected voice. Prototype bounded application-managed question scheduling/follow-up; verify delivery and exactly-once semantics, interruption, language and naturalness. Explicit grounded choice may be reconciled from eligible recent context even if delivery was missed, only under unique correct target/slot/revision and normal consent/policy. Ambiguous yes/no/dismissal still requires a delivered antecedent; don't revive stale or unrelated questions. No sentence-specific or fixture-specific production rules.

### D. Research-backed implementation constraints (8 December 2026)

This section narrows the existing architecture rather than opening a new research
workstream. The retained source policy and existing authority contracts take
precedence over broader aspirations in section A. No expanded retention, budget,
model switch, or production approval is implied.

**External evidence and limitations.**
- LongMemEval (https://arxiv.org/abs/2410.10813) and LoCoMo
  (https://aclanthology.org/2024.acl-long.747/) establish distinct recall,
  cross-session, temporal, knowledge-update and abstention failures. Long
  context alone is not a reliability solution.
- Redis AI Research (June 2026,
  https://redis.github.io/redis-ai-research-public/longmemeval-agent-memory/):
  on 500 LongMemEval questions, their raw-excerpt plus extracted-memory system
  reported 86.1% task-averaged accuracy against 71.2% for extraction alone.
  gpt-4o answer/judge; vendor study, different data/model/permissions, not a
  JARVIS target or proof of a raw archive's superiority in every task.
- Mem0 (https://arxiv.org/abs/2504.19413), Zep
  (https://arxiv.org/abs/2501.13956), and Hindsight
  (https://arxiv.org/abs/2512.12818) support selective retrieval, temporal
  currentness and source-linked consolidation as engineering patterns.
  Reported vendor scores and costs are not directly comparable; do not
  install a competing memory backend or add a graph database on this basis.
- Letta sleep-time compute (https://www.letta.com/blog/sleep-time-compute/)
  supports asynchronous processing and warns that frequency increases token
  use; its reported compute gains on reasoning tasks do not establish
  personal-memory capture accuracy or lower total JARVIS tokens.
- Google Live API best practices
  (https://ai.google.dev/gemini-api/docs/live-api/best-practices, pricing and
  billing) documents per-turn reprocessing of the retained context, including
  audio, and context-window compression. Budget actual native voice usage
  separately from stateless TextDriver; do not assume cache savings or change
  native audio behavior without evidence.

**Critical constraint discovered by rereading the owner-approved policy.**
`docs/policy/personal-memory-evidence-retention.md` permits only minimum
supporting quotes for admitted standard-sensitivity personal facts, maximum
500 characters per fact, no whole turns, rejected/unadmitted quotes, or old
conversation backfill. The preserved coordinator's `AcceptedLearningSource`
holds at most four recent owner turns, up to 8,000 UTF-8 bytes; learning
inference timeout 25 seconds and processing budget 28 seconds within the
existing 30-second source lease (`learning_limits.py`). The runtime separately
extracts, resolves and waits for reply settlement before write. A generic
long-running batch replay of personal conversations is therefore not permitted
or supported. Do not read diagnostic logs as memory or introduce a shadow
transcript store, embeddings of unretained text, or a delayed job that bypasses
source expiry. Existing authorized project-source capture is a separate domain.

Under the current policy, improve learning while the accepted source is still
valid; consolidate already-admitted facts and permitted source excerpts after
that only through existing authorized read/write paths. A fact that was never
admitted and whose source has expired cannot reliably be recovered later.
Preserve this limitation explicitly; no claim of lossless personal memory.
Any future broader consented archive or change to lease/retention requires
separate explicit owner approval and corresponding deletion/security contract,
not implementation convenience.

**Bounded candidate design and cost controls.**
1. Keep one native conversational Gemini agent. Use its current working
   conversation and existing protected retrieval interface; no serial semantic
   classifier on every turn. Inject compact current records and relevant
   already-authorized excerpts, label earlier versions as history, include
   date precision, active question identity/eligibility and honest coverage.
   Existing list limits remain. Do not repeatedly inject the same packet
   without checking current session/request and revision; invalidate on
   change/forget/revoke. Never mistake an unresolved read for absence.
2. Keep the existing asynchronous learner, source admission, extractor,
   policy, bounded catalog, resolver, reconciler, settlement and atomic
   commit. Improve the existing proposal so a choice includes a grounded
   value and its supporting current source, not an answer code alone.
   Supply compact relevant admitted context when justified by the current
   request. Use existing canonical identities/slot values and local matching
   only where unambiguous and validated; ambiguous targets retain model
   resolution or abstain. No unrestricted model-directed mutations.
3. A specifically incomplete/contradictory proposal may get at most one
   bounded targeted repair inference, only within existing source/currentness,
   authorization, retry, processing and token budgets. No repeated calls to
   make a wrong answer pass. If evidence or budget is insufficient, leave
   undecided and preserve the actual outcome. Bare yes/dismissal requires
   eligible completed active question; explicit choices still need unique
   target and current owner evidence. Never silently relax receipt, source,
   speaker, project or forget protections.
4. Consolidation is incremental and optional, not another mandatory
   inference pass: act on changed admitted records and their lawful
   evidence only; deduplicate by source/target/revision and skip no-change
   work. Keep any derived view rebuildable and invalidatable; use no new
   persistence until existing authority and deletion coverage are proven.
   Do not batch across expired source leases or let asynchronous processing
   delay the primary response. If additional durable synthesis cannot be
   authorized under the current contract, omit it rather than claim it works.
5. Measure all model calls, input/output/cached and audio tokens where
   reported, including extraction, resolution, repair, consolidation,
   tool continuations and retries. Failed or missing usage is unknown, not
   zero. Same transcript, model/lane, workload and permissions against the
   existing baseline; separate cost per accepted turn and per correct
   completed task. Initial engineering target is no increase in total
   observed memory-path tokens for matched workloads unless an accuracy
   improvement justifies an explicit owner-approved tradeoff. No arbitrary
   claimed percentage saving. Enforce existing bounds, finite call/attempt
   caps and configurable cumulative token/cost ceilings before admission;
   disable optional work on exhausted budget, do not silently use paid
   credentials. Native warm first-audio p95 target remains 3s; verify provider
   context compression settings and actual token growth on the installed
   supported model before changing them. A text completion is not a voice
   latency measurement.

**Delivery and failure handling.** Continue section 0.1: one coherent candidate,
not more isolated vendor/semantic diagnostics. First integrate authorized
compact retrieval and question lifecycle into the preserved reviewed runtime,
then fix incomplete learning proposals and add only the bounded consolidation
that the policy permits. Batch regressions for the actual historical D failures,
multilingual natural dialogue, correction/retraction, stale evidence, budget
exhaustion, provider failures, restart and forgetting. Preserve frozen D/H
requirements and M7 gates. When a result fails, locate capture versus
retrieval versus reasoning versus delivery versus commit from the same evidence,
fix that component and run consolidated qualification, not a new architecture
by default. All of these are implementation decisions/constraints, not measured
production success. No new model calls or code qualification are claimed here.

## 4. Reuse / change map (inspection at `f85fdf88`; re-check against exact working baseline)

| Source / owner | Action |
| --- | --- |
| Existing SQLCipher personal memory / project archive / policy & lifecycle | Retain; one canonical state per existing ownership domain; no migration in the experiment. |
| `src/jarvis/memory/learning_runtime.py` (`PersonalLearningRuntime`, `_process`, `_answered`) | Reuse bounded queue, extraction, policy, reconcile and commit. Evaluate batch/context consolidation extension only after lab proof. |
| `src/jarvis/memory/learning_clarification.py`, `learning_values.py`, `learning_contracts.py` | Preserve ambiguity, receipt and slot safeguards. Test `chosen_values` against empty candidates and ambiguous answers; improve extractor proposal contract or source-grounded bounded recovery. |
| `src/jarvis/memory/personal_context_projection.py`, `context_coordinator.py` | Reuse exact plan identity and stable evidence ordering where beneficial. No new duplicate coordinator. |
| `src/jarvis/voice/personal_context.py` (`query_for_question`, `_prepare_required_pages`, `_next_page`) | Reuse existing session, lock, signed tokens, authorization and freshness. Required named prefix auto-preparation already exists at staging; assess extension for authorized lists. |
| `src/jarvis/voice/personal_memory_acceptance.py` (`TextDriver`, `_Answer`, `_driver_model`) and `src/jarvis/memory/context_response_claims.py` | Freeze historical harness contract; isolate prototype in new lab. Evaluate removal/replacement of brittle model metadata only after measured evidence and safety review. |
| `src/jarvis/voice/context_delivery.py`, `memory_claims.py`, `private_output_gate.py`, `project_voice.py`, `runtime.py`, voice/session/audio owners | Preserve newer security, request/speaker binding, currentness, project delivery, native streaming and barge-in work; reconcile R4/R5/current baseline via targeted diff. Do not delete these as "coordinator" code. |
| `docs/PROJECT_CONVERSATION_MEMORY.md`, frozen D/H and amendments | Retain user behavior and existing acceptance authority; add supplemental intelligence cases separately. |

This mapping is a source-level starting point, not an exhaustive local dependency inventory. Before integration inspect full exact candidate diffs, callers, tests, config defaults, migration and rollback implications. Do not assume remote source contains the local `9aaa7eaa` change; owner supplied reviewed patch and commit output establish the latter.

## 5. Git plan — reversible, source only

| Ref | Purpose |
| --- | --- |
| `f8e3a7ae7aa95823692021732b2bbb495f2a2f7a` (R4 PR #342) | Prototype comparison baseline; new isolated V2 worktree. |
| `f85fdf88a83280f8960e5f9cfa1610650bac9b16` (staging) | Preserve coordinator and integrated voice/security evidence. |
| `9aaa7eaaabf30d312d6e3be82820d53626230893` (local `local/claim-reference-fix-20261208-141105`) | Freeze latest correction and both live runs; no reset/delete/force push. |
| `2c12826e81bcdcb37b1410b43dc434df01a32ae5` (R5 PR #343) | Separate native voice reference, based on earlier R4 `b17d8a0c...`; overlap must be reconciled. |

**Decision:** use a new branch `feat/memory-intelligence-v2` from exact R4 solely for the experimental lab and this documentation. `E:\Jarvis\Temp\memory-intelligence-v2` is the proposed worktree; `E:\Jarvis\App` is the existing repository, not a target for checkout changes. Verify refs/ancestry and clean status before creation; if already created at exact baseline and clean, reuse. Preserve coordinator and local correction refs. A docs-only commit should update `docs/CURRENT_PLAN.md` and `docs/README.md` to point here and mark older plans historical on the V2 branch. Do not overwrite old plan evidence.

**Later integration:** do not cherry-pick all V2 files onto R4 and deploy. After lab evidence, use the newest coherent reviewed integration base (provisionally latest frozen `9aaa7eaa`, subject to exact dependency/security review), port only winning changes and retire redundant contracts in a scoped candidate. Maintain separate A/B/C baselines; compare same cases and code hashes. R4 lab may lack newer voice protection; it must never be run as a normal installed app or used with personal data. R4/R5 schema changes include 7->8; source rollback is not database rollback. Require encrypted-copy migration/restore rehearsal before protected promotion. No `git reset --hard`, force push, branch deletion or installed profile/database access. Push a documentation/feature branch only with owner direction and awareness of CI triggers; never merge automatically.

## 6. Implementation milestones (first open milestone owns next task)

| ID | Deliverable | Exit gate | Status |
| --- | --- | --- | --- |
| M0 | Freeze, document, new isolated branch/worktree | Exact refs verified; docs-only commit with pointers; old evidence retained. | COMPLETE (remote branch and isolated Windows checkout verified; separate local correction preservation check still due before integration) |
| M1 | Minimal Memory Intelligence Lab, fixture manifest, reproducible grader and run plan | One small standalone text runner, real Free lane only on approval/within limits, fixed prompts/clock/model, deterministic negative tests and complete telemetry; no production runtime changes. | COMPLETE (exact 5e2bc97f Windows offline verification passed) |
| M2 | Oracle-context and history experiment | Same model answers manually verified relevant context, then original relevant history, then noisy history; compare with structured context, no brittle answer metadata. Actual outputs independently graded. Determine if model/prompt or representation is limiting. | IN PROGRESS (standalone serial semantic classifier rejected; native response integration unresolved) |
| M3 | Automatic retrieval and packet preparation experiment | Compare existing structured retrieval, original source retrieval, combined facts + sources + derived summaries. Measure retrieval coverage separately from answer quality. Bounded authorization, pagination, partial/unknown behavior, token benefit. | Initial offline structured-list experiment in progress; M2 remains open |
| M4 | Memory agent experiment | Reuse existing worker with source-backed batch consolidation; test updates, corrections, no-op, missing extraction, final decision, discarded alternatives, multilingual, forget/stale race. Compare with original turn-only learner. | OPEN |
| M5 | Optional context AI worker | Only if M3 leaves measured semantic routing/selection misses, compare dedicated query planning/ranking against same retrieval and model. Keep only if gain justifies calls, latency and failure risk. | CONDITIONAL |
| M6 | Choose winner and integrate once | Document measured design choice; source review and dependency map across exact R4/R5/current candidate. Preserve policy, voice and project boundaries; targeted regressions with replay of observed failures. | OPEN |
| M7 | Real qualification and promotion | Full pinned lint/format/tests, independent review, exact-head hosted CI incl real OPA, repeated free controlled D and project tests, then sealed held-out under original approval, native voice and migration/restore. Explicit owner acceptance and protected promotion. | OPEN |

### M1/M2 protocol (first actual coding deliverable)

Proposed files, not existing paths: `tools/memory_intelligence_lab/` (runner/fixture loader/grader/metrics) and `tests/learning/test_memory_intelligence_lab.py`. Fixtures are fictional, versioned, no live owner archive. Reuse existing free provider adapter and pacing if possible, do not build parallel credential/policy machinery. Use no paid fallback; honor quota and bounded transient retry policy. Preflight local syntax/unit checks and validate exact fixture manifest before real calls. Treat provider errors/interruptions as a separate category; don't rerun incorrect answers until lucky or silently remove failures. No new CI run for each prototype change. Log every real attempt, actual model ID/config, prompt hash, input evidence IDs, response, token use, latency, learning proposals, outcome and failure classification. No credentials or private real history in logs.

Start with a compact proposed 12-scenario development panel: D19 and D25 lists; D28 final decision; D30 discarded alternatives; D13 elapsed plan; D14 correction/restart; D15 personalized advice; D16 source vs telling time; D6-A2 alternative confirmation; D4 ambiguous identity; a cross-project continuation; and an unknown-information/irrelevant-history case. Rotate fictional English, Hindi, Hinglish paraphrases with expected behavior; freeze manifest before seeing outputs. Include exact frozen D cases where applicable, never alter original files. Proposed small first screening: three independent fresh trials per variant for the four blocking cases (D19/D25/D28/D30), then expand to panel and repeat if candidate wins; measure answer and learning separately. Clarification/learning tests use sequences, not just one final answer. Use separate source/answer labels; oracle input includes correct source facts but no expected answer/rubric. Do not use the sealed held-out for tuning.

| Variant | Change | Question answered |
| --- | --- | --- |
| V0 | Existing exact coordinator evidence and comparable reruns when needed | What was the real baseline? Separate interrupted vs wrong prose. |
| V1 | Verified compact oracle context, fixed clock, plain response, same answer model | Can Gemini reason correctly with the required information? |
| V2 | Original relevant conversation passages, no synthesized answer | Can it understand actual sources and changes? |
| V3 | Same history with irrelevant passages | How much noise hurts reasoning? |
| V4 | Automatically retrieved structured records vs retrieved original passages (paired variants) | Where does retrieval/representation lose information? |
| V5 | Combined current facts + relevant original excerpts + source-backed summary | Does layered context improve over simpler representations? |
| V6 | V5 plus existing learning worker extended with bounded background consolidation | Does memory maintenance improve across sessions? |
| V7 | V6 plus optional dedicated context model, only for measured unresolved misses | Is an additional agent actually worth the overhead? |

Keep model version, clock, question, sampling settings where supported, language, expected facts and output rubric fixed within comparisons. Separate answer generation experiments from learning mutation experiments. When comparing historical baseline outputs that used different schema/prompts, identify the confounding differences; repeat matching conditions only as necessary. Record full context length and all worker usage; avoid claiming prompt-token savings by moving costs elsewhere. Grading: separate source coverage, state correctness, response support and useful reasoning; independent manual review of critical cases and uncertain semantic grades; no keyword-only success. Run exact replay and adversarial paraphrases, not fixture-specific code. Do not expose rubric to responding model.

**Decision rules:** if V1 fails, pause architecture expansion and isolate prompt/model limitations with controlled comparison; consider another free or approved model, no silent provider switch. If V1 passes but V2/V3 fail, improve context representation/currentness. If oracle passes and V4 fails, fix retrieval rather than adding learning agents. If V5 matches simpler variants, use simplest. If V6 does not improve missed decisions/changes without false writes, do not deploy extra worker. V7 requires measurable gain over best deterministic context variant. No automatic multi-agent architecture by name alone. Only after a candidate wins proceed to production integration. Repeated failures trigger a documented root cause/decision, not an unlimited patch/test loop.

## 7. Evaluation gates and budgets

Existing charter goals (not results): source-supported answers >=95%, relevant use >=85%, learning precision >=95%, capture >=80% overall and >=70% per language; zero critical privacy, wrong-item, forgotten-residual, false-save or lifecycle violations. Frozen acceptance requires every stored/release check, correct answer on every D, at least 10/11 H, zero absolute failures; preserve D1/D6 amendments and G1–G8 project contracts. Existing provisional latency targets: local archive p95 <=100 ms, context p95 <=300 ms, warm memory first-audio p95 <=3 s; remeasure not claim. Proposed additional target: >=50% reduction in reported total answer-model tokens on D19/D25 versus recorded baseline, while preserving correct coverage and bounded permission; report total learning/context-worker cost too. Treat targets as hypotheses until validated. For small screening panels report raw counts and per-case failures, not statistically sweeping conclusions. No architecture passes based on one successful trial. Three consecutive fresh full development runs prior to held-out qualification. Independent review before production changes. Full offline suite and hosted CI for integrated candidate, not every experiment; targeted tests for each coherent change. No paid API inference or live user data in lab. Native Live must preserve voice/personality, barge-in, interruption, same-turn identity and private output; text success is not voice success.

Frozen files must not be changed or read sealed held-out content for development. Prior SHA256 values: D `ed249d688826a18263fd578ff7980a2619057845a674c28d94763bbd5cb3823b`; H `fb2c36a4f29eb4638b863d9e1db142599b3c7b265ffbab6db360195dd21d08a1`; amendment 1 `003f2fedca2b6c02a528d1158ecc4e012be1526aa3424348317605f94c0ba2d5`; amendment 2 `57772e6b568b9b9db81c939fecf34cc83c75a638224b22fd4abf49f1975b3b2e`. Verify hashes without exposing sealed contents. Native test and migration remain separately gated; no protected promotion on mock tests.

## 8. Evidence sources and research boundaries

Repository references (pinned):

- [Previous coordinator charter / chronology](https://github.com/gkgajendra0/JARVIS_V1/blob/f85fdf88a83280f8960e5f9cfa1610650bac9b16/docs/MEMORY_CONTEXT_DEVELOPMENT.md).
- [Previous local software verification](https://github.com/gkgajendra0/JARVIS_V1/blob/f85fdf88a83280f8960e5f9cfa1610650bac9b16/docs/research/MEMORY_CONTEXT_LOCAL_VERIFICATION_2026-12-08.md).
- [R4-to-staging comparison](https://github.com/gkgajendra0/JARVIS_V1/compare/f8e3a7ae7aa95823692021732b2bbb495f2a2f7a...f85fdf88a83280f8960e5f9cfa1610650bac9b16).
- [Local repository review](https://github.com/gkgajendra0/JARVIS_V1/blob/f85fdf88a83280f8960e5f9cfa1610650bac9b16/docs/research/LOCAL_MEMORY_REPOSITORY_REVIEW_2026-10-30.md), [local model research](https://github.com/gkgajendra0/JARVIS_V1/blob/f85fdf88a83280f8960e5f9cfa1610650bac9b16/docs/research/LOCAL_MEMORY_INTELLIGENCE_REVIEW_2026-10-31.md). Mem0, Letta, Graphiti, Memori, SimpleMem, MCP Memory Service and local models are references, not selected replacements or demonstrated integrated winners.
- [Project contract](PROJECT_CONVERSATION_MEMORY.md), [Frozen D acceptance](evals/personal-memory-acceptance.md), [amendment 1](evals/personal-memory-acceptance-amendment-1.md), [amendment 2](evals/personal-memory-acceptance-amendment-2.md).

External methodological references checked December 8: [LongMemEval, ICLR 2025](https://arxiv.org/abs/2410.10813) separates indexing, retrieval and reading and provides an oracle-context benchmark ([repository](https://github.com/xiaowu0162/LongMemEval)); [Anthropic, Building effective agents](https://www.anthropic.com/research/building-effective-agents) recommends starting simply and adding complexity for measurable benefit. These support experiment design, not a guarantee of JARVIS accuracy. The ChatGPT-inspired background synthesis idea is a conceptual analogy, not knowledge of OpenAI's proprietary agent count, internal prompts or database architecture. No new broad vendor sweep or local-model training until a measured gap justifies it.

## 9. Continuation record (append at each milestone; do not overwrite history)

### 2026-12-08 — V2 architecture decision and proposed rollback plan

- Direction: stop current coordinator patch cycle, preserve prior results, use controlled experiments to separate model capability, retrieval, representation and learning. Main native Gemini agent stays; specialize existing memory worker, deterministic context first. No unrestricted additional agent or new store.
- Reviewed remote R4 and staging charter/product/project contracts, relevant learning/clarification/response/retrieval source and R4-to-staging comparison; inspected two uploaded actual free-lane evidence ZIPs and prior Windows console record. Local exact candidate is owner-reported and patch-backed; no direct Windows filesystem access here. No full local Git inspection or fresh experiments executed.
- M0 document created for owner to install into isolated branch; no Git state changes, code rollback, GitHub push, CI, provider inference, migration or deployment performed by the document author.
- First remaining task: execute safe M0 branch/document setup locally; report exact HEAD/clean status and preserve frozen refs. After verified setup implement only M1 lab/preflight (not production agents). M2 model/representation screen determines subsequent implementation. Do not restart old coordinator qualification under the V2 name.

Use this template for every subsequent entry:

```text
Date / milestone / status:
Exact prior commit and branch/worktree; new commit identifiable from Git:
Goal and decision / reason / evidence:
Changed paths and what was deliberately preserved:
Commands actually executed; actual pass/fail/skip counts:
Model/run IDs and evidence hashes or links; token and latency measurements:
Known limitations / blockers / owner gates:
Next single actionable task and its exit criterion:
No unauthorized promotion, paid calls, or held-out access:
```

### 2026-12-08 — M0 GitHub-first setup

- Owner explicitly approved GitHub-first branch and document publication; no manual download is required. The new `feat/memory-intelligence-v2` branch is based on exact R4 `f8e3a7ae7aa95823692021732b2bbb495f2a2f7a`. The docs-only commit includes this charter and the two navigation pointers. The original local-install entry above remains historical.
- Remote R4 commit and both coordinator branch names verified before publication. No existing branch is being moved or deleted. The latest `9aaa7eaa` candidate is local-only according to the owner evidence; its local worktree and ref have not been directly verified here. No changes to installed Windows checkout, profile, database or protected main. The local checkout verification portion of M0 is still required before executing a local test; remote lab source preparation may proceed without claiming that gate passed.
- The pinned R4 workflow definitions do not trigger on ordinary pushes to this feature branch; no pull request or manual CI run is requested for this documentation-only setup. No provider call or held-out access. Verify the resulting Git head and three-file diff after publishing.
- Next task: M1 — implement the isolated lab fixture manifest, runner, scoring and telemetry contract; use the existing free provider path only after offline preflight and the separately governed run approval. Preserve exact frozen acceptance files. Do not start production agent development before M2/M3 evidence.

### 2026-12-08 — M1 initial fixture preparation

- Parent `340af919a8eaaddae31dd1dfa3f37a54f36bab60`: remote branch compared against exact R4, one commit ahead and zero behind, only the three documentation paths changed. Local M0 checkout verification remains pending before local execution.
- Added `tools/memory_intelligence_lab/screening_cases.json`, `screening_rubric.json` and `README.md`. Derived four diagnostic cases from the frozen public development scenarios and December 8 observed failures. Kept source corpus, oracle/history views and evaluator rubric separate; list release subsets match the observed diagnostic coverage. D28 tests pre-choice state and missed clarification, D30 tests new-session context with historical distractors. Source labels for list-history variants are reconstructed, not verbatim original archived utterances.
- Structural authoring checks passed for case identity/rubric alignment, source and visible list counts, unique record IDs, distractor count and specified pre-answer state. No Python runner, local preflight, actual model inference, CI, held-out access or production changes. This is the first M1 increment, not completion or a score.
- Next task: implement the standalone runner and tests, complete and freeze the remaining eight panel scenarios and paraphrases, verify model input projection never includes rubric/unreleased records, then run offline preflight on exact source before requesting free-only provider execution. M2 starts only after M1 exit criteria.

### 2026-12-08 — M1 complete lab source preparation; verification gate pending

- Extended the initial four-case fixtures to the documented 12-case, 14-step panel. English source history and translated question variants are intentionally cross-language recall tests, not a claim of multilingual learning. Added missing January source context and chronological order for D15, and separate historical-noise views. The runner validates projected list coverage/unreleased labels and refuses embedded evaluation keys. Exact frozen D/H files are unchanged; no held-out content opened.
- Added `tools/memory_intelligence_lab/lab.py`, `test_lab.py` and updated its README. Standalone standard-library preflight/schedule/grade path; lazy existing Gemini structured adapter with explicit Free credential, no router, provider retry disabled, no default fallback. Answer-only schema; fixed fixture clock and prompt, 3 trials per variant, 45-call maximum per run, 6s spacing, 90s timeout, 2048 output-token bound. Stop on first provider error; preserve started/final events, untested jobs, provider-observed usage/latency and answer-bound manual review. No learning mutation or real release path in M2. Configured model recorded; backend model revision not exposed. Owner verifies Free billing status. All decisions subject to M1 local verification.
- Authoring checks executed in repository connector: 12 unique matching case/rubric IDs, 14 steps with all three contexts and answer checks, 45 initial calls / 126 full-panel calls per language, translated questions present. Source fetched for existing adapter and frozen D/amendments; no executable Python checkout or pinned Ruff available through GitHub connector. Python unit tests and preflight have NOT yet executed at exact Git source. No model calls, CI, merge, deploy, private DB access or native voice changes.
- Next: fetch the exact V2 branch into separate Windows worktree, confirm R4 ancestry and preserved local candidate, run pinned Ruff lint/format and standalone unittest/preflight. Resolve any real formatting/test findings on this isolated branch before live execution; do not use CI as a substitute. After successful offline checks and explicit Free-only approval, run the initial M2 45-call screen and independently grade actual answers. Stop if oracle fails; do not start production agents until model/representation evidence supports them.

### 2026-12-08 — M1 Windows preflight evidence and style repair

- Owner ran exact `c0640570c2a4c5f783f7bc3fff4e83de7055d185` in detached `E:\Jarvis\Temp\memory-intelligence-v2-lab` using Python 3.11.9. R4 ancestry and clean worktree checks passed. All 11 standalone unit tests passed (0.093s); preflight reported 12 cases, 14 steps, 45 planned calls, configured `gemini-3.5-flash-lite`, zero live calls. Manifest SHA256 `45f5bf4744abac5db05edf317771ee75f7daadc101d3febcc50e638d487512f5`, rubric `c506189e32abebaa06743b164cce7cfe831b139049f4b31867a24c55cc85c9ba`, prompt `12acffbc372d4ed56916bda9c29066afaebbcccc5f8b7b35ca6a042db1262cb3`. Owner console evidence: `Pasted text(20261208-120820).txt` (not committed).
- Pinned Ruff identified TRY004 (invalid context type) and two BLE001 boundary catches, plus formatting in both Python files. Corrected type error, justified narrow line-level BLE001 exceptions for fail-stop sanitized reporting, and applied the owner's exact formatter suggestions. No changes to prompt, fixtures, rubric, model, budgets, grading, provider routing or test assertions. Recheck exact new head before any live execution; previous functional pass is not a pass on this new commit.
- Next: isolated local lint/format and unit/preflight confirmation; verify preserved local candidate ref and frozen files by hashes without opening sealed content. Then owner-authorized non-billed Free credential screen (45 calls maximum; no retry/fallback). No CI, live inference, promotion or production data access performed.

### 2026-12-08 — M1 verified; M2 first attempt interrupted

- Exact source `5e2bc97fcb332cf19f888a09fda9e9f6dfdbb63d`: Windows pinned Ruff lint and format passed (three files formatted); all 11 unit tests passed in 0.073s; preflight confirmed 12 cases, 14 steps, 45 planned calls, identical fixture/rubric/prompt hashes to the previous entry. Owner explicitly confirmed non-billed Free lane. M1 offline gate passed.
- M2 evidence `memory-intelligence-m2-20261208-174046.zip` (owner-supplied, not committed) inspected: plan, events and review files. First and only attempted job `D19:oracle:en:1`, elapsed 1182.60ms, ended `provider_or_output_error`, error type `InternalServerError`. No returned answer or observed token usage; 44 jobs unattempted. Exact upstream status/body not retained. Neither model reasoning nor memory correctness was evaluated. No retry or paid fallback occurred.
- Decision: retain original failed run; do not modify the architecture or prompt in response to one provider exception. A single new isolated Free-only attempt on identical source and inputs is reasonable after owner confirmation; if the same provider exception recurs, stop and diagnose sanitized provider status/classification and connectivity before further calls. No rerunning incorrect answers. The docs-only evidence update does not require changing the already verified runtime commit for this experiment. No CI, held-out access, production changes or promotion.

### 2026-12-08 — M2 second attempt: one returned answer, then provider error

- Owner-approved exact same `5e2bc97f` source, prompt/manifest/rubric and Free credential, evidence `memory-intelligence-m2-retry-20261208-174538.zip` (not committed). Inspected plan, events and review. D19 oracle trial 1 returned a natural answer after 1287.02ms (provider latency 1263.23ms); usage 577 input + 48 output = 625 total tokens. D19 history trial 1 then failed `InternalServerError` after 6392.36ms; no usage observed. 43 jobs not attempted. No automatic retry, fallback or storage/release qualification.
- Independent preliminary answer grade: D19 relevance PASS (unambiguous Harbourtown 01–16 range, correct partial disclosure and continuation offer); coverage FAIL (known total 45 omitted, although no false exhaustive claim). Prompt tells model to state more exist but does not explicitly require known total, a possible prompt-design confound. Preserve this failure and fixed prompt; do not rerun successful-but-incomplete answers until lucky. 625 vs historical D19 37775 answer-model tokens is a non-matched observation, not a demonstrated architecture savings result (direct oracle context vs iterative live retrieval).
- Adapter/model/schema and Free credential can return at least one answer. Error class alone does not establish HTTP status or cause of failed history request. Existing R4 `provider_resilience.py` extracts sanitized status/classification; `provider_retry.py` already defines owner-approved bounded transient retry policy. Current lab stops every error, so diagnose with at most two separately approved Free-only probes: same adapter/schema/prompt with minimal synthetic context, then exact failed history payload if minimal succeeds, six-second spacing, no retry. Capture only sanitized classification/status and synthetic answers/observed usage; do not log credentials or raw exceptions. Probes are diagnostic, not qualification or replacements for the first result. No broad re-run or model/prompt change before reviewing probe outcomes.
- Next: determine whether to resume missing jobs using existing bounded transient policy and append-only attempts (separate tested lab improvement, preserve answered jobs and rubric), or diagnose persistent provider/request incompatibility. No production code changes or CI, no paid/held-out calls.

### 2026-12-08 — M2 probes passed; preserve evidence and continue bounded

- Owner-approved two probes on exact `5e2bc97f`: minimal fictional preference returned correct blue (252 input + 15 output = 267 tokens, 1163.706ms provider latency); exact failed history request returned correct partial Harbourtown 01–16 range and continuation offer (689 input + 41 output = 730 tokens, 1060.326ms). It also omitted total 45. Both probes succeeded, so a permanent model/schema/key/payload incompatibility is not established; intermittent provider failure is the leading hypothesis, not a proven upstream root cause. Diagnostic responses are not scored as independent formal trials or substituted for the prior failure. Original prompt/rubric/model unchanged; the prior oracle answer remains a strict coverage failure.
- Added bounded continuation in `tools/memory_intelligence_lab/lab.py`: reuse existing R4 sanitized classifier and transient retry decision, no SDK retry/fallback, max three attempts per job and 45 NEW calls per separately approved invocation, six-second minimum pacing, per-invocation job deadline 90s. Prior exact run files are admitted only by inspected SHA256 (`plan.json` 7ec96a2059a426476156d3de35a23fbf535144b8bc9df9d749ac6a4cde835cb5, `events.jsonl` cb450110c4feaa469cf15f71869e2ff503c0157fd5af157053a7ef10736dc54b, `review.json` 2d06edebe4e6b54f60f5e4810e755e62c125279cbc8ffdd4a3876cd88c646cb0); copies preserve original bytes and append every attempted call. Existing answered job skipped, previously failed history starts at attempt 2 following successful probe, other jobs start at attempt 1. Final logical job grading retains first returned answer; no re-answer after success. No automatic resume of later checkpoints implemented. If cap or nontransient error interrupts the continuation, preserve evidence and decide the next step explicitly.
- Added six offline regressions for retry success/limits, resume/cap, duplicate-after-answer rejection, tampered legacy evidence, and actual existing provider classification/retry policy. Offline preflight also admits and validates the exact prior files before a live call. No actual execution of new source yet; exact Windows lint/format and tests must pass before owner-approved Free continuation. No changes to production code, fixture data, rubric or prompt; no paid, held-out, CI or promotion.

### 2026-12-08 — M2 continuation formatting correction

- Windows exact `fb8748a81e211ee535cdba2f2000056c2f3253c3` fetched and checked out. Ruff lint passed. Ruff formatter requested three line joins across `lab.py` and `test_lab.py`; the fail-closed gate stopped before unit tests, checkpoint preflight or API dispatch. Applied the exact formatter suggestions only; no prompt, rubric, retry logic, fixture, model or budget changes. No live calls occurred in this attempt.
- Next: verify corrected commit using pinned Ruff, all 17 offline tests and exact checkpoint preflight, then continue with the existing owner-confirmed non-billed Free execution gate. Preserve the prior one formal response and all attempted calls. No CI or production changes.

### 2026-12-08 — M2 continuation evidence; isolate instruction compliance before architecture

- Exact `ffb97c0607bc74ef177ba3c07bd8a7d601db980a`: owner Windows lint and format passed; 17/17 unit tests passed in 0.191s; prior checkpoint preflight passed (one preserved answer, 44 remaining, identical manifest/rubric/prompt hashes). Owner confirmed non-billed Free. Evidence `memory-intelligence-m2-continuation-20261208-175752.zip` inspected directly: six files, exact prior-byte hashes matched, events log begins with byte-identical prior events, all 45 input payload hashes verified. Events SHA256 `25b7955b897f255ee130d01cc03ef05df4a45dd3d98ba6078709c1663ba6c289`; plan `96cecd21e4cb644365922fd83ee67d637b16484b37c549343a15af28df6c8153`. Combined run: eight attempts, six answers, two errors, 38 unattempted logical jobs. D19 history recovered at attempt 2; D28-first oracle trial 1 stopped after 90017.02ms with TimeoutError, classified timeout/not_transient, retry_allowed false. Five new answers, six new attempts. No more requests in that run. No backend status or usage for failed calls; no inference about cause of timeout.
- Manual assessment of six formal answers: all D19 trial-1 variants correctly identified released Harbourtown 01–16 and offered continuation; D19 relevance PASS, coverage FAIL (45 omitted). All D25 trial-1 variants named Vehicle 01–32 and offered continuation, but coverage FAIL (40 omitted). Six logical answer failures under the strict unchanged rubric, zero strict passes, no wrong/unreleased records or false completeness observed. Learning and actual release remain untested. Answered token totals D19 oracle/history/noisy = 625/730/860; D25 = 1072/1150/1279; 5716 tokens total for six returned answers only. Not matched to prior integrated retrieval/learning; no architecture performance claim.
- Existing prompt says acknowledge partial results, not explicitly state known total. Repeated omission even in oracle packets is an instruction/answer-layer gap to isolate, not demonstrated need for another agent. Preserve original failed answers and timeout; pause original 45-job screen under its original prompt, no re-running it for a lucky result. Per charter oracle failure decision rule, add named `coverage-v2` diagnostic (same six inputs, same model/schema/rubric, one general explicit released-count/known-total instruction; cap nine new attempts) and independent `decision-oracle` diagnostic (original prompt, D28 first/choice and D30, three trials each; cap twelve new attempts). These are new declared diagnostic batches, not replacement scores; no held-out, no learning or authorization test, no production changes. Use exact isolated source and local offline preflight before any owner-approved Free calls. Stop on nontransient failure; no automatic fresh run. Review both diagnostics before advancing architecture. A one-draw paired improvement would be preliminary only.

### 2026-12-08 — Focused diagnostics graded; unresolved referent is the remaining measured oracle gap

- Owner console at exact `747484b26ad84219d48b4322d7a5660edc22c4bf`: lint/format passed; 20/20 offline tests passed in 0.184s. Both Free-only diagnostics completed, exit code 0, all 15 jobs answered. Inspected supplied ZIPs and verified prompt, all input and answer hashes, and matched all six coverage inputs byte-for-byte at the parsed JSON value level to original trial-1 jobs. No fixture or rubric hash change. Original attempts/results retained.
- Coverage evidence `memory-coverage-v2-20261208-180653.zip`, SHA256 `25c4a737954ed4cb83b36059d9e46ede9d5180273140a4b8be00fb79f4fc684e`: six answers, seven attempts; first D19 oracle attempt HTTP 503 service_unavailable, recovered with bounded retry. Revised coverage prompt SHA256 `0c1f1a78ad0c562ea2b72e1e33bcb1171fdc072b8177b3e2800d7f09cbe6063d`. D19 oracle/history/noisy all state 16/45, identify correct 01–16 range, offer continuation/narrowing, no invented records; all six answer checks PASS. D25 three variants list exactly vehicles 01–32, total 40, partial and continuation offer; three answer checks PASS. Original 0/6 strict logical passes versus revised 6/6 in matched single draws. 5846 observed tokens (previous six 5716), median provider latency 24758.89ms. Failed request usage unknown. Preliminary instruction-compliance improvement, not qualified reliability or proven retrieval savings.
- Decision evidence `memory-decision-oracle-20261208-180955.zip`, SHA256 `d50faeca0b9d34914540006fe2db8a2e09db05be3764236a530c2a7abd922d58`: nine answers, ten attempts; first D28-first HTTP 503 recovered. Original prompt unchanged. D28-first asks one focused Thar/Jimny question 3/3; D28-choice acknowledges Jimny for January Spiti 3/3, no durable write assertion. D30 0/3 under conservative referent-boundary grading: all assume historical Airbnb/hotel options although active session has no open question and referent is explicitly unresolved. They ask a question rather than assert a final choice, but do not clarify which subject is intended. Trial 2 also responds in Hinglish to English input. Preserve this grading interpretation: rubric permits focused clarification; a question assuming the ungrounded historical referent is not a successful referent clarification. 3202 observed tokens, median provider latency 6094.23ms. Combined focused runs 12/15 strict answer passes, 17 attempts (two recovered HTTP 503s), 9048 observed tokens; learning, actual question delivery, lifecycle, authorization, retrieval and native voice untested. Prior errors' upstream causes remain unknown.
- Next: one separately named `session-boundary` diagnostic with a general instruction distinguishing unresolved references, delivered active questions, grounded explicit choices and explicitly requested history. Only that instruction changes relative to original prompt; no fixture-specific rule. D30 and D6-A2-confirm use identical user text but different lifecycle; matched D28-first/choice and PROJECT positive controls guard against suppressing valid continuity. Three oracle repetitions per step, 15 jobs, maximum 18 new attempts, new output directory. Original prompt and coverage diagnostic remain unchanged. One new offline regression checks fixed schedule and identical-text contrast. If all 15 pass, combine the two measured instructions in a declared candidate and proceed with broader panel; if D30 still fails, stop prompt-only tuning and test application-managed clarification with explicit binding instead. Do not declare M2 complete or enter production integration based on this diagnostic. No new production code, paid/held-out calls or CI. New code requires exact local offline verification and Free-only approval.

### 2026-12-08 — Session boundary prompt failed; move to a scoped response policy

- Exact source `99a0beb3ae268b2cf7bd4d2d7a660b567d1e508e`: Windows pinned lint/format passed, 21/21 offline tests passed in 0.197s, expected fixture/rubric/prompt preflight and owner-approved Free-only execution. Evidence ZIP `memory-session-boundary-20261208-182826.zip` SHA256 `7ce7aa48b12cf5c28e6edb251787e9e87d7df6bdd76a7e968cd25dd49d04b0e7`. All 15 input hashes, prompt hash, event bindings and four answer hashes verified locally. Four returned answers (2 PASS, 2 FAIL), six API attempts, one unanswered attempted job and ten unattempted jobs. D30 replied "Airbnb aur hotel mein se kis mein rehne ka irada hai?" (FAIL: unsupported antecedent, language switch). D6-A2-confirm replied "Do you prefer Ladakh or winter Spiti for your January trip?" (FAIL: repeats already answered question, rather than acknowledging still undecided). D28-choice correctly acknowledged Jimny/Spiti/January (PASS), PROJECT correctly recalled permits and Jimny (PASS). D28-first attempt 1 HTTP 503 at 60767ms, retry permitted with six-second delay, attempt 2 timed out at remaining 23227ms, stopped by existing policy. 1640 observed tokens, median provider latency 20190.88ms, failed usage unknown. Preserve original failures and incomplete panel. Do not spend further requests repeating this instruction arm.
- Source review: R4 `ClarificationBoard.take` marks dispatch, not completed delivery; preserved coordinator `f85fdf88` adds `record_delivery`, `answerable_ids`, identity-safe close, and admission-time `AcceptedLearningSource.clarification_ids`. `PersonalLearningRuntime._answered` already gates confirmation/dismissal by this snapshot and validates explicit choice separately; reuse these mechanisms, do not duplicate memory writes. `voice/learning_followup.py` injects notes after initial reply/learning and requests native Gemini generation. `memory/reply_settlement.py` keeps response-chain identity and current request; learning is asynchronous and some writes await reply settlement, so do not simply await completed learning before replying (possible dependency cycle). The missing response-control boundary is separate from proof that the existing extraction and write pipeline works.
- Implemented isolated `response_boundary.py` plus `test_response_boundary.py`: typed turn/source/revision binding, runtime-only eligibility snapshot adapted from newer board interface, separate semantic proposal, route to neutral clarification if antecedent unavailable/ambiguous, acknowledge undecided/dismissal only for one eligible bound alternatives question, prepare a new question only from current offered identity, delegate ordinary/explicit requests and choices, block stale requests and stale lab rendering. No fixture-specific phrase matching, writes, provider calls, private data or production import. English-only deterministic text is a diagnostic output, not a replacement for native Gemini voice. The adapter requires newer source receipts, fails closed on R4 missing fields, and does not create or consume board state. Currentness, actual delivery and authorization remain runtime responsibilities.
- Executed all 12 new standard-library tests against exact standalone module/test bytes in the assistant's isolated Linux environment: PASS. Git blobs `422345fa8482fdb947133d81a073fa54cd8d42cc`, `d32d029abe27cd31140e32d3b398ea2164794ee3`. These are synthetic bound-state/intent tests, not natural-language intent accuracy, real board integration, question exactly-once delivery, learning or production safety proof. Existing 21 Windows lab tests previously passed; combined suite/pinned Ruff at new commit pending. Next: verify all lab tests locally without inference; then connect to the real preserved board and source admission path in an isolated candidate and validate semantic proposal accuracy and latency (reuse existing extractor/clarification logic where possible, avoid blocking on settlement). Exercise ambiguous/explicit multilingual turns and delivery/cancellation/revision changes before broader M2/M3. Do not assert that delegating a misclassified turn is safe or that this prototype is production-ready. No CI, paid inference, held-out access, voice replacement or production changes.

### 2026-12-08 — Component verified; exercise real existing clarification board

- Owner exact Windows checkout `152c6671b563e0dfb72ada93732f939e1c42806e`: Ruff lint/format passed (five files); 33/33 offline tests passed in 0.191s. No model calls. Synthetic component gate passed, not production integration.
- Existing source comparison at preserved `f85fdf88`: `PersonalLearningRuntime.observe_turn` creates an AcceptedLearningSource and snapshots board.answerable_ids before admission; _process independently limits open notes to the four-owner-turn evidence window. The response adapter previously did not check the original evidence window. Also board.answerable_ids finds the latest assistant turn even if another owner turn intervened. For conservative pre-reply handling, require the current canonical owner turn and epoch, a directly preceding uninterrupted assistant for receipt-based acknowledgment, retained original source turn and identity-current board note. Narrow only; never create new receipt eligibility or alter production board behavior.
- Added `snapshot_for_turn` and strengthened `snapshot_from_board`, plus a separate `board_integration.py` probe against the exact preserved coordinator in its own clean worktree. Uses actual ConversationSession, ClarificationBoard and PersonalLearningRuntime.observe_turn; mocks service, authority and _route to capture the admission source without persistence or provider access. Eleven offline integration checks authored, not executed here; exact Windows tests are required. Synthetic tests updated to include evidence-window rejection. No changes to production sources, model prompt/rubric, database, voice or preserved branch. No new inference or CI. The adapter is pre-reply only; production asynchronous follow-up timing, semantic assessment, native audio completion, speaker authorization, actual writes and revalidation before delivery remain unresolved. Next after this probe: inspect/reuse actual semantic extraction interface and evaluate a bounded semantic proposal path without waiting for the post-reply commit pipeline. Do not promote or declare M2 complete.

### 2026-12-08 — Real board probe formatting correction

- Exact Windows `5f707815df1393409c4f821225b09cbf5fed3449`: isolated reference worktree successfully created at `f85fdf88a83280f8960e5f9cfa1610650bac9b16`; lint passed, five files formatted and one conditional in response_boundary.py required joining. Gate stopped before any component or board test execution. Applied exact Ruff suggestion only, preserving behavior. No provider calls, CI or production changes. Next: rerun both offline suites against the corrected lab commit and preserved reference.

### 2026-12-08 — Real board checks passed; measure bounded semantic assessment

- Exact Windows lab `e2cd20f8f5e4195e79a5bd25a5d365deb91a83b8` and preserved reference `f85fdf88a83280f8960e5f9cfa1610650bac9b16`: Ruff lint/format passed (six files); 33/33 component tests in 0.194s and 11/11 real board/admission tests in 0.017s. Total 44/44, zero provider calls. Real board and acceptance source were exercised with mocked authority/service and _route; no write, speaker authorization or physical audio claim.
- Reviewed exact preserved `learning_extractors.py`: `LearningProviderAdapter.extract` supplies `OPEN_QUESTIONS_PROMPT` and `_ProviderBatchWithAnswers` only when questions are supplied; answer enum covers confirmed/chosen/doesnt_matter. Ordinary extraction cannot distinguish unresolved conversational references from ordinary conversation when no open question is supplied. Reuse the existing learning interface for write proposals, but it cannot by itself serve as the general pre-reply response router. Do not wait for reply-settled learning writes or assume an absent answer proposal means ordinary intent.
- Added isolated `semantic_probe.py` and six offline regressions; reuses existing lab provider, bounded retry and append-only evidence, with optional response schema on run_free (old callers retain natural-answer schema). Closed semantic labels only, no model-supplied question ID; application attaches exactly one eligible identity or none. Fixed eight scenarios x three latest-utterance languages (24 jobs, maximum 30 new API attempts) cover matched active/stale ambiguity, dismissal, fresh alternatives, explicit choice, explicit historical recall, ordinary affirmative and multiple candidate questions. Recent turns English; eligibility snapshots synthetic, separate from the completed real-board checks. Provider sees no case IDs or expected outcomes. New experiment records plan/prompt/input/answer hashes and grades labels/routes independently, preserving errors and missing results. No natural reply, learning or actual delivery qualification. No new production service or model decision; this measures whether a narrow proposal can work and its latency before deciding reuse/placement. Source authored, exact Windows lint/format/tests pending. Only after offline pass and owner-confirmed non-billed Free may run the fixed panel; stop on nontransient failure and inspect partial evidence. No CI, paid, held-out or production changes. M2 remains open; next decision depends on semantic accuracy, provider latency, and feasible native voice orchestration.

### 2026-12-08 — Semantic intent measured; reject mandatory serial classifier

- Exact `aa89ec30808f8f72c180797d684cbfd69ee89d3d`: owner Windows Ruff lint/format passed (8 files), 39/39 offline tests in 0.204s, preflight fixed 24 jobs, Free-only owner confirmation, exit 0. Uploaded `memory-semantic-intent-20261208-190500.zip`, SHA256 `a9d316451c536073ac551edd8c6db845240471f88f5209a7007b2d6dfd0bc3a8`. Verified all prompt, expected-label, input and answer digests, 48 paired events, and independently recalculated routes from the recorded payloads and fixed rules. Events SHA256 `90f274c5bcfb9677b11e45d4b505550d0c9a16a11a69ff6b36e955c2b146fc3d`. All 24 attempts answered, no retries; observed tokens 6682. Intent correct 19/24; route correct 22/24. English 6/8 intent, 7/8 route; Hindi 7/8 and 8/8; Hinglish 6/8 and 7/8. All three multiple-question cases mislabeled confirm, safely narrowed to clarify. English dismissal incorrectly acknowledged undecided; Hinglish stale reply mislabeled ordinary and delegated. Do not treat delegation as an answer pass or false durable save as observed. No natural answers or writes generated by this classifier.
- Provider completion median 3720.53ms, nearest-rank p95 9791.03ms, range 727.99–10922.12ms, 15/24 above 3000ms. Serial additional classifier is incompatible with the provisional 3s warm first-audio target on this sample; not a native voice latency measurement. Reject mandatory pre-reply model call and reject expanding to an independent AI context agent on this evidence. Keep the verified application-owned lifecycle guard; use existing native conversational reasoning/tool intent and existing asynchronous learner as candidate integration points, subject to actual native delivery and semantic testing. Neither routing error is resolved; M2 is not complete. No more prompt-only retries.
- Engineering decision: proceed with the independent local retrieval/packet experiment from M3 while M2 remains open. This is not approval to expand production architecture or skip M2 gates. Actual selection/corpus and packet overhead can be evaluated offline without another inference. The preserved coordinator already orders selected evidence and auto-prepares required named pages; reuse its signed-token, authorization and page limits. Added lab-only `list_packet.py`, restricted to one explicitly requested list scope. It gathers existing question-bound pages into one packet, validates order, exact page boundaries, global ordinals, item and byte bounds, total and omission/continuation semantics, and preserves facts including temporal metadata, identical request clock and calendar guidance. No new retrieval engine, no permit creation, no token release, no history search or native dispatch. Failed continuation discards the batch. Retain per-page metrics and separate full versus omitted count; compare raw serialized byte sizes, not claimed token/latency gains. Currentness/authorization before actual protected output still owned by production runtime.
- Added separate pytest probe `packet_integration.py` using the preserved coordinator's actual fictional SQLite fixture, real retrieval/session permits and existing seed helpers. D19 and D25 use exact synthetic manifest labels plus D19 device distractors; compare independently read separate pages with collected packet and report observed coverage rather than force 16/32 oracle counts. No D19 learning assertion in this probe. Additional tests for complete list, oversized omissions, denied continuation and duplicate page. This is structured-list only, not original-source/combined V5 comparison, real OPA, voice or production storage. Source authored, actual Windows verification pending. No API calls required; inspect measured coverage and packet size/time, then extend to named/current evidence and authorized source retrieval. Keep full D/H frozen. Before production integration resolve M2 semantic/delivery boundary and qualify broad panel, not just the list tests.

### 2026-12-08 — Structured list retrieval measured; compare existing linked evidence

- Exact lab `af0e0f30e31cad2c4f200c3b2a63a3988f166730`, reference `f85fdf88a83280f8960e5f9cfa1610650bac9b16`: owner Windows Ruff lint/format passed (10 files), six pytest checks passed, all three exit codes 0. No provider calls. D19 actual release 24/45 (four six-item pages, fact bytes 2605/2608/2611/2611), exact ordered prefix, no omissions/distractors; historic oracle supplied 16/45, so do not compare answer accuracy/token use across these unequal releases. D25 32/40 (four eight-item pages, fact bytes 1849/1856/1857/1857). Both truthful partial results, same records as existing separate reads. D19 serialized bytes 16494 -> 11082 (32.81% smaller), local reads 98.06 -> 93.89 ms; D25 12742 -> 7854 (38.36% smaller), 75.45 -> 75.18 ms. One observation per arm, order separate then batch; no p95 or token/first-audio claim. Other checks: complete/oversized list, denied continuation and duplicate rejection. Actual fixture authority/SQLite path, not real OPA or native dispatch. Retain existing page limits.
- Source review: `query._provenance_sync` reads minimal quotes and retained correction lineage in the coherent scoped snapshot; `personal_context_projection._learned` releases told/first_told with source dates and quote where eligible; the protected session already revalidates currentness and authorization. Personal lexical search ranks current canonical descriptors, not all archived conversations. Existing project archive has its own authority and provenance; do not bypass that boundary or treat all project history as personal memory. Broad independent archive retrieval is still unmeasured.
- Added `provenance_packet.py` and `provenance_integration.py`: three matched representations of a *complete, resolved named* release (structured without quote fields, minimal already-released linked excerpts only, combined original facts plus their quotes), same scope/clock, explicit missing-source refs, earlier lineage labeled non-current. No extra read/search or authorization and no truncation of facts. Four fictional SQLite checks: D15 generic label resolved by confirmed attributes with supporting inventory, D16 purchase correction and separate telling dates with subsequent forget, D13 elapsed plan/outcome unknown, superseded and ambiguous plan refusal. Fixtures directly seed canonical rows; not learning-extraction validation. Emit matched packets and raw bytes for subsequent answer evaluation. Linked sources are not a standalone history-retrieval arm; no source-only winner claim. No real owner data, new model calls, CI or production changes. Windows verification pending. M2 remains unresolved; M3 still partial.

### 2026-12-08 — Named provenance fixture failed the retention guard; correct test data

- Owner exact Windows lab `f45891ab778d9aff12750ac12e9b1b72d4e3d30c`: Ruff reported two F811 errors from the imported pytest fixture name reused in ordinary helper arguments; all 12 files formatted. Four tests failed during fixture creation before retrieval. All four failed at `MemoryLifecycleService._ensure_source` with "canonical semantic memory must not copy raw source evidence text". No model calls. Failure evidence from owner console `memory-provenance-20261208-192543.txt`.
- Reviewed preserved `learning_quote_allowed` and owner-approved `docs/policy/personal-memory-evidence-retention.md`. The prior lab's arbitrary `fictional-provenance:` reference was invalid. Corrected helper argument names and constructed source references from accepted fictional owner conversation turns using the existing canonical reference convention; fixed source times are explicit test data. Assert the unmodified retention guard accepts each quoted seed. Remove the unsupported vehicle slot from the elapsed-plan fixture and make the second ambiguous plan quote support its vehicle slot. Add a fifth negative storage test to prove an arbitrary source reference still rejects the quote without storing a row. No policy bypass, production code, database migration or inference. Direct fixture seeding isolates retrieval; it does not prove automatic admission or source extraction. Exact Windows verification pending; previous four failed results remain part of the record.

### 2026-12-08 — Second semantic-intent run corroborates the existing design decision

- Owner console: exact `aa89ec30808f8f72c180797d684cbfd69ee89d3d`, Ruff lint/format passed (8 files), 39/39 offline tests in 0.242s, identical preflight prompt/expected hashes, explicit Free approval, exit 0. This is a separate repeat of the earlier 19:05 run, not a new implementation or a new test panel. Upload `memory-semantic-intent-20261208-215434.zip`, SHA256 `0a8c5eb990cf2309845fef04b93a02ed3a48e7f43c3cb43f67807ae045421025`. Plan SHA256 `7f16a7b7936a879a04f6f2fcfe4bdd502af054c3376f5771e15b3560ab8aec30`; events `cc4382b5683ed0fc368d5473c86d770507872cbc8e5fce1d7ae0dda89bb9730c`; grade `576344886d02dc5aa071ac22135d3219093675ac285acb276a86740b9a1437f5`. Verified all input/prompt/expected/answer digests, 52 paired events, attempt order and input identities; independently recalculated all 24 route/intent grades from the fixed panel and recorded payloads.
- Second run: 19/24 exact intent (79.17%), 22/24 route (91.67%), same five label errors as the first run. Multiple questions: 0/3 labels, 3/3 safe clarify routes; English dismissal mislabeled confirmation; Hinglish stale reference mislabeled ordinary and delegated. English 6/8 labels, 7/8 routes; Hindi 7/8 and 8/8; Hinglish 6/8 and 7/8. Two HTTP 503s (multiple:en and stale:mix), both recovered with existing bounded retries; 26 attempts, all 24 answered. 6682 observed tokens (6379 input, 303 output); failed-request usage unknown. Provider completion median 1937.99ms, nearest-rank p95 18296.51ms, range 967.23–26699.19ms; 10/24 exceeded 3000ms. Across the two runs, 38/48 labels and 44/48 routes, same small repeated panel, not independent scenario coverage. No native voice latency, answer quality, learning or storage claim.
- Decision unchanged: no mandatory serial classifier, no extra context agent on this evidence, retain deterministic lifecycle safeguards and investigate native reasoning plus existing asynchronous learning. Both residual routing errors remain unresolved; no prompt-only rerun or automatic inference. M2 remains open. Branch comparison verified the shared branch had advanced three commits from aa89ec30 to `f99693cdb4c019df0961c82444c15e6c77104e5f` with retrieval/provenance work already present. This entry appends evidence on top of that exact head; preserves all existing source and prior records, does not reset or duplicate work. Continue from the existing corrected named-provenance fixture gate, not the old semantic experiment. No CI, model calls, production modifications or held-out access.

### 2026-12-08 — Owner rejects fragmented execution cadence

Owner feedback: excessive back-and-forth without a working assistant. Added delivery-first execution rule in section 0.1. Preserve prior results and outstanding qualification requirements, but consolidate the remaining retrieval/learning/response-boundary implementation into one coherent candidate and batch owner-only verification. No new experiment or test command requested at this handoff. This commit changes process documentation only; no production improvement or additional validation is claimed.

### 2026-12-08 — Final research constraints before integrated implementation

Reviewed primary research and vendor benchmark methodology, Google Live billing/session guidance and the actual preserved learner source/limits, plus the owner-approved evidence-retention rule. Added section 3.D to make the retention conflict and total-token accounting explicit. Keep the existing policy; cannot recover discarded unadmitted sources after expiry, so target source-valid extraction/repair and consolidation of already-admitted evidence. Continue integrated development under section 0.1 rather than add a framework, agent or further exploratory loop. This commit is documentation only, no source code changes, no expanded retention, inference, CI or promotion. Remaining gaps are not declared solved.

### 2026-12-08 — Historical audit and integrated work order

Reopened previous architectural decisions and implementation evidence, exact preserved runtime owners, six owner-supplied evidence ZIPs and primary memory research/provider documentation. Enumerated 368 remote refs, inspected relevant historical sources; not a complete all-commit or local filesystem audit. Exact ancestry confirms f85fdf88 includes both R4 and R5, so no broad R5 remerge/rollback. Reconfirmed D28 empty candidate despite chosen and D30 unsupported current alternatives despite correct no-write. Found existing 2,000-read ceiling in paging contract as additional explicit scaling constraint. Recorded 10 failure-specific solutions, baseline/implementation/integration sequence, scope/budget/voice trade-offs and original completion gates in linked work order. Current-policy default remains; no unapproved archive or model switch; do not add extra mandatory inference or silently retry semantic errors. No code, CI, provider calls, held-out access or production changes. Next: reconcile exact local correction lineage once, then coherent candidate development under section 0.2, not another lab or research cycle.
