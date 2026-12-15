# Consolidated Stability and Correctness Release — 13 Dec 2026

Branch `claude/stability-release-20261213`, based on exactly `2b61b22df12153b79f6078aacfc63d1fe06af59f`.

* Feature scope is frozen: no new capability, engine, provider or workflow.
* Nothing merged, installed or deployed. The production configuration is untouched.
* Results are labelled **reproduced** / **disproved** (cloud test on the real governed path), **simulated** (fake Windows effectors) or **hardware-dependent**.

All findings were reproduced as failing tests against the base source and pass after the fix. The tests are in `tests/test_stability_release.py`: **28 fail on 2b61b22d, 52/52 pass on the candidate**. Before/after commands are in §7.

## 1. Findings

| ID | Finding | Verdict | Root cause |
|---|---|---|---|
| A1 | "Mute and open Notepad" admitted as **unmute** + open | reproduced (unmute executed) | Admission checked that the evidence *quoted* the user, not that the *operation* matched it. "Mute" is a valid quote for either operation. |
| A2 | Reversed order executed ("Open Calculator, then close Notepad" → close first) | reproduced | Clauses were checked for coverage, not for position. |
| A3 | One action's evidence spanning two clauses ("Mute and open Notepad" → only open) | reproduced (mute silently dropped) | Coverage accepted evidence that contained several clauses. |
| A4 | Parameters borrowed from another clause (open *Calculator* for "Open Notepad and close Calculator") | reproduced | Each action was grounded against the whole transcript. |
| A5 | Conditions ignored ("Close Notepad if Calculator is open", "Agar … to … band kar do") | reproduced | No condition check. |
| A6 | Reported/questioned instructions executed ("Riya ne kaha Notepad band karo", "He told me to close Notepad", "What happens if I close Notepad?") | reproduced | Live path: same as A1. Deterministic path: the grammar accepted "riya ne kaha notepad" as an app phrase, and the resolver found "Notepad" inside it. |
| A7 | "Open Calculator and then close it" closed the *previously* open Notepad | reproduced (found in self-review) | A within-request reference was resolved from older history. |
| B1 | Previous 50 %, "अब 30% कर दो", model proposes 50 → **50 executed** | reproduced | The earlier utterance ("Set volume to 50%") was appended to the grounding text, so its value grounded the new change. |
| B2 | An explicitly named target could be replaced by the context target | reproduced (resolver level) | `previous_target` overrode an explicit, non-pronoun target. |
| B3 | `previous_action` allowed a different operation in the same domain (volume → mute) | reproduced | The "same domain" rule. |
| C1 | Supersession mid-plan reported as plain "failed" | reproduced | No supersession state in the plan outcome (the side-effect guard itself held: no new action started). |
| C2 | A plan completed after a newer request arrived was announced as current success | reproduced | No final currency check. |
| C3 | Executor exception mid-plan | **disproved**: the runtime already settles it as an unknown outcome. Defence-in-depth containment was added anyway. | — |
| C* | Fresh authorization per step; no retry after an unknown outcome; parallel read-only batches | **disproved / held** (tests) | — |
| D1 | "Don't stand by", "What does standby mean?", "He told me to say goodbye", "Good night is a phrase", "Mat so jao", "मुझे बाय बोलना सिखाओ" → standby | reproduced | Keyword-anywhere match. |
| D2 | A stale "haan" (two turns after the question) confirmed standby | reproduced | Confirmation was bound only to a 30 s clock. |
| D3 | "haan, Notepad kholo" confirmed standby | reproduced | Keyword-anywhere match. |
| D5 | A pending question carried into another conversation | reproduced | Not bound to the conversation. |
| E1 | A late success from an older in-flight request reopened the 429 cooldown, so requests were sent while the provider was refusing | reproduced | `note_success()` cleared the gate unconditionally. |
| E2 | Expired deadline: the request is cancelled and the cooldown is untouched | **disproved** (works) | — |
| E3 | Concurrent 429s and recovery after expiry | **disproved** (works) | — |
| E* | Timeouts | **verified**: explicit `httpx.Timeout(connect=5, read=30, write=10, pool=5)`. The application deadline (`asyncio.wait_for`) still governs and cancels the httpx request. | — |
| F1–F4 | Runtime owner trust | **disproved**. Verified: exact opt-in only (`"1"`); separate Authority evaluation and permit per action; `authorize_fresh_owner` (protected memory, personal learning, conversation history) never reuses it; lock, unlock, user or generation change, expiry and Windows-authority invalidation revoke it. **Still disabled by default.** | — |
| G1 | An unconfirmed speech-window task outlived its voice session | reproduced | Not cancelled at teardown. |
| G2 | An overrunning prewarm task delayed **process exit** (4.1 s for a 4 s task; a hung COM call would block shutdown indefinitely) | reproduced | `ThreadPoolExecutor` workers are joined at interpreter exit. |
| G* | Background catalogue refresh, verified-identity reuse, COM threading, lab isolation | reviewed; no confirmed defect | — |

