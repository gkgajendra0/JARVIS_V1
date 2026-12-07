# JARVIS — Current Execution Plan

**Active isolated development priority, 7 December 2026:** follow [Memory and Context Development Charter](MEMORY_CONTEXT_DEVELOPMENT.md) on draft PR #344. The charter owns the coordinated memory implementation sequence and progress. Reuse prior research and accepted components; no new autonomous memory agent or vendor rewrite. Do not merge, install or run paid/held-out acceptance. The dated October/November plan below is retained as historical scope/evidence, not a competing current next task.

Updated 31 October 2026 (Asia/Kolkata). This file owns the next task; accepted runtime evidence remains in [Project State](PROJECT_STATE.md).

## Active owner decision: project conversations with Gemini and local memory

Read the [implementation contract](PROJECT_CONVERSATION_MEMORY.md) first, then the [build plan](superpowers/plans/2026-10-31-project-conversation-memory.md).

The owner selected: existing Gemini for understanding/search requests/answers; automatic local conversation recording; persistent named projects/threads; existing encrypted personal memory and local retrieval; context delivered before the substantive answer. Reuse successful components. No paid hosted agent, new memory framework, local LLM or training pipeline is selected for the initial delivery. API cost is an explicit constraint.

## Current step: connected controlled-text candidate

Latest bounded evidence (1 November): `de379187` passed both hosted gates and
the owner p5 no-match measurement. Personal access was Hello-verified and returned
`no_match`; the unknown answer was correct.13.70s total included6.76s Hello and
4.74s provider-step wrappers. This is not a speed pass or successful fact recall.
The next bounded task is the supplemental personal recall/correction fixture
described in [its plan](superpowers/plans/2026-11-01-personal-recall-acceptance.md)
and the [acceptance guide](project-memory-acceptance.md). It uses fresh isolated
fictional explicit writes and three questions across two projects/new thread;
it leaves automatic learning and the frozen held-out questions unqualified.
The older candidate chronology below is retained as historical evidence.

The isolated implementation now connects required capture, persistent projects/threads,
authorized local tools, bounded context and the existing Gemini answer/tool cycle.
Existing canonical personal reads use exact owner consent; no new learning write scope
or standalone extraction call is enabled. See the [acceptance/evidence guide](project-memory-acceptance.md).

The current reviewed runtime is `6fe868455478345c53c78692e50fabe596550497`.
Its Code Quality and Windows SQLCipher gates both passed. It supplies bounded recent
project-wide context, request-local tool availability and source-hit read enums,
and reserves omission metadata within the existing context bound. The acceptance
guide retains the earlier routing, mixed-response and repeated-personal-tool failures.

Owner testing at `94550e78` passed short replies, corrections, project separation,
sleep and process restart, then FAILED new-thread retrieval. The owner's rerun of
`6fe86845` passed short/new-thread recall, corrections, separation, sleep/restart and
an older-archive search after34 checkpoint events. Original-user evidence selection
was not established: hits favored assistant echoes. The follow-up balances user and
assistant hits, excludes current-question/tool noise, prioritizes retrieved originals
within the packet, compacts JSON and resets diagnostics before authorization.
These changes require their own exact-source owner qualification.
Native microphone/STT/TTS qualification, larger-history/model scoring, personal facts,
controls and long-running grant renewal remain open. No rollout/merge is claimed.

Task 5 preparation now adds a standalone offline console-log analyzer,
`tools/project_memory_log_report.py`. It deduplicates repeated request records,
checks receipt pairs and exposes observed token/latency samples and failure stages.
It preserves unknown usage, excludes conversation/error text and does not grade
answer quality, authenticate receipts or reconstruct full API billing. It makes no
provider calls, opens no memory database, and changes no profile/runtime settings.
The runtime under test remains `6fe86845`; this tool does not require another lab reset.
Local scoped verification including the analyzer: 442 tests passed. Live model
questions and current-head owner acceptance are still unrun.

The next owner test uses the opt-in seeded fictional `Nepal acceptance` lab:43
locally appended events replace API-powered filler conversations. Its first actual
question tests original user decisions against a later conflicting assistant reply;
metadata reports coverage without grading the answer. Explicit `/reauthorize` adds
fresh Hello recovery without replaying failed questions or clearing retention pause.
This harness/recovery path needs its own hosted and owner qualification; preserve
existing labs. See the acceptance guide for first-trial limits.

