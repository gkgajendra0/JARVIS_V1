# JARVIS memory and context coordinator — development charter and continuation record

**Owner direction, 2026-12-07 IST. Active isolated development candidate, not installed or accepted.**
This is the single entry point for the current memory/context integration
workstream (CAP-053), subordinate to [PRODUCT](PRODUCT.md) and the
[owner-approved North Star](AUTONOMOUS_SELF_MANAGEMENT_MASTER_PLAN.md).
It does not replace their constitutional rules, the canonical state ledger,
or frozen acceptance. Older scoped plans retain evidence and contracts;
this document owns the coordinated implementation sequence and handoff.

## 1. Read this at the start of every new chat or coding session

Start with this file, [CURRENT_PLAN](CURRENT_PLAN.md), the exact current
branch and PR, then the applicable source and evidence linked below. Do not
restart vendor research, invent a second architecture, assume a green historical
CI run certifies a new commit, or ask the owner to repeat already documented
decisions. Verify live Git refs before relying on this record; do not trust a
stale SHA for execution. Local-only work must be reconciled with explicit
evidence, not inferred from remote GitHub. Continue in the same isolated
candidate unless a documented incompatibility requires another worktree.
Update the continuation record in the same change as each implementation
milestone: what changed, why, what was intentionally left alone, exact files,
actual test outcomes, blockers, remaining tasks, and evidence links. Keep
historical failures and reversals. Never write a self-referential commit hash;
Git/PR head and the prior evidence commit identify the change.