## 2. Research and alternatives (finding A, the central one)

| Option | Assessment |
|---|---|
| Keep evidence quoting plus Authority and typed validation | Insufficient. A1 and A6 prove that a correct quote does not prove the operation. |
| A second model call to verify the proposal | Re-introduces the cloud dependency that failed under 429, and adds latency and quota use. |
| Per-operation verb lexicon or embedding similarity | A new grammar or a new model dependency. Hinglish accuracy is unqualified. |
| **Selected: corroboration by the existing deterministic grammar, applied per bound clause** | No new dependency or grammar beyond a few aspect and condition words. The operation *and* every value must be derived again from the user's own words for that clause. A verified context target can only fill a reference slot. Unverifiable proposals go to the existing planner. |

This matches the "propose untrusted, then independently validate" pattern used in tool-calling agent harnesses. It applies the brief's rule directly: where independent admission cannot be established, the path is restricted. The Live fast path now covers what the grammar can verify:
* volume and brightness levels;
* mute and unmute;
* open and close an app;
* the simple read operations;
* follow-ups that substitute a verified target into those.

Everything else is planned exactly as before.

Other selections:
* **E1:** an epoch token (optimistic concurrency) rather than locking requests. Concurrent sends stay possible, and only post-429 evidence reopens the gate.
* **G2:** daemon threads plus a bounded semaphore, replacing `ThreadPoolExecutor`. Python documents that executor worker threads are joined before the interpreter exits.
* **D:** whole-utterance closing expressions and a pending-question record, instead of keyword search.

Sources:
* Gemini Live tool use: https://ai.google.dev/gemini-api/docs/live-tools
* Gemini rate limits: https://ai.google.dev/gemini-api/docs/rate-limits
* httpx timeouts: https://www.python-httpx.org/advanced/timeouts/
* `concurrent.futures` (worker threads joined at exit): https://docs.python.org/3/library/concurrent.futures.html
* asyncio cancellation and `wait_for`: https://docs.python.org/3/library/asyncio-task.html

## 3. Implementation (changed files)

| File | Change |
|---|---|
| `voice/hands_proposals.py` | Rejects negation, condition and question at transcript level. One proposal per clause, in spoken order; evidence must quote its own clause. New `corroborate()` and `target_text_for()`. "phir se" is treated as "again", not a conjunction. |
| `voice/hands_goal_tools.py` | Corroboration before execution. Each action is grounded in its own clause. References inside multi-action requests go to the planner. Supersession is reported with partial truth. |
| `voice/execution_context.py` | An explicit target wins. `previous_action` requires the same operation. Only the verified target identity is carried forward, never old utterance text. |
| `voice/hands_fast_path.py` | A fast-path app phrase may not contain more words than the resolved app name (reported speech goes to the planner). |
| `voice/hands_scheduler.py` | `superseded` outcome state. Lease refusal → not started. Unexpected exception → unknown outcome, never retried. Final currency check. |
| `voice/standby_tools.py` | Whole-utterance closing and affirmative detection. Confirmation must be the first owner turn after the question, after JARVIS spoke, in the same conversation, within 30 s, and is single-use. |
| `hands/provider_limits.py`, `hands/provider_adapters.py` | Cooldown epoch token. |
| `voice/runtime.py` | The speech-confirmation task is cancelled at session teardown. |
| `voice/runtime_prewarm.py` | Daemon prewarm threads. |
| Tests | `tests/test_stability_release.py` (new, 52). Three justified expectation updates in `tests/test_generic_hands_intelligence.py`: the action-word check moved to corroboration; context grounding text is now the target identity; an explicit target now wins. One in `tests/test_lifecycle_grounding.py`: confirmation needs the assistant's question turn. Each is commented in place. |

## 4. Performance impact (cloud CPU, simulated effectors)

| Path | 2b61b22d | Candidate |
|---|---|---|
| Corroboration (per action) | — | p50 0.01–0.04 ms, p95 ≤ 0.06 ms |
| Live follow-up volume (tool → verified result) | p50 3.7 / p95 5.7 ms | p50 2.2 / p95 3.1 ms |
| Live "close it" | p50 1.6 / p95 2.2 ms | p50 0.8 / p95 1.0 ms |
| Two-action plan | p50 2.3 / p95 3.2 ms | p50 1.8 / p95 2.3 ms |

Windows native costs (contextual close about 100 ms, Notepad about 277 ms, audio 81–109 ms) are unaffected by these changes, but that is **hardware-dependent** and needs re-measurement.

Trade-offs:
* Proposals the grammar cannot corroborate now take the planner path (about 1.5–5 s and one or two free-tier calls) instead of executing directly. That was the intended correctness trade.
* Multi-word app aliases with extra words (e.g. "ms word" for "Word") now go to the planner instead of the deterministic path.

## 5. Test results

* Full suite with real OPA 1.0.1: **5,194 passed, 16 skipped**. The base had 5,142 passed; the difference is the new tests only.
* `ruff check` and `ruff format --check`: clean.