Owner52ee first-trial original-evidence conflict, explicit active-session Hello
renewal, pause/resume/omission and50-source deletion scenarios passed. Both52ee
hosted gates succeeded. Efficiency follow-up removes nested context JSON encoding
and clarifies archive-first project recall while preserving personal tools/consent.
One synthetic SDK measurement reduced input bytes4040→3809 without dropping evidence;
real tokens/calls/latency improvement is not yet measured.461 scoped tests pass.
Broader/model/voice qualification and revoked-session owner recovery remain open.

| Stage | Software status | Outstanding evidence |
|---|---|---|
| Task 0 | Native ordering characterized; awaited controlled dispatch and serialized payload tested | Native speech/STT/TTS qualification |
| Task 1 | Required user/assistant/tool metadata capture, receipts, omissions and migration 5 connected | Actual owner-machine operation |
| Task 2 | Persistent routing, exact aliases, duplicate clarification, thread selection, project-wide bounded search/read | Natural-language/model usefulness |
| Task 3 | Project/personal evidence, source/revision guards and ordinary answer/tool cycle connected | Actual Gemini answer quality and cost |
| Task 4 | Authenticated console controls, explicit deletion and isolated exact-source launcher | Windows launcher/Hello execution |
| Task 5 | 200-event replay; frozen 60+40 questions; independent review/fixes | Actual-model questions and owner acceptance |

## Verification and unresolved limits

Prior connected-candidate local scoped verification: 484 tests passed, repository Ruff passed, and 93 relative
links in seven changed Markdown files resolve. Exact-head CI is recorded alongside
the published candidate, separately from historical results. The replay reconciles all 200 events,
10 projects and 30 segments after reopen; 200 duplicate callbacks do not add events.
The four Important review findings were reproduced and repaired. Search outcome
metadata and late assistant delivery also have payload/source regressions.

Policy-repair unaffected scoped verification: 375 passed; real-OPA final matrix
requires hosted CI after local automatic review stopped possible OPA telemetry.
The old simplified-policy fixtures missed the owner failure; see the acceptance
guide for the cause and repair. Owner acceptance remains OPEN.

The 100 frozen actual-model questions are UNRUN. No real provider request, microphone
or native playback test ran here. Tests use SQLite fixtures and fake OS/Hello;
provider-boundary fixtures do not count as generated-answer quality. The conservative
6,000 wire-byte upper estimate is not calibrated provider token usage.

The earlier full local pytest telemetry rejection remains in force. Use scoped tests
and hosted CI, without rerunning/bypassing that command. Installed settings/checkout
and protected main remain unchanged.

## First user-visible outcome

Nepal discussion -> connected follow-up -> sleep -> follow-up -> switch to interviews -> restart -> named Nepal status -> correction -> recall/source inspection -> forget -> restart. Full source discussion remains available when Gemini omits a structured update. Different projects must not mix. Relevant established personal facts remain usable across projects.

The implementation contract defines G1–G8, failure behavior, proposed acceptance thresholds, source authority and cost bounds. Do not call documentation or historical component tests completion of these goals.

## Retained candidate evidence and known limits

PR [#303](https://github.com/gkgajendra0/JARVIS_V1/pull/303) remains draft. Historical product head `7800e984780b36ee18dd5e4be61a85b899bc7def` saved model-proposed topic fields rather than full conversation history. It had 624 focused tests and two exact-head hosted CI passes, but the owner's actual Nepal trace restored empty details. Historical native connected-conversation acceptance FAILED; the controlled-text replacement has not completed owner acceptance.

Earlier full local pytest was stopped by automatic approval review for an outbound Microsoft telemetry connection with unknown payload; do not retry/bypass it indirectly. An unrelated isolated process-recovery regression also remains recorded. Use appropriate scoped checks and hosted CI. Do not claim the entire local suite passes.

Keep installed runtime activation and merging separate from isolated development. Existing authority/speaker boundaries and cost governors remain in force; no additional paid inference budget follows from this plan.

## Reading order and historical records

1. [Product and design contract](PROJECT_CONVERSATION_MEMORY.md).
2. [Execution tasks](superpowers/plans/2026-10-31-project-conversation-memory.md).
3. [Evidence ledger](PROJECT_STATE.md) and [Quality Gates](QUALITY_GATES.md).
4. Earlier research only for the exact component question it addresses. No repeat vendor bake-off as a substitute for integration.

The complete previous Current Plan is preserved at [31 October snapshot](archive/operations/CURRENT_PLAN_SNAPSHOT_2026-10-31.md). Its dated priorities and relative links are historical, not current execution instructions. Prior accepted product milestones and unrelated workstreams are not deleted or reclassified by this feature plan.