**Live entry point:** [draft PR #344](https://github.com/gkgajendra0/JARVIS_V1/pull/344),
branch `feat/memory-context-coordinator-20261207`.
Source baseline: [R4 #342](https://github.com/gkgajendra0/JARVIS_V1/pull/342)
`f8e3a7ae7aa95823692021732b2bbb495f2a2f7a`.
R5 [#343](https://github.com/gkgajendra0/JARVIS_V1/pull/343) pinned
`2c12826e81bcdcb37b1410b43dc434df01a32ae5`, based on the older R4
`b17d8a0c1019b80db02e042a7edcbb2c7883c686`; do not select one side of
overlap blindly. Accepted main at charter creation:
`1fa39c9dc40f1cf077fd41470292b481b1197349` (verify live).
No merge, deploy, live DB migration, paid inference, held-out opening or
authority expansion is authorized by this charter. Owner approved continued
isolated implementation, not automatic promotion.

## 2. Vision and user-visible goals

One voice-first personal intelligence, not a chatbot that knows a few static
facts. Understand ordinary English, Hindi and Hinglish speech. Learn eligible
facts without repeated save commands; recall relevant current information
without magic keywords; distinguish decisions, possibilities, proposals,
historical facts and completed events; maintain ongoing projects across wake,
sleep and restart; cross-reference allowed personal context across projects
without mixing histories. Give useful personalized advice, not generic answers
that merely happen to agree. Correct and forget reliably, including
supersession, suppression and invalidation of already-released stale context.
Know when facts are unknown, ambiguous, unavailable or only partially returned.
Respond naturally, with bounded cost, low latency, barge-in and predictable
privacy. In the longer term share the same trusted state with Work/Hands and
the existing Autonomy Control Plane; no competing agent identities or truth.

Examples (not hardcoded product logic): an owner discusses Nepal permits,
switches to interview preparation, restarts and asks what was decided; a trip
is labeled generically but its confirmed destination identifies it; a
vehicle sale changes present ownership without erasing purchase history;
a month-only date must not become an invented day; tentative choices remain
tentative after owner confirmation until an actual choice is made. Use
fictional fixtures for testing, not the owner's actual private history.

## 3. Why this work exists — chronology and evidence

- September 26: owner-approved whole-JARVIS autonomy design: deterministic
  workflows before model reasoning, one authority and canonical state.
  CAP-052 is not an instruction to build a second memory agent.
- October 16–18: extensive isolated retrieval/extraction experiments.
  [Step 4 modernization and historical review](https://github.com/gkgajendra0/JARVIS_V1/blob/efff5b4f6c7a9309027bbd96f2dda4870f49dc32/docs/research/STEP4_MEMORY_DECISION_MODERNIZATION_2026-10-16.md)
  and [LangMem pilot](https://github.com/gkgajendra0/JARVIS_V1/blob/efff5b4f6c7a9309027bbd96f2dda4870f49dc32/docs/research/STEP4_MEMORY_OWNER_PILOT_FOLLOWUP_2026-10-16.md):
  LangMem 11/18 vs native 14/18 recovered across runs, not a clean
  single-run generalization comparison. Qwen embedding/reranking had
  bounded retrieval success; utility classifiers and NLI gates failed
  their intended roles. Do not treat those results as universal.
  [Hindsight Step 9](https://github.com/gkgajendra0/JARVIS_V1/blob/efff5b4f6c7a9309027bbd96f2dda4870f49dc32/docs/research/STEP9_SEMANTIC_PRESSURE_2026-10-18.md):
  60 facts K=8, structured decisions 3/18 Hindsight vs 18/18 BM25;
  harder paraphrases 19/24 vs 24/24. [Step 10 protocol](https://github.com/gkgajendra0/JARVIS_V1/blob/efff5b4f6c7a9309027bbd96f2dda4870f49dc32/docs/research/STEP10_LOCAL_240_FACT_REAL_SEMANTIC_2026-10-18.md)
  predates the actual owner run. Retained owner PowerShell output
  (Pasted text(20261018-103214).txt, code efff5b4f, synthetic archive
  d5ee8f2d9587691012d276748e3c553a6c057f33ad83e357d48f258163df0246)
  reports 240 verified imports, 68 recall requests, cleanup zero banks,
  K=8 decisions Hindsight 56/68, RRF 25/68, BM25 21/68; K=16
  63/68, 58/68, 22/68. Predefined scope and deterministic scorer,
  not natural end-to-end answer quality. Local HTTP vs in-process latency
  is not an apples-to-apples comparison. No production promotion.
- October 21: [approved automatic learning design](superpowers/specs/2026-10-21-personal-auto-learning-design.md)
  selected native Gemini extraction proposals plus canonical SQLCipher.
  [October 30 repository review](research/LOCAL_MEMORY_REPOSITORY_REVIEW_2026-10-30.md)
  reviewed MCP Memory Service, Memori, LongMemory, Basic Memory and SimpleMem.
  [October 31 local intelligence study](research/LOCAL_MEMORY_INTELLIGENCE_REVIEW_2026-10-31.md)
  considered Dria mem-agent, Qwen 4B, FunctionGemma, Gemma; deferred.
  Letta/MemGPT, Mem0, Graphiti/Zep, LangGraph were architectural research,
  not proven integrated replacements. No blanket claim they were all
  installed or benchmarked. Prior owner North Star roadmap (October 21)
  selected a single canonical store, context coordinator and replaceable
  adapters. Preserve that decision.
- October 31–November: [project conversation contract](PROJECT_CONVERSATION_MEMORY.md)
  and [acceptance record](project-memory-acceptance.md) capture the transition
  from model-proposed topic summaries (lost original Nepal details) to
  source-linked recording, projects and threads. Preserve G1–G8.
- Releases 1–3: consent/session renewal, learning veto and explicit retrieval/
  correction foundations already merged. Reuse their security and lifecycle.
- Release 4: [architecture plan](superpowers/plans/2026-12-06-personal-memory-architecture.md)
  and [structured plan retrieval](superpowers/plans/2026-12-06-release4-plan-attribute-retrieval.md).
  Generic label identity via confirmed attributes, identify/relevant/list
  contracts, lexical ranking, shared clock, pagination and history. R4
  exact f8e3a7ae had seven green hosted checks, not end-to-end qualification.
  Controlled-text owner run 2, December 7, free Gemini Flash Lite,
  38 driver steps: 10 pass, 6 review, 3 fail across 19 tested cases.
  D6: the same alternative proposal received different slot certainty,
  producing the wrong clarification route and losing the later confirmation.
  D15: required plan identity selected but page 1 contained only supporting
  vehicles; model did not continue. D14: correct purchase month misattributed
  to sale by coarse grader; separate genuine date precision/provenance
  risks remain. D5/D13/D16/D22 review needs human grading, not automatically
  passed. D3 and D17 consent/forget evidence is bounded, not all native
  qualification. No provider errors in run 2; don't blame everything on
  model availability. Ten cases untested. Source: owner run ZIP
  release4-review-run2.zip; prior run release4-final-review.zip. Raw local
  artifacts not claimed committed here. Historical evidence is not proof
  of the next candidate.
- Release 5: [native voice stabilization plan](superpowers/plans/2026-12-05-voice-baseline-stabilization.md).
  Request settlement, exact speaker binding, private output gating,
  transport retirement and on-demand personal lab arm. On-demand arm
  intentionally excludes project routing; full public/private isolation
  and integrated project continuity unqualified. Preserve the native
  reference path; no unapproved alternative renderer or parallel capture.
- December 7 owner direction: stop repeated broad architecture studies and
  case-specific patches. Existing research is sufficient for a selected
  design. Consolidate responsibilities and develop one memory/context
  controller; only targeted experiments for a measured unresolved gap.
  Document why, what, how, verification and handoff in Git. The owner is
  not authorizing another unrestricted autonomous LLM or wholesale rewrite.

## 4. Architecture decision and boundaries

Keep one primary Gemini conversational agent. Use the already-existing
bounded extraction/reconciliation worker for language ambiguity; Python
handles predictable workflow, exact scope, identity, ordering, time,
authorization, receipts and state transitions. The Memory Context Coordinator
is a logical responsibility with small shared functions and existing
request/session owners, not a second persistent state machine or service
running beside them. Consolidate existing code as it is integrated. No
new LLM call merely to coordinate, no new DB or vector server, no model
upgrade or paid fallback by default. No autonomous agent with write power.
Do not make all modules agents. No guarantee of perfect semantic understanding.

```text
accepted owner turn + immutable clock + authority / request binding
    -> required authorized capture (eligible project source)
    -> semantic intent proposal (existing Gemini)
    -> coordinator: validate, select required context and coverage
       -> personal canonical snapshot / project archive
       -> stable identity, relevance, bounded preparation
       -> authorized provider delivery receipt
    -> answer using current evidence -> protected output -> actual delivery
    -> bounded learning worker (eligible source, not every ambient utterance)
       -> grounded proposals -> clarification / reconcile -> authorized commit
       -> canonical receipt -> invalidation / feedback
```

Capture/learning may be asynchronous inside Jarvis after an accepted turn;
required capture and context-dependent response must respect their ordering
contracts. Learning may not delay ordinary replies unnecessarily. When a
current answer depends on a same-turn correction, wait for actual settlement
or truthfully report pending; no invented success. General conversation must
not require a new personal read or model call. A model can omit needed scope:
detect/measure that limitation separately; do not claim a selected result
fix eliminates intent errors.

| Responsibility | Existing owner / integration rule |
| --- | --- |
| Accepted request, clock, owner evidence | ConversationSession, RequestClock, R5 request settlement; one immutable request |
| Permission, consent, expiry, revoke | Authority/OPA, Windows Hello, existing permit and speaker gates |
| Memory learning | PersonalLearningRuntime, LearningPolicy, LearningReconciler, lifecycle; no model-granted authority |
| Personal context | PersonalContextSession owns read lock, exact request, permits, snapshot, page tokens, retirement |
| Selection/preparation | personal_context_projection + shared context_coordinator; exact identity, then relevant, then inventory |
| Project memory | existing archive, routing, thread identity, capture/coverage; no duplicate truth store |
| Delivery | native provider adapter / controlled driver: actual dispatch and generation receipts, not mere selection |
| Response/audio | Gemini and existing output guards; stale/private context cannot escape |
| Long-running goals | existing WorkStore/DBOS, Autonomy Control Plane; outside this memory slice |

One encrypted canonical truth; derived search indices and summaries
are rebuildable, source-linked and deletable. Preserve source dates,
precision, inferred year basis, past/unknown outcome, historical vs current
states and exact source attribution. Separate recorded/told time from event
time. Retain existing admission and suppression rules for private/sensitive,
guest/third-party, question-only, unsupported and negated statements.
Never accept an AI confidence value as authorization or a verified mutation.
An ambiguous answer or missing receipt cannot close an unresolved question
or claim a fact was saved. Confirmed alternatives are not a decided choice.

## 5. Execution contracts and failure behavior

**Learning:** accepted owner receipt -> bounded extraction -> validate source,
policy, spans and registered structure -> clarify or reconcile -> exact
canonical target and expected revision -> authorized idempotent atomic commit
-> receipt -> publish settlement. Separate meaning certainty, pending choices,
confirmed alternatives and actual decisions. No ungrounded value or hidden
model-set owner confirmation. Only meaningful, verified resolution/discard
closes a question. No stale or expired source resurrected on forget.
Background worker budgets and queue/timeout controls remain unchanged.

**Retrieval:** validate model query scope and exact owner wording -> current
authorized snapshot -> identity/relevance/list -> deterministic stable pages
-> prepared coverage -> actual delivery -> final currentness/output checks.
Named evidence precedes supporting lists, not whole unrelated scopes.
Preserve 8 items / 3,000 fact bytes per page and 3 extra pages; never silently
aggregate beyond existing release bounds. Distinguish selected, prepared,
dispatched, model-visible and played. Absence, ambiguous identity, ranked
miss, denial, stale snapshot, storage error and incomplete evidence are
different outcomes. A partial answer must identify missing required
information; no guessing or claiming complete lists. No widening reads
without authorized grounded request. Application-owned continuation requires
native SDK delivery/aggregate budget verification, exact original request
and token, revalidation between pages, interruption and cancellation;
not another model-driven loop dressed as an orchestrator.

**Project:** same request binding and authority with scoped archive capture
and durable receipt before dependent response. No cross-project switching
from a mere question, no assistant echo preferred over original owner
source, no storing interrupted output as delivered, no storing unauthorized
content. Keep project and personal ownership distinct; share context
contracts, not databases or permissions.

**Voice:** native streaming and barge-in reference preserved. Before a
private read and before dependent audio, recheck accepted request and
speaker/permit/currentness. Do not replay private content into a public
transport. New speech, revoke, correction, forget, switch or expiry
invalidate relevant receipts and retire tainted transport as required.
Typed factual response validation must happen before speech to be an output
guarantee; controlled-text-only validation is not native verification.
Do not claim streaming can be validated before playback without evidence.

## 6. Implementation sequence (one coordinated candidate)

| Slice | Definition of done | Current status at charter creation |
| --- | --- | --- |
| S1 evidence preparation | Stable named/semantic/list ordering, per-scope coverage, bounded token/omission tests | Initial code in 2daac860 and 6c49ad58; CI stopped on formatting, tests not run |
| S2 learning proposal and clarification | Shared slot disposition and answer routing, preserve original source/consent/reconciliation; no closing on unsupported answer; no speculative writes | Next active development |
| S3 shared request and project context | Reuse one request clock/binding and currentness; required archive capture and personal/project context contract | Open |
| S4 delivery and response | Prove actual SDK handoff, enforce bounded required continuation before dependent generation where supported, factual response roles and precision, fail closed or report incomplete; no alternate renderer by assumption | Open; native timing is a blocker to characterize |
| S5 integrated R4/R5 | Reconcile overlapping files against exact three-way bases; preserve R4 clock and query protections and R5 request/speaker/audio guards; no blind overwrite | Open |
| S6 complete verification | Independent review, exact-head CI, repeated fresh controlled dev runs, sealed held-out only after qualification, physical free-only voice/project acceptance, migration/restore rehearsal, explicit promotion | Open |

Parallelize independent offline checks; do not run more isolated live
acceptance after every tiny patch. Build in coherent, reviewed increments
with actual regressions and no weakened requirements. Use targeted research
only when a concrete unresolved interface or measured model limitation
blocks progress (e.g. pinned native SDK delivery). If a simpler existing
component suffices, use it. If the architecture cannot enforce a proposed
guarantee, record the blocker and keep the claim unqualified rather than
add prompt-only assurance. Exact release integration must be tested before
requesting final owner acceptance.

## 7. Qualification and protected evidence

[Personal memory frozen acceptance](evals/personal-memory-acceptance.md),
[amendment 1](evals/personal-memory-acceptance-amendment-1.md),
[amendment 2](evals/personal-memory-acceptance-amendment-2.md),
[known limits](evals/personal-memory-slice1-known-limits.md),
[project G1–G8](PROJECT_CONVERSATION_MEMORY.md),
[quality gates](QUALITY_GATES.md). Held-out file stays sealed and unchanged.
Known frozen hashes from prior verification: acceptance
ed249d688826a18263fd578ff7980a2619057845a674c28d94763bbd5cb3823b,
held-out fb2c36a4f29eb4638b863d9e1db142599b3c7b265ffbab6db360195dd21d08a1;
verify hashes without opening held-out content. Amendments preserve owner
requirements; no relaxed criteria for a passing run.

Existing design targets: source-supported answers >=95%, relevant use >=85%,
learning precision >=95%, capture >=80% overall and >=70% per language;
zero critical privacy, wrong-item, forgotten-residual, false-save or
lifecycle violations. Preserve all frozen D/H requirements (H >=10/11
and all critical gates). Local archive p95 <=100ms, context p95 <=300ms,
warm memory first audio p95 <=3s as existing targets, not measured claims.
Measure costs, provider calls/tokens, request and first audio latency,
interruptions, source coverage, omissions, corrections/forget/restart,
and concurrency. No additional default standalone archive model call.
Proposed repeated qualification: three consecutive fresh development runs,
then sealed held-out per original rules; measure repeat reliability, not a
single lucky response. Controlled text, automated tests, CI, actual
model output, physical voice and production acceptance are distinct.
Grader uncertainty is REVIEW with manual evidence, not false PASS/FAIL;
never weaken critical truth requirements to make CI pass.

R4 includes schema 7->8; after migration code-only rollback unsafe.
Require encrypted-copy migration/restore rehearsal and exact integrated
candidate acceptance. Keep labs isolated and fictional; use free model
by default and no paid spend without separate permission. Do not modify
the owner's installed Windows checkout/profile or expose raw private DB.
Do not ask owner for another manual test until coherent offline candidate
is ready and CI status known. Owner physical input/Hello and explicit
protected promotion remain real gates.

## 8. Continuation record (append/update after each slice)

- **2026-12-07**: PR #344 created; commit 2daac860 implements named-evidence
  priority and prepared coverage, 6c49ad58 fixes order invariance for
  generic plus named requests. 5 files changed from R4. CI
  [47692143573](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47692143573)
  failed Ruff formatting in the new test list comprehension. Pytest and
  Windows gates skipped. Promotion-policy failed as consequence. No
  behavioral test result. This checkpoint corrects the exact formatting
  issue and establishes this durable handoff; check its new CI separately.
- **Next:** S2 shared slot classification and explicit clarification
  transitions; then shared request/project and delivery contracts before
  R5 reconciliation. The previous narrower
  [incremental contract](research/MEMORY_CONTEXT_COORDINATOR_2026-12-07.md)
  is historical S1 implementation detail. Update this record when S2
  code lands. Current blockers: no direct access to local Windows repo,
  no integrated native provider/physical voice proof, no fresh live
  qualification. Do not claim anything was deployed or accepted.

### S2a learning disposition checkpoint

The shared structural classification lives in
`src/jarvis/memory/learning_values.py`; the existing clarification runtime
and canonical slot preparation now consume the same classification.
Value-less multi-option proposals, regardless of model certainty, are
pending questions about the proposed alternatives, not stored facts.
An uncertain competing value remains unclear. The owner-confirmation path
still uses original evidence, the existing trusted question, policy,
canonical plan identity, reconciliation and an authorized commit.
No option becomes a decided value. The unreachable second normalization
loop is removed. `learning_clarification.py` supplies explicit answer
routing: affirmative to an unclear question and choice without a detail
cannot silently close it; a question-only reply cannot dismiss it.
`learning_runtime.py` invokes this contract; existing commit and settlement
paths remain authoritative. Added all-six-slot/all-certainty matrix tests
and actual learning-runtime clarification regressions. The original
model answer attribution is still probabilistic: note delivery vs mere
offering, unrelated affirmative misattribution and semantic proposal quality
need S3/S4 request/delivery work. No generic text keyword inference or
expanded write permission. Exact-head CI and independent review remain
pending; no native or paid run. Continue in order: verify S1/S2 software,
then S3 shared project/request ownership and S4 delivery. No new broad
vendor research.

### S1/S2 verification checkpoint

Exact 9befec07 CI [47693514815](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47693514815) passed formatting of 1,401 files, failed Ruff PYI025 (ambiguous abstract Set import), and skipped all pytest/Windows jobs. Fix the annotation to the actual built-in set used by the projection. This is not a behavioral failure or a green verification result. R4/R5 original refs remain unchanged. S3/S4 investigation continues while hosted software checks run.

### S2b recorded ambiguity regression

CI [47694773637](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47694773637)
for 68e45c30 passed Ruff, Windows Hello and DPAPI; Linux and Windows full
pytest each failed the same existing paid4 D9 replay. Its value-less uncertain
proposal contains Thar/no Thar, not two reliably distinct identities. Keep
that original test and its unclear outcome. The shared classifier now checks
normalized whole-token containment for uncertain multi-option proposals;
overlapping or un-tokenizable surfaces stay unclear. Distinct surfaces only
permit a question, not a durable value. This deliberately conservative
structural rule is not a semantic/negation classifier; distinct contradictory
phrases and answer attribution still require the existing owner confirmation
and future delivery binding. New generic overlap and Unicode cases preserve
that boundary. All frozen acceptance files unchanged. New CI required.

### S3/S5 integrated-source checkpoint

Isolated two-parent integration of the pinned R5 head
`2c12826e81bcdcb37b1410b43dc434df01a32ae5` into the coordinator
checkpoint `5ff19839253c43156e8cad444867b56a9c8fa9de`.
Common ancestor `b17d8a0c1019b80db02e042a7edcbb2c7883c686`.
Exact recursive tree comparisons identified 76 R5-only changed/added
files, 7 overlapping source files and no R5 deletions. R5-only blob SHAs
were copied from the pinned tree; both patch sides of every overlap were
reconstructed from the common ancestor and compared byte-for-byte to
the respective source before combining. Overlaps: learning_runtime,
agent, livekit_session, memory_tools, personal_context,
personal_memory_acceptance, project_voice. Same-location insertions
preserve both project request-first instructions and R4 date guidance,
speaker/request parameters and the immutable personal clock. Project
preload retains R5 owner/currentness checks; calendar-only injection does
not mark private project content released. R5 request-first verified
context reuse now requires a matching accepted-request date/offset from
the existing preparation result or repair; missing/malformed/changed
calendar or transport switch forces fresh preparation. Non-request-first
preload retains its date/offset rollover check. Regression tests cover
clock packet consistency, unchanged day, timezone/date changes and
verified audio withholding after rollover. No actual provider delivery
acknowledgement is implied by returning a blocking tool result; S4 remains
open. R5 original branch, R4 original branch, main and frozen files are
not changed. This is a real isolated merge commit, not a production merge.
Exact-head CI and independent review required before owner tests.

### S3b shared originating-request access guard

Integrated a451ef5e CI [47756874723](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47756874723)
failed Ruff formatting on two lines/blank spacing before pytest. Corrected
those exact formatter findings. No integrated test pass yet.
`ReplySettlement.bind_current_request` now provides the common exact
originating-request check for new private tool access: no accepted transcript,
new activity, closed chain, or a newer accepted interloper cannot borrow an
older chain. Personal consent/read authorization, legacy read/receipt speaker
checks and project tool source/prepare/search checks use it. Existing issued
read leases retain their original validation and renewal semantics; this is
not a new authority, nor a claim that every background capture requires a live
reply. Durable eligible project capture remains independent of model tools.
New tests exercise pending final input, newer activity, interloper, actual
personal session refusal and project archive refusal. Calendar-only preload
now passes an explicit non-private flag through the actual injection helper;
private injection still marks disclosure conservatively before the await.
Existing private and explicit mutation authority remains unchanged.
New CI must run on the actual integrated head. S4 transport proof and
bounded continuation still open.

### Integrated validation checkpoint

CI [47757449405](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47757449405)
for cd2a2933 formatted all 1,451 files, but Ruff rejected a nested if
(SIM102) and unused noqa (RUF100); all behavioral checks were skipped.
Correct both exactly, and make the new personal-interloper test start a real
activity before observing its canonical owner turn, rather than borrowing the
text fixture's activity-free transcript. No access rule or frozen evaluator
is relaxed. Await the next exact-head Linux/Windows checks before promotion.


### S4a bounded blocking named-evidence preparation

The exact pinned [LiveKit 1.8.3 realtime adapter](https://github.com/livekit/agents/blob/livekit-agents%401.8.3/livekit-plugins/livekit-plugins-google/livekit/plugins/google/realtime/realtime_api.py)
constructs a separate tool-response event in _sync_chat_ctx, queues it
with the original function call identity, and awaits send_tool_response
in its sender. The upstream [serializer](https://github.com/livekit/agents/blob/livekit-agents%401.8.3/livekit-plugins/livekit-plugins-google/livekit/plugins/google/utils.py)
wraps the tool output string in response.output. This establishes a concrete
blocking result boundary, not a server acknowledgement. An unsent item ID
is evidence of queued work, not model visibility.

Native personal query tools and the controlled development reply driver
now opt into completing a selected named prefix under the original context
lock, immutable clock, bound turn, existing signed tokens, per-page limits
and three-extra-page ceiling. One blocking result contains those logical
pages, explicitly identified by prepared_pages. No additional model call,
new scope, unbounded enumeration or new read authority. Generic/list-only
requests retain existing explicit pagination; the separate controlled
project packet path keeps its existing one-page budget. If a required
continuation fails authorization or snapshot validation, discard the
unreturned batch and retire the session. Required oversized details remain
incomplete, not invented. Regression uses real authorized storage, the
registered tool and the pinned SDK queue serializer, plus a failed
continuation test. SDK queue proof is not physical provider/output proof;
tests and native acceptance remain necessary. Native streaming typed
claim validation, confirmed delivery and actual learning-note attribution
remain unqualified. Do not infer these from this preparation change.

CI [47758154127](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47758154127)
for e9f19ba5 passed Ruff, Windows Hello and DPAPI; both full pytest jobs
were cancelled by the newer S4 candidate. CI 47758772071 for 7b6b5c7a
identified two formatter findings in the new test only. Both are addressed
in the subsequent formatting checkpoints. No integrated full-test result
is established yet. Keep the exact candidate stationary through CI; do not
cancel another full-suite attempt by stacking speculative changes.

### S1c — Per-target coverage after independent review

Owner authorized continuation after the read-only audit. The candidate at
0c83c3fb had 69/69 focused local tests pass, but the exact-head CI run
[47759016427](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47759016427)
failed the same 14 Linux and Windows tests. Neither qualifies the release.
The audit identified a scope aggregation gap: a selected named item could
mask a second missing named item within the same scope.

Preserve the conservative existing scope-level release decision and separately
record each validated quoted target's outcome in
`memory/personal_context_projection.py`. A matched target in a scope blocked
by ambiguity is withheld, not delivered. The actual registered personal
query in `voice/personal_context.py` now exposes target outcomes and cannot
describe all requested named evidence as prepared while a target is unresolved.
The named prefix still uses the same pagination, permit, scope and byte
limits; no new retrieval, authority, model call, storage or provider receipt.
Target outcomes are selection metadata, not proof of model visibility or
speech. Add same-scope miss, reversed request order, ambiguity-withholding
and authorized registered-tool/aggregated-page regressions in
`tests/learning/test_memory_context_coordinator.py`. No existing test is
weakened. Source reviewed; execution pending exact-head CI, not claimed green.

Next: verify this checkpoint; investigate the 13 fixture-path incompatibilities
and owner barge-in failure without weakening originating-request checks.
Delivery-bound clarification, native provider handoff/claim validation,
project continuity, lifecycle warning and S6 qualification remain open.
No merge to main, deployment, migration, provider call or held-out access.

### S3c — Reconcile production test request lifecycle

S1c checkpoint 436eb160 passed Ruff, Windows Hello and DPAPI; Linux pytest
in [47788527534](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47788527534)
reported exactly the same 14 failures as the earlier integrated head. No
new failure was reported; Windows full pytest was still running at review.

Correct the synthetic request setup in three existing production-path test
files: start the user activity and accept the canonical turn through the
bridge so ReplySettlement receives the same identity used by the real voice
path. Also route the synthetic follow-up through that bridge. The same
assertions, consent checks, audio requirements and denial policy remain.
This addresses the shared setup incompatibility behind 13 failing cases,
pending actual test execution. In the virtual-clock speaker evidence test,
keep inactivity rearming on the virtual clock but delegate real asyncio
task scheduling (including the context keyword) to the event loop and
cancel/join the guard tasks owned by the simulated wake. This addresses a
plausible cause of the unawaited verification coroutine warning; verify it
rather than claiming the warning is resolved.

The native owner barge-in regression remains open. Add a failure-only
diagnostic to the real adapter test's preparation assertion to expose
activity, chain epoch, speech epoch, handle count and request-match state
without recording private content. Do not reset or rebind a stale chain
on newer speech merely to pass this test; the existing interloper tests
must retain their denial contract. No production source, authorization,
frozen evaluation, provider configuration or architecture changed in
this checkpoint. Exact-head CI required. S1/S2/S3/S4/S5/S6 gates remain
as documented; no merge or production promotion.

### S3d — Native interruption request-chain lifecycle

Checkpoint db6b2d55 reduced Linux failures from 14 to one in
[47792140710](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47792140710).
The verification coroutine warning was not reported in that Linux log.
The remaining adapter regression reported activity 3, speech epoch 3,
old chain epoch 2, zero open handles and mismatched latest request.

The pinned LiveKit Google 1.8.3 adapter creates a generation/input ID
before emitting speech_created and publishes that exact input ID on the
canonical final transcript. Generation creation and VAD do not prove new
input. In `memory/reply_settlement.py`, associate native speech handles with
the existing chain serial. A newer provider generation may supersede a
chain only on its matching accepted final input, matching current activity,
and no unrelated live (non-interrupted/non-finished) handles. Retire the
old chain, not the new request; late old-handle completion and tool tasks
cannot claim the replacement request. Preserve exact current request,
speaker verification, permits and mutation guards. Tool-completion events
cannot create a new chain. `voice/canonical_active_speaker_runtime.py` wires
the pinned SDK speech handle context and provider input identity into the
existing settlement owner; unsupported identities remain conservative.
No added model calls, retrieval, or authority.

Regression coverage in `tests/learning/test_reply_settlement_identity.py`
checks positive transition, late old callbacks and explicit claims, missing
or wrong input identity, a still-live old handle and late completion.
Keep the real native owner/non-owner interruption and existing interloper
tests unchanged. Source reasoning only; exact-head CI and native
qualification pending. No merge, live migration or deployment.

### S2c — Clarification response attribution checkpoint

Verified all six hosted checks passed on fd9e5a3b in
[47796476637](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47796476637).
This is an integrated software checkpoint, not live qualification.

The existing clarification board recorded a note as taken before any
completed response. A model could treat an unasked pending note as confirmed
or dismissed. Keep the existing board, and record separately the exact
canonical assistant turn containing an attributable question. Native
`voice/learning_followup.py` and the controller obtain the exact completed
uninterrupted speech handle and canonical assistant item; queued or failed
generation is not a receipt. Mark disclosure conservatively before the
context-update await. The controlled text driver records only its returned
canonical response. `memory/learning_contracts.py` and
`memory/learning_runtime.py` freeze eligible receipt IDs at owner-turn
admission, then require them for contextual confirmation/dismissal. A later
unrelated assistant response cannot inherit the prior receipt. Explicit
choices still use the existing checked current-owner value/identity path.
Open notes remain unresolved on unverified answers, with no new mutation
authority. Receipt attribution uses generic exact owner option/detail
surfaces in a question segment and refuses ambiguous matches, not scenario
keywords. This conservative check can miss paraphrased or unpunctuated
questions; it is not semantic proof or a physical playback guarantee.
The model still proposes answer intent; live attribution and missed
clarification measurement remain required.

Existing replay fixtures now supply a scripted canonical clarification
response instead of treating the learning observer as delivery.
Added negative unoffered/obsolete confirmation and dismissal tests and
native handle completion/interrupt/item identity tests. The controlled replay
fixture now actually asks the D6 question instead of replying Nice; an
additional driver regression retains Nice and checks that the subsequent
confirmation cannot settle the plan. No frozen acceptance changes or new
model call; exact-head CI pending.
S2 remains subject to actual model/voice qualification. S4 provider
dispatch versus model-visible evidence, typed claim validation and S6
qualification remain open. No merge, deploy, migration or held-out access.

### S4a — Controlled request evidence accounting

CI [47804387485](https://github.com/gkgajendra0/JARVIS_V1/actions/runs/47804387485)
on 18617c11 failed Ruff formatting in two new test files; Linux and Windows
pytest were skipped, so S2c has not been test-verified. Apply exactly the
formatter's reported changes, retaining all assertions.

In `voice/personal_memory_acceptance.py`, freeze the actual accumulated tool
results in each controlled model-step input and record a successful-request
receipt (canonical JSON SHA-256, byte count, result count) only after that
step returns a structured response. The existing full scripted acceptance
test checks each receipt against its actual logged input, including empty
first-step evidence. No new provider call, tool execution, retry, authority,
or acceptance threshold. This establishes request-payload accounting for
controlled text, not proof of semantic use of each fact, and cannot be
substituted for a native provider acknowledgement or physical playback.
Native SDK queue/transport delivery, project delivery accounting/gating,
and typed factual response validation before speech remain open. No
implementation or qualification is declared complete from this checkpoint.
Exact-head CI pending; no merge, deploy, migration or sealed case access.

### Consolidated development batch — 2026-12-07

Owner instruction: finish the remaining implementation as one coherent
development batch before further full CI. The PR ref stays at 8390d542 while
the batch is staged outside the PR. Do not trigger incremental CI or
change workflow gates. Existing repository workflows run code-quality on
main pushes and PRs; a staging branch with no PR is outside those triggers.
No test or paid/live qualification is run by this development checkpoint.

Latest actual CI 47821061841: all 1451 files passed formatting, then Ruff
SIM114 at learning_clarification.py:688 stopped lint; both pytest jobs were
skipped. Combine exactly the reported branches. Also fence obsolete
clarification IDs in board.close and after extractor return.

S4 implementation:
- `voice/context_delivery.py`: bounded connection-local digest receipts for
  actual successful context-tool wire sends; exact provider call ID and
  payload, no owner fact body in the index. Native Free uses a narrowly
  scoped wrapper around the pinned SDK sender's existing wire method;
  controlled Live records at its own send_tool_response await. Failed,
  obsolete, conflicting and closed-connection receipts are not accepted.
  This proves local send completion only, not server acknowledgement or
  model-visible semantic consumption.
- `voice/project_voice.py`: supported registered native tool results remain
  pending until the exact wire receipt is matched to the current accepted
  project request. Only then mark those IDs delivered/deduplicable and
  allow the existing context gate to treat the request as delivered.
  Keep potentially released context private before the send. Discard stale
  pending deliveries on newer requests, close or transport switch. Direct
  callers and unsupported transports retain the old application gate,
  explicitly unqualified. Repair and preload remain context-update-returned
  stages, not proved wire or provider receipts.
- `memory/context_response_claims.py` and controlled text driver: typed
  claim declarations validate role, exact evidence reference, exact JSON
  field/value, calendar precision/basis, telling versus recording date,
  plan outcome and undecided slot status. Reject invalid declarations and
  stale protected evidence before accepting the text answer. Missing
  declarations and complete prose coverage remain unverified. No extra
  model call or altered frozen acceptance cases. Native speech does not
  use this structured controlled response schema.
- Tests cover exact wire sender return, failed/obsolete send, connection
  scope and conflicting IDs; project prepared versus wire-confirmed gate
  and stale request; incorrect date role/precision/outcome/choice and
  omitted/denied/missing evidence; obsolete question closure.

Remaining implementation limits / readiness: native free-form streaming
cannot guarantee typed factual validation before audio, because audio and
transcript are independently produced before the final complete answer.
The pinned public API exposes no per-tool server acknowledgement proving
model consumption. Do not turn a local send receipt into that claim.
Native personal audio delivery gating across handoff, repair/preload wire
attribution, actual language/clarification reliability, and native
pre-speech validation remain open; choosing a different answer path or
buffering/validation contract needs an explicit design review against
latency and interruption requirements. S6 remains unrun; no merge, deploy,
migration or held-out opening. The staging batch is source-reviewed only,
not a completion or qualification verdict. Use exact pinned Ruff formatting
and lint, targeted regression tests, full offline suite, independent
integrated review, then a single consolidated PR update and full CI.

### Staging continuation — personal protected playback

Continue on the no-PR staging branch. The candidate's existing read permit,
facts-current checks, speaker guard, privacy retirement and memory store
remain the authorities. Register the native voice session with the existing
PersonalContextSession. At each registered personal-context SDK tool call,
bind the prepared packet to the exact SDK call ID, wire book and connection
that existed before preparation. Direct/unsupported fixture paths are not
transport-qualified. A retired connection cannot attest its replacement.

Before the existing protected audio gate approves a frame, require every
registered private context packet for that session to have an exact
successful wire receipt; allow a bounded 0.5-second send/receive scheduling
race, not a speculative acknowledgement. Missing receipts, in-flight
private tool results, excessive receipt count, or connection replacement
deny protected playback and retire the wake. Recheck after asynchronous
permit and evidence validation. Do not buffer unrestricted audio, add an
LLM call, widen authorization, or reinterpret VAD noise as a new request.

Separate project preparation from the committed delivery pointer. Pending
wire results are cached only as pending, so an assistant observer cannot
mistake them for a delivered archive result. Tests added for personal
receipt match/missing/reconnect, bounded receipt wait and stale project
bookkeeping. These are source-level regressions awaiting execution; no
CI/test run was initiated.

This does not claim verified server/model consumption, repair/preload
content-send attribution, or typed validation of native free-form speech
before playback. The remaining limitation is intrinsic to the current
audio-first provider interface; controlled structured text validation is
not a replacement for native speech qualification. Keep that requirement
open rather than mark it done. No workflow, release, promotion or sealed
acceptance changes.

### Staging continuation — project content and search delivery

The pinned LiveKit Google sender has separate LiveClientContent and
LiveClientToolResponse sends. The _ChatCtxContent event contains exact
application item IDs, but its queueing and local chat-context replacement
are not actual sends. The controlled Live adapter's update_chat_ctx can
also only change local state; it does not send private project injections
on an already open wire.

Extend the existing connection-local receipt book with bounded metadata
for injected project item IDs and the serialized outgoing content digest.
The native observer associates the exact queued event with its turns
object via a weak event reference, and records only after the actual
send_client_content await returns on the same live socket. No copy of the
SDK sender, no new provider request, no separate store of owner content.
Non-mutable or otherwise unsupported observed transports cannot promote
a direct context update. They retain the existing blocking tool path;
its actual provider compatibility and repair behavior still require
qualification. Synthetic direct fixtures without a receipt book preserve
their legacy contract and are not transport-qualified.

Preload/repair promote their archive rows and fast-path status only after
the matching content receipt, same current request/selection and same
transport. Unsupported injection is refused before disclosure. Failed
attempted injection remains conservatively private but is not deduplicated.
Archive search results now remain pending until their matching wire
receipt; they are not replay/answer dependencies merely because the
search returned. Require exact SDK task identity on known personal and
project transports. A new or replaced connection resets delivery-derived
project deduplication and fast-path state, rather than assuming that a
prepared handoff was sent. Preserve canonical storage and source access
rules. The async audio gate allows a bounded send/receive scheduling
window for outstanding blocking results without treating a timeout as
receipt. No assertion of server-side model visibility.

Added offline regression cases for real pinned sender content dispatch
(success, failure, obsolete socket), unsupported/missing/stale preload,
and archive search receipt/reconnect. All new tests remain unexecuted.

### Native factual response boundary — unresolved design decision

Do not declare end-to-end implementation complete yet. The existing
native Gemini path outputs independently streamed audio and transcription.
A local transport receipt, a model-proposed claim object, a matching
partial transcript, or a final transcript inspected after playout is
not sufficient to guarantee that every spoken factual claim was validated
before the owner heard it. The controlled text declaration validator
also checks only declared evidence, not entailment of arbitrary prose.

Preserving unmodified audio-first streaming and adding this guarantee
are incompatible without another enforceable answer boundary. Preferred
design for review: keep native streaming for ordinary conversation,
route only protected memory-dependent factual answers through an existing
structured answer path (or a bounded explicit claim proposal), validate
exact current evidence, deterministically realize validated factual
content and use a controlled existing speech renderer. Preserve the
normal interruption and speaker/permit checks and fail closed on
unsupported facts. Do not rely on a second unconstrained model's approval
or play audio whose text has not been validated. This would change
answer rendering, potentially latency/call cost, and requires explicit
architecture review against the charter; it has not been implemented or
silently enabled here. Buffering the existing native audio alone does
not prove semantic support. No new default model/paid calls, no workflow
changes, no held-out opening or deployment.

This is a consolidated staging checkpoint, not a finished development
or qualification verdict. S4's full native output guarantee and S6 are
open. Formatter/lint and offline integration tests have not been run.

### Staging continuation — deterministic factual text preparation

The current scripted speech renderer (voice/scripted_speech.py) uses
a separate cloud TTS provider/credential lane. The Windows local status
speaker (voice/local_status_speech.py) passes fixed status text in an
encoded PowerShell command and writes temporary WAV data. Neither is
approved for arbitrary protected owner facts by this charter. Reusing
either silently would change data handling and/or cost. No new renderer
is enabled.

Extend the existing typed claim module with deterministic, bounded text
preparation from validated evidence refs and canonical values only.
Preserve record identity as a saved description; distinguish telling,
recording, event dates and date basis; preserve undecided options and
explicit unknown outcomes. Never return model-generated prose, claim
an exhaustive inventory, or turn an unsupported/missing value into
an invented fact. This is an English-only conservative contract;
unsupported structured values fail closed, and there is no assertion
that the chosen declarations fully answer the request. Five new source
regression cases cover date roles, alternatives, past-outcome unknown,
absent declarations, unsupported shapes, mismatches and output bounds.

This text preparation is not wired into production speech. Remaining
S4 design work is a protected renderer and native response arbitration
that accepts only that validated script, binds to current authorization,
handles playback cancellation and language, and never lets concurrent
native audio bypass it. The same requirement remains for project factual
answers. Existing native voice remains unchanged rather than disabling
memory recall or asserting a guarantee from post-playout validation.
A privacy-safe in-memory local speech route or expressly authorized
provider-backed renderer needs an architecture choice. No CI, paid
calls, live tests, deployment or qualification occurred.

### Staging continuation — bounded local factual synthesis

Microsoft System.Speech supports SetOutputToAudioStream(Stream,
SpeechAudioFormatInfo) and selection of installed voices:
https://learn.microsoft.com/en-us/dotnet/api/system.speech.synthesis.speechsynthesizer.setoutputtoaudiostream?view=netframework-4.8.1
and
https://learn.microsoft.com/en-us/dotnet/api/system.speech.synthesis.speechsynthesizer.getinstalledvoices?view=netframework-4.8.1.

Add an isolated preparation component (voice/local_factual_speech.py):
a fixed Windows PowerShell program reads the approved voice and prepared
text over stdin, synthesizes 24 kHz mono PCM to MemoryStream, and returns
bounded bytes over stdout. No private command-line argument, temporary
WAV, external TTS request, output device access or raw subprocess error
logging. Check caller-supplied currentness before and after synthesis;
bound text/PCM/time, and kill/reap the process on cancellation or failure.
The installed engine must itself be approved and qualified as local;
System.Speech selection alone does not certify an arbitrary installed
engine's data handling. Seven parameterized regression cases exercise
the Python boundary with fake subprocesses. No real synthesis or tests
have been executed.

The component is not a new production speaker. Before choosing/activating
it, owner must resolve the conflict between the original native streaming
requirement and the strict pre-speech factual guarantee. Local rendering
may have a different voice, weaker multilingual pronunciation, and
different latency. No additional cloud or paid provider has been authorized.
A native-only implementation can retain existing authorization, retrieval,
receipt and interruption checks, but cannot enforce pre-playout factual
entailment of unrestricted generated audio. The strict path requires
a reviewed native-output arbitration and bounded response selection contract
for both personal and project answers, not merely a text-to-audio module.
Do not claim the coordinator end-to-end complete or silently switch voice.
Keep PR and CI unchanged while the architecture decision is open.

### Owner decision — preserve the native Gemini conversational experience

The owner rejects a change in voice, tone or way of speaking for
memory-dependent answers. The production conversation path must retain
the existing native Gemini voice, conversational personality and natural
language behavior. Do not introduce a Windows speech voice, a special
memory-answer persona, fixed English scripts as audible responses, a
second TTS provider or an automatic alternate voice. This supersedes the
alternate-renderer proposal above; it does not authorize new paid calls
or a change to privacy, speaker or read authority.

Remove the unactivated local synthesis experiment and its experiment-only
tests from the active staging tree. The experiment remains inspectable in
commit 47b9ad90. Keep the deterministic factual-text helper as an
unwired reference/testing contract, not an audible response or an
additional source of truth.

Continue S4 on the same native conversational route: prepare and validate
current authorized evidence before dependent generation, retain original
request/clock/source identities and bounded continuation, enforce the
existing output/currentness guards, preserve exact temporal roles and
uncertainty, and assess actual native answers against the source evidence.
Do not equate a prompt, local wire send, structured declaration or later
transcript check with proof that unrestricted native audio is factually
correct before it is played. The strict pre-playout entailment guarantee
remains unqualified under the current provider interface. This owner
decision establishes voice preservation, not a waiver of qualification
criteria or permission to represent that guarantee as implemented.

No change to existing voice configuration, runtime playback, acceptance
thresholds, original PR or CI. No tests executed at this checkpoint.

### Staging continuation — pre-dispatch authority and native grounding

Keep the owner-approved native Gemini voice, tone, language and personality.
No alternate renderer, new generation, paid call or change to playback
configuration. The existing query instructions now explicitly distinguish
per-target coverage from a scope match and explain aggregated prepared
pages, incomplete required information and undecided details.

Close the gap between tool preparation and actual tool-response dispatch:
the observed connection's bounded receipt book now also owns one-shot
admissions for exact call ID, tool, digest, original connection and current
application authority. Personal registered results use their existing
request-bound permit/facts-current validator (unprotected results retain
the ordinary request contract). Project registered results use exact
accepted request, original connection, existing owner-verification and
archive grant/local revision. Recheck each admission's synchronous
currentness after all async validations. The pinned native sender and
controlled Live serialized sender check before sending, not only after
audio begins. A missing, changed, stale or replayed admission fails closed
rather than being assumed delivered. Data-free refusal packets may still
travel without a private admission. Direct synthetic transports that do
not register a context authority remain observation-only; they are not
production delivery qualification. Content injection/preload has its
previous separate receipt/currentness contract; do not infer that the tool
admission registry covers every SDK content event. No new authority or
store is introduced.

The controlled text driver now freezes the actual per-call payload,
revalidates protected query AND legacy target-resolution reads before
dispatch and before accepting an answer, and retires read packets before
resending a mutation result in its stateless model loop. Original tool
results remain in the isolated acceptance evidence, not in subsequent
model input. Keep the scripted fixture's existing expected forget outcome;
the fixture checks the final mutation receipt before looking at the
retired catalog. Added six regression cases: exact current, changed,
stale, reconnected and replayed tool admissions; an admission invalidated
while another is checked; retired pre-mutation reads. The current case
also explicitly checks one-shot consumption. None of these tests have run.

Readiness boundary: the integrated candidate requires exact-head offline
formatter/lint, targeted regressions, full offline suite and independent
review before PR update/full CI. Source inspection alone is not a pass.
No executable checkout of the private Windows development environment
is available through the GitHub source connector. Do not continue
inventing new renderers or treating repeated CI pushes as development
verification. S4 native semantic entailment before unrestricted audio
remains an explicit provider limitation under the owner's voice decision;
qualification must evaluate actual native outputs, not just receipts or
prompts. The existing thresholds and held-out boundary are unchanged.
No merge, deployment, migration, paid inference or acceptance execution.

### Staging continuation — acceptance integration review

Exact source review found that the FreeLaneDriverClient accepted the
before_dispatch keyword as a routing ID and silently discarded it.
The direct Free-lane wrapper now awaits this existing authority callback
immediately before calling its underlying adapter, without routing or
extra provider inference. The caller's earlier guard remains in place.

D6-A2 and D28 required-question checks previously counted prepared notes
as spoken questions. Require the exact canonical clarification receipt
for these mandatory questions. A historical reply without instrumentation
requires REVIEW; a prepared-only instrumented reply cannot PASS. A reply
rejected by the existing memory-claim checker cannot create a clarification
receipt. Retain the prepared-note count for the existing duplicate-note
checks. Frozen cases, thresholds and speaker configuration are unchanged.
Added five focused regression cases and strengthened the existing unasked
alternatives regression. These are unexecuted source changes.

Environment verification: the available execution container cannot resolve
github.com and lacks the pinned Ruff executable; an exact-commit archive
fetch was inaccessible as well. Source connector inspection is possible,
but it does not supply an executable checkout or the Windows runtime.
No claim of formatter/lint, integrated suite or acceptance execution.
Do not trigger CI as a substitute for development preflight.

### Staging continuation — executed local preflight (2026-12-07)

Owner supplied the exact staging archive; its ZIP comment identifies
02af2f7c7c1a74aed0ef224fb6838609deae3972. Extracted into an isolated Linux
workspace, excluding held-out material. All 1204 Python files under src
and tests compile with the available Python 3.13.5. The declared CI
environment is Python 3.11; LiveKit, google-genai, number-parser, and Ruff
0.16.5 are absent. Pip cannot obtain the required packages in this
environment. The normal learning conftest cannot load; no dependency
stubs or substitutes are introduced into repository code.

Actual provider-independent admission regressions reproduced five
failures before correction: consumed call re-admission, payload/identity/
tool mutation during async validation, and duplicate refusal IDs. One
existing negative case (appending an unadmitted selected result) passed.
Retain bounded admitted/consumed IDs for a physical connection without
eviction; deny new admissions at 1024 identities until connection
replacement. Reject duplicate context IDs and recheck the complete
ordered context envelope signature after all authority callbacks. This
prevents a successful earlier check from admitting changed outbound
content. No new provider, storage, authority, or voice configuration.

Seven new tests in tests/test_context_wire_admission.py pass, including
the identity bound/reconnect. Actual combined command:

    python -m pytest --noconftest tests/learning/test_reply_settlement_identity.py tests/learning/test_learning_coordinator_contract.py tests/learning/test_context_projection.py tests/learning/test_context_response_claims.py tests/learning/test_context_query_contracts.py tests/test_context_wire_admission.py -q -o addopts='' -k 'not real_learning_waits and not explicit_request_before_first_transcript and not real_memory_tool_rejection and not ambiguous_normalized_label' --tb=short

Result: 117 passed, 8 deselected (7 need the learning fixture; one
requires number-parser). These are actual unit tests of the checked-out
source, not native SDK/Windows/integrated qualification. The two tested
Python blobs are f5ae8a1ea501f25f2f9aeb645979801b629cc823 and
13629d961628a3188d521ec6eeac3cb48fe32879. Verify the Git tree contains
these exact blobs before moving staging. No full CI, paid/live inference,
deployment, migration, or held-out execution. Full pinned formatter/lint
and integrated offline suite remain required. Do not declare S4/S6 or
end-to-end development verification complete from the partial pass.


### 2026-12-08 — local Windows qualification from staging `00f5017e`

Owner authorized isolated continuation from `00f5017e3d93242d83ca9eceee23c4615f19b6c7`, offline failure consolidation and independent implementation review. Local branch `codex/memory-context-staging-00f5017e` retains that exact parent; no remote update or promotion is implied.

Independent review found stale project tool admissions and a queued native project-content send without a pre-send authority check. The correction shares existing packet/snapshot currentness in `project_voice.py` and extends existing bounded wire admissions in `context_delivery.py`. Follow-up review and regressions preserve empty native generation triggers and reclaim queue capacity on reconnect while denying old events. Two stale integration fakes were completed without relaxing production guards or clock assertions. Nine baseline files received pinned Ruff formatting.

Final Windows Python 3.11.9 offline result: **6,171 passed, 20 skipped, zero failures/errors**. Separate coordinator/native transport selection: **1,074 passed**; clock family: **29 passed** (counts overlap the full suite). Ruff 0.16.5 formatting and lint pass. Eleven new freshness regressions pass. Fresh independent review reports no remaining actionable findings. Four upstream Google Python-support FutureWarnings remain; no unawaited coroutine warning was reported.

Exact changes, failed reproductions, non-qualifying runs, commands, tested-file manifest, independent review and remaining qualification gaps are recorded in [the local verification report](research/MEMORY_CONTEXT_LOCAL_VERIFICATION_2026-12-08.md). Twenty skips include eight real OPA policy tests without a provisioned binary and platform/symlink/interactive Hello exclusions. These are not waived requirements. Native send receipts still do not establish model use or pre-playout factual entailment. Provider-backed, physical voice, hosted CI, held-out and owner acceptance remain outstanding. Gemini voice/persona instructions and model/voice configuration ASTs are unchanged; no alternate renderer, additional model call, schema change or authority expansion. No push, CI invocation, merge, deployment, paid inference, live DB operation or Release 5/main modification.