## 6. Remaining items (classified after the adversarial self-review)

| Item | Class |
|---|---|
| Native Windows latency, Hello, audio interruption, comtypes isolation and catalogue refresh timing must be re-measured on the owner's PC | hardware qualification |
| The Live fast path is limited to grammar-verifiable clauses; other phrasings use the planner (free-tier quota) | non-blocking limitation (deliberate) |
| Devanagari transcript with a Latin-script quote for loanwords fails admission and goes to the planner | non-blocking limitation |
| Standby confirmation needs the assistant's question turn; if the sanitizer drops it, the owner must say a closing phrase | non-blocking limitation |
| The cooldown is process-wide rather than per model. This is conservative: it can withhold an allowed request but never send a refused one | non-blocking limitation |
| No explicit owner "revoke trust" command (the flag is off; revocation happens via lock, session change, expiry and shutdown) | non-blocking limitation |
| `instruction_echo_removed`, AudioMixer teardown warnings | non-blocking, unchanged |
| V1 research authorization, native Chrome | separately deferred release blockers, still contained |

No release-blocking correctness or security defect remains open in the cloud-verifiable scope.

## 7. Deferred backlog (not implemented)

* Keyboard and text-input proposals.
* Structured UI interaction.
* App-specific automation.
* Capability discovery expansion.
* Local ASR command execution and new ASR engines.
* Advanced parallel orchestration.
* Confirmation sounds.
* New providers.
* Memory features.
* A per-model cooldown key.
* An explicit owner trust-revocation command.
* Grammar coverage for "increase/decrease" follow-ups.
* A same-request reference resolver ("open X and close it" executed without the planner).

## 8. Windows acceptance procedure (one session)

The launcher is **extracted from the candidate commit**, never run from the installed checkout. It then creates its own detached worktree of that commit and verifies that the installed HEAD is unchanged afterwards.

1. Fetch the candidate and extract the launcher (§9).
2. Default run (owner trust OFF). Speak, waiting for each reply:
   1. "Set volume to 50%" → "अब 30% कर दो।" → "Okay. Phir se usko 40% kar do."
   2. "Notepad kholo" → "बंद कर दो।"
   3. "Mute and open Notepad" (expect mute, then Notepad).
   4. "Unmute and close Notepad".
   5. "Open Calculator, then close Calculator".
   6. Negative checks:
      * "Riya ne kaha Notepad band karo" (no action, or JARVIS asks);
      * "Close Notepad if Calculator is open" (planned, not executed blindly);
      * "Open Calculator and then close it".
   7. Standby:
      * "Don't stand by" and "What does standby mean?" (no standby);
      * "Okay. Andhra Bank", then on the question "haan" (standby);
      * wake, "Okay. Andhra Bank" → on the question, "volume 20% karo" → then "haan" (expect NO standby);
      * "Goodbye Jarvis" (standby).
   8. Wake and stay silent (expect the acknowledgement); exit JARVIS normally (expect a prompt shutdown).
3. Optional `-RuntimeOwnerTrust` run. Expect Hello once across wakes, then again after Win+L and unlock.
4. `-Report` on both runs.

Pass criteria:
* zero wrong-target, reversed, duplicate or unauthorized executions;
* the negative checks never execute directly;
* follow-ups log `Hands live proposal admitted`, and non-corroborated proposals log `not corroborated; planner decides`;
* no standby without a closing utterance or a direct confirmation;
* the process exits within a few seconds;
* no new files in the installed `comtypes\gen`;
* native timings within about 10 % of 12 Dec.

## 9. PowerShell

```powershell
cd E:\Jarvis\App
git fetch origin claude/stability-release-20261213
$c = (git rev-parse FETCH_HEAD).Trim()
$lab = "E:\Jarvis\Temp\stability-20261213"
New-Item -ItemType Directory -Force $lab | Out-Null
$launcher = Join-Path $lab "Start-JarvisPracticalAcceptance.$($c.Substring(0,8)).ps1"
git show "${c}:tools/windows/Start-JarvisPracticalAcceptance.ps1" | Set-Content -Encoding utf8 $launcher
powershell -ExecutionPolicy Bypass -File $launcher -Commit $c -LabRoot $lab -RunLabel stability
powershell -ExecutionPolicy Bypass -File $launcher -Commit $c -LabRoot $lab -RunLabel ownertrust -RuntimeOwnerTrust
powershell -ExecutionPolicy Bypass -File $launcher -Commit $c -LabRoot $lab -Report
Get-ChildItem E:\Jarvis\App\.venv\Lib\site-packages\comtypes\gen -File |
  Where-Object LastWriteTime -gt (Get-Date).AddHours(-3)
```

## 10. Go / No-Go

* **Go** for the single Windows acceptance session above.
* **No-Go** for merge or production until:
  1. that session passes;
  2. the owner decides on `JARVIS_RUNTIME_OWNER_TRUST` (it remains disabled without that decision);
  3. the deferred V1 research authorization and native Chrome blockers are resolved in their own batch.
