# Memory Context Coordinator — local Windows verification, 2026-12-08

Status: local implementation, independent review and applicable offline checks complete. No release promotion.

## Candidate and environment

- Staging baseline: `00f5017e3d93242d83ca9eceee23c4615f19b6c7`.
- Isolated local branch: `codex/memory-context-staging-00f5017e`.
- Checkout: `C:\Users\gkgaj\.codex\worktrees\release4-plan-attribute-retrieval\App\.superpowers\worktrees\memory-context-00f5017e`.
- Existing interpreter: `E:\Jarvis\App\.venv\Scripts\python.exe`, Python 3.11.9.
- Pinned Ruff 0.16.5; installed LiveKit agents/Google plugin 1.8.3 and google-genai 2.22.0.
- No dependency installations, provider inference, CI invocation, push, merge, deployment or live database operations. Sealed held-out cases were not opened for inspection or evaluation.

The commit containing this record identifies the local candidate; the handoff receipt in the verification directory records its exact hash without a self-referential commit identifier in this document.

## Root causes and correction

1. Project tool admission captured a fresh access revision but did not bind the already prepared canonical packet or archive snapshot. A cached ready packet could be re-admitted after coordinator invalidation; an archive update between preparation and dispatch also left the result admitted. `VoiceProjectTurns._dispatch_authority` now shares existing request, access, transport, packet and archive revision checks. `_wire_result` receives the original ready outcome or search snapshot revision, including duplicate and pending paths.
2. Native project chat-context injection checked authority before enqueue and after the send receipt, leaving a stale queued-send interval. `ContextWireReceipts.admit_content/authorize_content` bind a bounded, one-shot message group to current application authority. The existing pinned native sender checks the exact queued content digest before and after asynchronous authority validation, immediately before its wire send. Request changes, access changes, archive changes, replay, payload changes and connection changes fail closed. Old queue observations are cleared on reconnect; old events cannot acquire a new admission.
3. Independent follow-up review caught an implementation regression in empty native generation triggers. Queue observation now includes empty `turns`, preserving the SDK's ordinary `generate_reply()` event after project repair. A protected-content-to-empty-trigger regression covers this. A small-capacity reconnect regression verifies both capacity recovery and refusal of old events.
4. Two integration fakes lagged their production interfaces: the coexistence fake lacked `bind_voice_session`; the clock-only fake lacked an explicit `protected=False` state. Both interfaces are now explicit, original assertions remain, and coexistence additionally asserts session binding. Production guards were not relaxed.
5. Baseline pinned Ruff formatting failed for nine files. Those changes are formatting only except the two dispatch modules described above.

## Changed implementation and tests

- `src/jarvis/voice/project_voice.py`: `_dispatch_authority`, `_wire_result`, `prepare`, `_deliver_in_context`, `preload`, `_inject_closed_context`, `search_history`.
- `src/jarvis/voice/context_delivery.py`: bounded content admissions, connection lifecycle and native queue/send observation.
- `tests/learning/test_project_wire_freshness.py`: 11 generalized regressions over project packet invalidation, archive changes, search, request/access changes, content mutation, successful delivery, empty generation and reconnect capacity.
- `tests/learning/test_project_memory_coexistence.py` and `test_request_clock_grounding.py`: interface-complete fixtures with preserved assertions.
- Formatting-only changes: `context_response_claims.py`, `learning_clarification.py`, `learning_runtime.py`, `personal_context.py`, `personal_memory_acceptance.py`, `test_context_delivery_contract.py`, `test_project_voice_fast_path.py`.

## Verification evidence

All paths below are relative to this checkout's ignored `.superpowers/verification/` directory. It is retained locally; logs are not part of the source commit.

| Check | Observed result | Evidence |
| --- | --- | --- |
| Existing behavior, new project freshness regressions | 4 failed before production changes | `project-freshness-before.xml` |
| Native queued-content freshness | 4 failed, happy path passed before correction | `project-content-before.xml` |
| Empty native generation trigger | Failed before follow-up correction | `empty-trigger-before.xml` |
| New final freshness regressions | 11 passed | `review-fixes-complete.xml` |
| Broad coordinator/native transport regression selection | 1,074 passed | `targeted-final.xml`, `targeted-files.json` |
| Clock regression family after fixture correction | 29 passed | `clock-after.xml` |
| First complete full offline run | 6,170 passed, 20 skipped, one stale clock-fixture failure | `full-offline-final.xml` |
| Final complete offline rerun | 6,171 passed, 20 skipped, zero failures/errors | `full-offline-qualified.xml` |
| Pinned Ruff formatting / lint | Passed with Ruff 0.16.5 | `ruff-format-final.txt`, `ruff-lint-final.txt` |
| Independent implementation review | No remaining actionable findings after follow-up | `independent-review.md` |

Focused counts overlap the full suite and must not be added to it. Pytest emitted four upstream Google Python-support FutureWarnings, not unawaited-coroutine warnings. Interrupted runs and the initial wrapper run without a Windows multiprocessing main guard are non-qualifying; their logs are retained. The wrapper was corrected and its spawn behavior verified with eight real multiprocessing regressions before subsequent qualification runs.

The offline runner disables plugin autoload, loads the asyncio plugin and checked-in external-network guard explicitly, removes provider credential environment variables and selects an isolated machine-config path. Loopback is permitted for Windows asyncio and local test servers. Command entry points use `-X utf8 -B`; see `run_offline.py` for the exact pytest options. `tested-source-manifest.json` records SHA-256 hashes for all tracked/new Python files. `baseline-contract.json` and the handoff receipt verify unchanged Gemini instruction and voice/model configuration ASTs. No alternate speech renderer was introduced.

## Performance, boundaries and remaining qualification

The change adds bounded metadata, digests and existing authorization/currentness checks at project dispatch. It adds no retrieval subsystem, database schema, model, reasoning call or provider API. The existing preload performance regression passes in the broad targeted run. This is not a provider latency benchmark. Archive invalidation remains conservative across the store: an unrelated write can require a fresh preparation rather than permit stale evidence.

Twenty skips remain explicit: eight production Rego integration tests lack a provisioned real OPA binary; the others concern Windows process timezone, symlink privileges, platform-negative controls and an interactive real Windows Hello prompt. Fixture-policy wire coverage is not real Rego qualification. A clean local suite cannot replace these omitted checks.

Native wire-send return proves a current same-connection send, not model use or factual entailment before native audio playback. Provider-backed acceptance, physical interruption/voice qualification, hosted CI, held-out evaluation and owner acceptance remain outstanding and were not waived. Existing frozen acceptance criteria, canonical memory authority, mutations, scope/sensitivity boundaries, budgets, Gemini persona, voice and conversational instructions remain intact. Main, Release 4 and Release 5 worktrees were not used for implementation.
