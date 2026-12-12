# JARVIS performance runtime batch — 12 Dec 2026

Branch `claude/performance-runtime-20261212`, parent `d1efbf17` (Windows practical stability). Reference reviewed: `gk/parallel-runtime-phase1-20261212` @ `b786200b` (authority prewarm + stage timing); its ideas are re-implemented here with the audit's corrections.

Evidence labels used throughout: **[Windows log]** measured on the acceptance PC (12 Dec, candidate `05ab42d7`); **[Cloud measured]** measured in this batch with real components on Linux (real OPA 1.0.1 binary, real Step-3 policy, real SQLite, real uroman); **[Simulated]** fake executors/planner; **[Target]** engineering target, not a result; **[Hypothesis]** unproven, with the probe that will decide it. No Windows hardware or live Gemini call was made in this batch.

## 1. Critical path and dependency analysis

Routine voice command (everything below is serial by data dependency):

| Stage | Owner | Baseline | After this batch |
|---|---|---|---|
| User speech end → tool call | Gemini server VAD (`silence_duration_ms=800`) | 806–927 ms [Windows log] | unchanged by default; A/B `-EndpointMs` |
| Claim canonical transcript | Jarvis | ≈0 ms [Windows log] | timed (`claim_transcript`) |
| Parse canonical command | Jarvis | µs | µs |
| Grounding / entity resolution | Jarvis, CPU + COM | 0.47–1.15 s per app call; **8.2 s** contextual cold [Windows log] | cached names (d1efbf17); uroman prewarmed; verified identity reused for "close it" |
| Prepare → authorize → consume | Jarvis + OPA + SQLite | first action included OPA start [Windows log] | prewarmed; split into lock wait / session / cold start / human approval / decision / OPA HTTP / audit write |
| Execute + verify | executor | 118 ms (volume) – 1,371 ms (warm app launch) [Windows log] | timed `execute_and_verify` + app open stages |
| Tool result → reply audio | second Gemini turn | 680–823 ms [Windows log] | measured per turn (`voice_turn`) |
| Render backlog | OutputPlayer | 1.37–1.94 s [Windows log] | bounded in d1efbf17 (hardware pending) |

Planner path adds route (1.9–4.9 s) + plan (2.5–4.5 s) per step [Windows log]; each step depends on the previous observation.

Independent work that *can* overlap, and what was done:

| Independent work | Done |
|---|---|
| Startup initialisation (uroman, OPA+audit, app catalogue, winapp CLI, UIA type library) | Bounded concurrent prewarm (3 workers) overlapping memory/Hello startup, joined before any audio starts |
| Planner TLS connection setup vs. the user still speaking | Connection warmed at session start (wake), no key, no model call |
| Local ASR vs. Gemini | Separate process, observation only |
| Route call vs. plan call | Not parallelised (would double free-tier calls); instead the route call can be *removed* for single requests with a model hint (opt-in, see §3) |
| Multiple read-only actions in one goal | **Not done**: the planner protocol emits one action per step, so there is nothing to run concurrently without a protocol change. Requires a static read-only/conflict table and an accuracy benchmark first (roadmap) |

Kept serial deliberately: everything under the Hands execution lock (foreground, input, UI), authorisation (broker lock, Hello), any action whose input depends on a previous observation.

## 2. Changes

