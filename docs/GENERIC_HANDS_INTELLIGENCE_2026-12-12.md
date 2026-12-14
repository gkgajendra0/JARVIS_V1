# Generic Hands Intelligence, Parallel Execution and Provider Reliability — 12 Dec 2026

Branch `claude/generic-hands-intelligence-20261212`, based on `74e8823cf6a4492c620820e9496347260091a55f`.
Not merged, not installed, no production configuration changed. Every result below is labelled
**implemented**, **tested** (cloud, real components unless stated), **measured** (cloud),
**simulated**, **proposed** or **hardware-dependent** (needs the owner's Windows PC).

## 1. What the 12 Dec Windows evidence proved

| Finding | Evidence | Status |
|---|---|---|
| The 2 planner "timeouts" were my regression in 74e8823c | The pooled `httpx.AsyncClient` used httpx's default 5 s timeout; google-genai's own client passes `timeout=None`. Failures at 5,037 ms and 5,019 ms. | root cause proven; fixed |
| The 7 HTTP 429s have an unknown quota dimension | Bodies were not logged. They arrived 190–440 ms after send, and one request was accepted between two 429s, so they are not simple monotonic daily exhaustion. Gemini limits are per project, across RPM/TPM/RPD; RPD resets at midnight Pacific. | not determinable from the log; quota fields now logged |
| All 9 failures were planner-dependent, `not_started` | The 12 deterministic successes never called the cloud planner. | proven |
| Silent wake (8 s, no acknowledgement) | A 9 ms VAD "speaking" blip at 17:04:29.357→.366 called `note_owner_activity()`, cancelling the wake acknowledgement. | root cause proven; fixed |
| "Okay. Andhra Bank" → standby | The model called `enter_standby` 4 ms after the transcript; the tool had no grounding. | proven; fixed |
| Hello on every wake | Trust is keyed by conversation `session_id`, and every wake starts a new conversation. | proven; opt-in fix, default off |
| 640–660 ms catalogue refresh on the request path | 60 s TTL expiry, synchronous COM enumeration. | proven; fixed |
| UIA prewarm wrote comtypes wrappers into the installed Python env | comtypes default `gen_dir`. | proven; fixed for the lab |
| `instruction_echo_removed` kept_chars=0 | The reply transcript matched a registered instruction in `voice_output_safety`. | diagnosed; not changed (see §9) |

## 2. Research (sources at the end)

* **Gemini Live function calling.** Tools are declared on the Live session; NON_BLOCKING is the default when behaviour is unset. `FunctionResponse.scheduling` (SILENT / WHEN_IDLE / INTERRUPT) controls whether the model speaks about a result. The model already produces a structured call (name + JSON args) on every Hands turn, so a second cloud call to *re-derive the same structure* is the redundant step.
* **Structured-action agents** (computer-use and tool-use agents) converge on the same split: the model *proposes* a typed action; a deterministic harness validates, authorizes and executes it, and observation decides the next step. Allowing the model to declare concurrency or safety is the documented failure mode; the executor's own side-effect declaration is the trustworthy source.
* **Provider limits.** The 429 body carries `google.rpc.QuotaFailure` (quotaId, quotaMetric, quotaValue) and `google.rpc.RetryInfo.retryDelay`. Limits are per project and dimensioned by RPM/TPM/RPD. The correct client behaviour is to honour the server's delay, not to retry blindly.
* **httpx.** The default `Timeout` is 5 s for connect, read, write and pool, applied per operation. A long structured-output generation exceeds a 5 s read.
* **Local ASR for Hindi/English/Hinglish** (owner hardware: i5-10400F, 16 GB, RTX 5060 Ti):
  * Maya Transcribe (Nov 2026; Hindi + Hinglish; Apache-2.0; built on Qwen3-ASR-0.6B).
  * AI4Bharat IndicConformer 600M (22 Indian languages; MIT).
  * NVIDIA Nemotron Speech Streaming 0.6B (true streaming, 80 ms–1.12 s chunks; runs through sherpa-onnx; English or a limited locale set).
  * Qwen3-ASR 0.6B/1.7B (LLM-based, pseudo-streaming; sherpa-onnx support).
  * faster-whisper (multilingual, utterance-level).
  * Vosk small hi / en-in (very cheap, weak on code-switching).

  None of these has published Hinglish code-switch accuracy on Indian-accented *command* speech at the owner's microphone. That can only be measured on the owner's hardware.

## 3. Alternatives considered

| Problem | Alternatives | Selected and why |
|---|---|---|
| Redundant cloud planning | (a) Keep the planner for every non-deterministic request. (b) Add more natural-language grammar. (c) A large Live action schema (full plan DSL). (d) **Small Live proposal + independent admission.** | (d). (a) failed 9/21 under rate limits. (b) violates "no hardcoded workflows". (c) bloats every Live turn's context and invites hallucinated structure. The proposal adds only 3 optional fields (`evidence`, `reference`, `actions_json` ≤ 4 items) to the existing `use_computer` tool; the operation enum is unchanged. |
| Follow-ups ("close it", "phir se 40%") | (a) Pronoun → most recent app. (b) An LLM call to resolve. (c) **Typed context of verified executions, resolved by entity field and applicability.** | (c). (a) violates "never infer from recency alone". (b) costs a call and a quota. (c) is generic: any operation whose typed parameter model has an entity field (`app`, `path`, `repo`, `display`) participates with no grammar change. |
| Parallelism | (a) Model-declared parallel steps. (b) A general DAG engine/framework. (c) **Deterministic scheduler from executor-declared side effects.** | (c). The model cannot be trusted to call ops parallel-safe. A framework is unnecessary for ≤ 4 steps. Executors already declare `ActionAttributes` in `prepare()` without authority. |
| 429 handling | Retry with backoff; switch model/paid lane; **cool down on the server's evidence and withhold sends**. | Withhold: no quota burn, no paid lane, honest wait reported to the owner. |
| Hello per wake | Remove it; longer per-conversation TTL; **trust bound to the unlocked Windows session (opt-in)**. | Opt-in, default **OFF** (changes an approval requirement → owner decision). |

## 4. Selected architecture (implemented)

```
Gemini Live ── use_computer(operation_hint, parameters_json, evidence, reference, actions_json)
   │  (untrusted proposal)
   ▼
hands_proposals.admit()      quote check (script-insensitive), action word present,
                             negation refused, one action per clause, all clauses covered,
                             op ∈ LIVE_PROPOSABLE_OPERATIONS (fast-path ops minus file reads)
   ▼
execution_context.resolve()  previous_target / previous_action / pronoun → ONLY verified,
                             successful, recent (≤3 utterances, ≤10 min) actions; applicability
                             (close needs open, open needs closed); >1 plausible → clarify
   ▼
normalize_fast_action()      existing grounding: every value must be grounded in the
                             transcript (or the cited context utterance); catalogue resolution
   ▼
single → execute_fast_hint   │  multi → ALL steps grounded first; side_effect_profile()
                             │  (executor.prepare, no authority) → hands_scheduler.schedule():
                             │  read-only distinct-domain steps batch (≤3); every mutating
                             │  step is serial; stop at first failure/unknown; is_current
                             │  checked per batch
   ▼
CapabilityRuntime            unchanged: Authority (OPA), fresh single-use permit per
                             operation, Hello where required, execution, verification, audit
   ▼
action_log → ExecutionContext.record (only ok + verified)
```

If any stage declines, nothing has executed and the request falls back to the existing planner path, which is unchanged. If the planner is cooling down, the request is withheld (not sent) and the owner hears the real wait.

## 5. Implementation summary (files)

| Area | Files |
|---|---|
| Provider limits (§10) | `hands/provider_limits.py` (new): parse 429 QuotaFailure/RetryInfo/Retry-After, process-wide cooldown, `ProviderRateLimited(sent=…)`. `hands/provider_adapters.py`: explicit `httpx.Timeout(connect=5, read=30, write=10, pool=5)`; withholds during cooldown; logs quota ids/values. `hands/planner.py`: `rate_limited` failure kind. `voice/hands_goal_tools.py`: honest wait in the reply. |
| Live proposals (§6) | `voice/hands_proposals.py` (new); `voice/hands_latency_tool.py` (3 optional tool fields + guidance); `voice/hands_goal_tools.py` (`_execute_live_proposals`, `_execute_live_plan`); `voice/hands_fast_path.py` (`normalize_fast_action` extracted, `LIVE_PROPOSABLE_OPERATIONS`, verified identity for any `app` op). |
| Context (§7) | `voice/execution_context.py` (new); `voice/hands_transaction.py` (action log); contextual close now uses the generic resolver. |
| Plans and parallelism (§8, §9) | `voice/hands_scheduler.py` (new); `capabilities/runtime.py` (`side_effect_profile`, no authority). |
| Hello lifecycle (§11) | `capabilities/authority_bridge.py`: `JARVIS_RUNTIME_OWNER_TRUST` (default off). |
| Catalogue (§12) | `hands/app_catalog.py`: stale-while-revalidate (fresh 60 s, stale ≤ 10 min), single-flight refresh, COM-initialised background thread. Launch still verifies the live identity. |
| Voice lifecycle (§14) | `voice/runtime.py`: the wake ack is cancelled only by speech ≥ 250 ms (or immediately once the ack was requested). `voice/standby_tools.py`: standby needs closing words in the accepted user turn, or a short affirmative within 30 s of JARVIS asking. `voice/livekit_session.py`: `resume_false_interruption=False`. |
| Startup isolation (§15) | `computer/comtypes_cache.py` (new), used by the UIA prewarm and Chrome tab probe; the launcher sets `JARVIS_COMTYPES_GEN_DIR` inside the lab. |
| ASR (§13) | `asr/engines.py`: `cmd:` engine (any external recogniser per utterance, own venv/GPU); whisper spec now accepts `E:\…` paths. Self-model maps `jarvis.asr`. |
| Launcher | `-RuntimeOwnerTrust` switch; lab comtypes directory; banner shows both. |

## 6. Measurements

| Metric | Before | After | Kind |
|---|---|---|---|
| Planner read timeout | 5 s (httpx default) | 30 s read / 5 s connect | implemented, tested |
| Follow-ups when the planner is 429 | 0/3 (all `not_started`) | 3/3 execute with 0 planner calls | **simulated** (real governed path, fake executors) |
| Proposal admission | — | p50 0.8–1.4 ms, p95 ≤ 1.8 ms (warm romanizer; runs off the event loop) | measured (cloud CPU) |
| Live follow-up, tool entry → verified result, fake executors | planner round trip (~1.5–5 s on Windows when it worked) | p50 3.7 ms / p95 5.7 ms (volume); p50 1.6 / p95 2.2 ms (close it); p50 2.3 / p95 3.2 ms (2-action plan) | measured, **simulated executors**; native Windows cost adds ~80–280 ms (12 Dec execution timings) |
| Catalogue expiry on request path | 640–660 ms | ~0 ms while ≤ 10 min stale (background refresh) | tested; Windows timing **hardware-dependent** |
| Hello after a new wake (flag on) | ~3.4–3.5 s | 0 s within the same unlocked session, ≤ 30 min | tested; **hardware-dependent**, owner decision |
| Wake ack after a VAD blip | silent 8 s timeout | ack generated | tested |
| Speech-end → reply audio (routine) | ~1,607 ms | not measurable in cloud | **hardware-dependent** |

## 7. Tests

* New: `tests/test_generic_hands_intelligence.py` (53) and `tests/test_lifecycle_grounding.py` (20), plus 1 wake-blip test in `test_voice_runtime.py`. They cover:
  * Devanagari/Hinglish follow-ups, wrong hints, wrong values, malformed proposals, unquoted evidence, negation and uncovered clauses.
  * Duplicated steps, the cross-script loanword fail-closed path, and multi-target clarification.
  * Stale/failed/unverified context, applicability, and cross-capability context.
  * Read batching, mutation serialisation, stop at failure, no retry after an unknown outcome, supersession between batches, and real thread overlap without event-loop starvation.
  * 429 parsing and cooldown, a request withheld with no send, and timeout config.
  * Standby grounding and confirmation window; owner trust off by default, plus invalidation by lock, generation, user and expiry, and exclusion of critical/fresh-strong operations.
  * Catalogue SWR and single-flight.
  * End-to-end through the real orchestrator and runtime with a planner that fails the test if called.
* Changed old expectations, each justified in place:
  * three standby tests now include the owner's closing words (§14 grounding);
  * two W6 tests expect `rate_limited` instead of `rejected` for HTTP 429 (the never-reissued guarantee is unchanged);
  * the self-model now maps `src/jarvis/asr` (added in 74e8823c and missed then).
* Full suite with real OPA 1.0.1: see the commit message and the report.

## 8. Security and concurrency analysis

* **Proposals carry no authority.**
  * Every admitted proposal goes through the same grounding, Authority evaluation, single-use permit, Hello requirement, execution verification and audit as before.
  * Admission can only *narrow* (it returns `None` → planner).
  * Values the model proposes but the user did not say are refused by grounding (tested: 70 vs said 30).
* **Context never authorizes.**
  * It supplies a target identity from a verified past action. The new operation is fully re-authorized (tested: separate authorize + consume per operation).
  * Ambiguity produces a clarification with `execution_outcome=not_started`.
* **Parallelism** is decided only from executor-declared `ActionAttributes`.
  * An unknown profile counts as mutating.
  * Only read-only steps of distinct domains overlap (≤ 3).
  * All desktop-mutating steps (foreground/keyboard/mouse/window/app/audio) are serial.
  * Multi-step plans are fully grounded before step 1, so a late grounding failure cannot leave a half-done plan.
  * Execution runs in worker threads; the event loop stays responsive (tested).
* **No speculative side effects and no private prefetch.**
  * `side_effect_profile` calls only `executor.prepare` (target resolution, no execution, no Authority).
  * File-read operations are excluded from Live proposals.
* **Unknown outcomes** stop the plan and are never retried. Partial completion is reported per step.
* **429:**
  * no request is sent during cooldown;
  * there is no paid fallback;
  * the cooldown is process-wide (all planner calls share one project quota);
  * the per-day scope is used only when the server says so.
* **Runtime owner trust (flag) — security impact, owner decision required.**
  * With it on, one Hello verification covers later wake sessions while the same Windows session (session id + user SID hash + generation) stays active and unlocked, for ≤ 30 min. This removes an approval prompt that exists today.
  * Unchanged:
    * lock/unlock and session changes invalidate it;
    * critical operations and `authorize_fresh_owner` (restricted/policy-mandated) still require fresh Hello;
    * permits stay single-use, and the exact-proposal and fresh-policy checks still run;
    * the trust tier is `CORROBORATED_OWNER` exactly as per-conversation trust;
    * protected memory and personal-context rules are untouched.
  * **Default OFF.**
* **Standby:** stricter only (it can ask; it cannot newly cause standby).

## 9. Remaining defects and limits

* Devanagari transcript + Latin evidence for loanwords ("नोटपैड" vs "notepad") fails admission → planner (safe, slower). Gemini usually quotes in the transcript's script; the Windows run will show the rate.
* The planner path itself is unchanged; complex/observation-dependent goals still need it and the free-tier quota.
* `instruction_echo_removed` (kept 0 chars) is left as is. The sanitizer is a safety guard, and the root cause (the model reading an instruction aloud) is provider behaviour. It needs the Windows transcript to tune.
* AudioMixer teardown timeouts and repeated audio-clear events are diagnosed as teardown-ordering noise, not changed.
* An optional local confirmation sound is not implemented (it needs an owner decision on sound and volume).
* A unified ASR utterance-ownership mechanism is **proposed only**: a local hypothesis may *annotate* the canonical Gemini turn (same audio window, same turn id), never create one. No engine is activated.
* Physical speaker latency for interruption remains unverified (hardware).
* V1 research authorization and native Chrome remain deferred release blockers; nothing here re-enables them.

## 10. Windows acceptance procedure (one session, ≈ 30 min)

Prerequisites as in `PERFORMANCE_RUNTIME_2026-12-12.md` §4.

1. Fetch and launch the candidate (default flags; owner trust OFF).
2. Say, in order, waiting for each reply:
   1. "Set volume to 50%" → "अच्छा, अभी 30% कर दो।" → "Okay. Phir se usko 40% kar do."
   2. "Notepad kholo" → "बंद कर दो।"
   3. "Open Calculator" → "Open Paint" → "Close it" (expect a question naming both) → "Paint".
   4. "Mute and open Notepad" → "Unmute".
   5. "Open it again" (Notepad), then "close it".
   6. "Okay. Andhra Bank" (expect no standby, possibly a "shall I stand by?" question) → "haan".
   7. Wake again and stay silent for 3 s (expect the wake acknowledgement).
   8. Wake, then say "Goodbye Jarvis".
3. Wait more than 60 s idle, then "Calculator kholo" (catalogue must not refresh on the request path).
4. Second run with `-RuntimeOwnerTrust`: open Calculator (Hello once), say goodbye, wake, open Paint (expect no Hello). Lock with Win+L, unlock, wake, open Calculator (expect Hello).
5. `-Report` on both logs.

Pass criteria:
* zero wrong-target, duplicate and unauthorized executions;
* every follow-up in step 2 logs `Hands live proposal admitted` with no planner call;
* every 429 logs `Hands provider rate limited | scope | quota_ids …` and later requests log `withheld`;
* no `elapsed_ms≈650` catalogue enumeration on a request;
* `comtypes-gen` exists in the lab profile and no new files appear under the installed Python's `comtypes\gen`.

## 11. PowerShell

```powershell
cd E:\Jarvis\App
git fetch origin claude/generic-hands-intelligence-20261212
$c = git rev-parse FETCH_HEAD
powershell -ExecutionPolicy Bypass -File tools\windows\Start-JarvisPracticalAcceptance.ps1 `
  -Commit $c -LabRoot E:\Jarvis\Temp\ghi-20261213 -RunLabel generic
powershell -ExecutionPolicy Bypass -File tools\windows\Start-JarvisPracticalAcceptance.ps1 `
  -Commit $c -LabRoot E:\Jarvis\Temp\ghi-20261213 -RunLabel ownertrust -RuntimeOwnerTrust
powershell -ExecutionPolicy Bypass -File tools\windows\Start-JarvisPracticalAcceptance.ps1 `
  -Commit $c -LabRoot E:\Jarvis\Temp\ghi-20261213 -Report
# Isolation check (should list nothing newer than the run start):
Get-ChildItem E:\Jarvis\App\.venv\Lib\site-packages\comtypes\gen -File |
  Where-Object LastWriteTime -gt (Get-Date).AddHours(-2)
```

## 12. Go / No-Go

* **Go for the Windows acceptance run.** It is tested in the cloud and fixes a proven regression (the 5 s timeout).
* **No-Go for merge or production** until:
  1. the Windows run meets §10;
  2. the owner decides on `JARVIS_RUNTIME_OWNER_TRUST` (it stays off otherwise);
  3. the deferred V1 and native Chrome blockers are resolved separately.
* Local ASR: No-Go for anything beyond observation until it is qualified on the owner's hardware.

## Sources

* Gemini Live API tool use: https://ai.google.dev/gemini-api/docs/live-tools
* Gemini API rate limits: https://ai.google.dev/gemini-api/docs/rate-limits
* Google API error model (QuotaFailure, RetryInfo): https://cloud.google.com/apis/design/errors
* httpx timeouts: https://www.python-httpx.org/advanced/timeouts/
* sherpa-onnx: https://github.com/k2-fsa/sherpa-onnx
* faster-whisper: https://github.com/SYSTRAN/faster-whisper
* AI4Bharat IndicConformer: https://huggingface.co/ai4bharat/indic-conformer-600m-multilingual
* Qwen3-ASR: https://github.com/QwenLM/Qwen3-ASR
* NVIDIA Nemotron Speech Streaming: https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b