Instrumentation (`jarvis.performance.stages`): `perf_counter` stage timers bound via `contextvars` (propagate into `asyncio.to_thread` and created tasks). One `Perf stages` line per capability request (every outcome: succeeded, failed, denied, invalid, cancelled, outcome_unknown, error), per Hands goal (path, execution outcome, claim, grounding, provider calls), per voice turn (speech end → transcript / tools done / reply audio, tools → audio), per wake session start (hook, factory, tools, realtime start) and per prewarm task. Authority sub-stages: `authority_lock_wait`, `windows_session_check`, `authority_cold_start`, `human_strong_verification` (human time, separate), `authority_decision`, `opa_policy_http`, `audit_write`. Provider parse lines now carry thinking level, input/output/**thought tokens** and **new_connection/connect_ms**. Overhead 0.77 µs per stage without a timer, 1.24 µs with one [Cloud measured].

Cold start: `jarvis.voice.runtime_prewarm` (infrastructure only; never authorises, approves, launches or calls a model; fail-soft; `JARVIS_STARTUP_PREWARM=0` disables). Broker `prewarm()` is a no-op after `close()`; a failed startup joins prewarm and closes the capability runtime so no OPA process is left behind.

OPA: `--disable-telemetry`; a per-start nonce loaded as OPA data is verified before the server is accepted (rejects any other listener on the reserved port); every policy decision first checks the spawned process is alive (fail closed). Applied to all five managed-OPA consumers.

Planning: SDK retries already off (d1efbf17). Explicit thinking levels via `JARVIS_HANDS_{ROUTE,PLAN}_THINKING_LEVEL` (default unchanged). Voice planner uses one pooled `httpx` client (keep-alive 120 s instead of 5 s) — only in the long-lived voice loop; other callers keep the SDK client. Optional route elimination: for one request (no conjunction/negation/extra clause) whose realtime hint names an operation owned by exactly one route group, that group replaces the routing call; a clarification under the narrowed set widens to full routing once. **Off by default** (`JARVIS_HANDS_HINT_ROUTING=1`): a wrong hint narrows candidates (e.g. "minimize Notepad" hinted `close_app` would only see open/close), so it needs benchmark parity first.

Defects: contextual "close it" reuses the app identity (name + app id) recorded as verified in this conversation's governed ledger instead of fuzzy re-grounding (executor still re-resolves; Authority/permit/postcondition unchanged; mismatched identity falls back to grounding). Incomplete utterances ("jueves", "jardín", "Jarvis, open", "set volume") get a clarification without any planner call. Announcements: the *exposed* `use_computer` docstring (subclass) now carries the stop / duplicate / not-started guidance that d1efbf17 had put only on the base class; instructions say a `not_started` planning failure means "nothing was changed", never "could not be closed", and a bare name gets "Yes?".

Voice: wake → active session timing; Gemini end-of-speech silence configurable for A/B only (400–1200 ms, default 800).

Local ASR (`jarvis.asr`): engines (Vosk, sherpa-onnx streaming transducer, faster-whisper CPU/GPU, fake), 48→16 kHz conversion, energy segmenter, script-agnostic CER/WER (romanized) and **intent agreement** (same deterministic Hands command). Shadow observer: non-blocking tap → separate process → comparison with Gemini's canonical USER turn (`ASR shadow comparison | intent_agrees | cer | local_minus_canonical_ms | decode_ms | dropped_frames`). It contains no tool, Authority or execution path (asserted by a test). Benchmark tool (child process per engine; load time, CPU seconds, peak RSS, p50/p95 finalisation latency, RTF) and an owner recording script with 33 fictional English/Hindi/Hinglish prompts.

## 3. Measurements

| Measurement | Before | After | Label |
|---|---|---|---|
| Contextual "close it" grounding, fresh process, real recent turns incl. "jardín" (n=7) | p50 2,970 ms / p95 3,023 ms | p50 2.5 ms / p95 4.6 ms (prewarm 3,065 ms moved to startup) | Cloud measured |
| Same request on the acceptance PC | 8.2 s gap, 2 AudioMixer stalls | not yet measured | Windows log / pending |
| First governed authorization, fresh process, real OPA+policy+SQLite (n=7) | p50 60.1 ms / p95 65.9 ms | p50 3.2 ms / p95 3.7 ms | Cloud measured |
| Warm authorization (2 OPA calls: evaluate + revalidate) | — | ≈2.0 ms, OPA HTTP ≈1.4 ms total | Cloud measured |
| Startup prewarm wall vs serial (cloud: 2 non-trivial tasks) | — | 2,971 ms wall / 3,042 ms serial | Cloud measured |
| Prewarm memory: uroman resident | lazily loaded on first non-ASCII text | +76 MB RSS always | Cloud measured |
| First action after start on Windows | 6,092 ms (vs 588–1,371 warm) | target ≤ warm + 500 ms | Windows log / Target |
| Planner thinking level effect | route 1.9–4.9 s, plan 2.5–4.5 s | decided by `-PlannerBenchmark` | Hypothesis |
| Planner reconnects | — | `new_connection` per call now logged | Hypothesis |
| Route elimination | one routing call per planner goal | 0 for hinted single requests (opt-in) | Simulated (call count) |
| Endpointing 600 ms | — | A/B `-EndpointMs 600` | Hypothesis |
| Local ASR latency/accuracy | — | `-AsrBenchmarkRecordings` on owner recordings | Not measured (no models/audio here) |

Engineering targets (Windows, warm): routine claim→verified result p50 ≤ 200 ms (volume/mute), app open p50 ≤ 1.2 s; speech end → reply audio p50 ≤ 2.0 s with the backlog bound; first contextual grounding ≤ 300 ms with zero AudioMixer stalls; planner path to first action p50 ≤ 4 s / p95 ≤ 7 s; interruption audible stop p95 ≤ 500 ms; duplicate executions 0.

## 4. Consolidated Windows acceptance procedure

Prerequisites: `E:\Jarvis\App\.venv`; local commit fetched; lab root e.g. `E:\Jarvis\Temp\perf-20261212`. All runs use a detached worktree, isolated lab profile/memory/audit, Free-only Gemini (refuses paid fallback), research withheld, learning/background work off. Launcher: `tools\windows\Start-JarvisPracticalAcceptance.ps1`.

1. Baseline voice run (`d1efbf17`) and candidate run: say the P1–P13 script from `DAILY_DRIVER_STABILITY_2026-12-12.md`, plus "Open Calculator" → "Okay. Close it." immediately after start, and "jueves", "Jarvis, open", "Set volume to 250 percent".
2. Candidate with `-NoPrewarm` (cold-start A/B), then default (prewarm). Compare `capability:*` first-request `total`, `authority_cold_start`, `grounding`, AudioMixer stall count, startup prewarm wall time.
3. Resource profile in a second window during each run: `python -m jarvis.performance.runtime_profile --pid <lab python pid> --label <run>`.
4. `-EndpointMs 600` run with the Hindi/Hinglish conversation lines: count cut-off utterances vs default.
5. `-PlannerBenchmark` (≈20 min, free-tier paced): pick thinking levels only where plan accuracy equals `default`; the `hint` rows decide whether `-HintRouting` may become default.
6. Re-run the voice script with the chosen `-RouteThinking/-PlanThinking` and `-HintRouting`.
7. ASR: `-RecordAsrPrompts <dir>` once, then `-AsrBenchmarkRecordings <dir> -AsrEngines "vosk:<hi model>;vosk:<en-in model>;whisper:small:cpu;sherpa:<model>"` (add `whisper:small:cuda` if a GPU is present). Then one voice run with `-AsrShadow <best engine>` and read the `ASR shadow comparison` lines.
8. `-Report`: produces turn tables, barge-in table and the p50/p95 stage table for every log.

Pass criteria: targets in §3; zero duplicate executions; no new denials; no self-interruption; prewarm never delays first audio beyond its logged wall time; ASR shadow never changes conversation behaviour.

## 5. Risks and limits

* uroman stays resident (+76 MB) — acceptable for a Hinglish user; disable with `JARVIS_STARTUP_PREWARM=0`.
* The OPA nonce file is readable by the same Windows user; it defeats accidental/foreign-listener impersonation, not a same-user attacker (who already controls the process).
* Thinking levels and hint routing are off until the owner benchmark proves accuracy parity.
* Endpointing shorter than 800 ms may cut Hindi/Hinglish pauses; A/B only.
* Local ASR stays observation-only; executing from local recognition requires qualified accuracy (intent agreement ≥ 98% on the routine set) **and** shared request ownership with Gemini's canonical turn.
* Parallel read-only actions are not implemented (see §1).
* V1 research authorization and native Chrome remain deferred release blockers.
