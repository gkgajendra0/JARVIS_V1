# Multi-Step Execution: Research, Audit and Consolidated Correction (13 Dec 2026)

* **Branch:** `claude/multistep-execution-20261213`, based on exactly `72bd59b27a5520d5b269e2789fdfb1eca581152d`.
* **Scope:** frozen. No new capability, workflow, provider or authentication change.
* **Release state:** nothing merged, installed or deployed.

Labels used below:
* **reproduced**: failed on the base in a cloud test through the real voice Hands path.
* **simulated**: fake Windows effectors.
* **hardware-dependent**: needs the owner's PC.

## 1. What the Windows log shows (72bd59b2, 13 Dec 10:14–10:17 UTC)

| Request | Path | Outcome | Cause |
|---|---|---|---|
| "Set volume to 50%" / "Notepad kholo" / "Now close Notepad" / "Notepad open karo" / "Close Notepad" | canonical | ✅ 90–300 ms (+3.5 s Hello once) | — |
| "Okay. Abhi 30% kar do." | Live → planner | ❌ `evidence is not a quote` → route timeout 8 s | Quote requirement (§2 F2) |
| "Okay. Abhi volume 30% kar do." | Live → planner | ❌ same | Leading "abhi" not canonical (F4) + quote requirement |
| "आप क्लोज कर दो।" | Live → planner | ❌ `not corroborated` → route 3.7 s, plan timeout | Devanagari verb missing (F4), `app_name` (F1), filler before inserted target (F6) |
| "Check a notepad close kar do." | canonical → rejected → planner | ❌ timeout | Garbled target; rejection is correct, planner timed out |
| "Okay, now mute and open Notepad." | Live (2 actions) → planner | ❌ `not corroborated … open_app step=1` | `app_name` alias resolved only AFTER corroboration (F1) |
| "Open calculator then close calculator." | Live (2 actions) → planner | ❌ `evidence does not quote the clause at the action's position` | Model quote contained the conjunction or the whole sentence (F2) |

All six planner calls stopped at an application deadline, and five of them never received response headers. The log could not show whether those requests were still computing at the provider or stuck in connection setup or send (F9).

## 2. Findings

| ID | Finding | Class | Verdict |
|---|---|---|---|
| F1 | Provider parameter aliases (`app_name`) and value forms (`"30"`, `"30%"`) were canonicalized in normalisation, i.e. *after* corroboration. Every Live app proposal using `app_name` was rejected. | correctness defect | **Preliminary finding confirmed.** Reproduced; this is exactly Failure 1. |
| F2 | Admission required a verbatim model quote bound to the clause *position*. Real quotes contain fillers, conjunctions, paraphrases ("30 percent") and other scripts ("अभी"). | correctness defect, functional regression from 72bd59b2 | Reproduced (Failure 2, "Abhi 30%"). |
| F3 | Model action order was used as execution order (quote-position binding). | correctness defect | Reproduced; now bound by the transcript instead. |
| F4 | Canonical grammar gaps seen in real transcripts: leading "abhi/ab/अभी/अब/aap/आप"; Devanagari "क्लोज कर दो", "ओपन कर दो", "बन्द कर दो". | correctness defect | Reproduced. |
| F5 | A missing *optional* entity (brightness `display`) was treated as a pronoun. Any brightness proposal got "Which display…?" | correctness defect (from the 12 Dec batch) | Reproduced ("Set volume to 30% and brightness to 50%"). |
| F6 | A context target was inserted *before* a leading filler ("notepad आप क्लोज कर दो"), so corroboration failed. | correctness defect | Reproduced. |
| F7 | Model-filled follow-up target: the user said only "क्लोज कर दो" while the model wrote `{"app_name": "Notepad"}`. The value was treated as explicit, so it was neither grounded in the user's words nor checked against verified context. | provenance or security defect | Reproduced. The target must now come from verified context, and the model's guess must equal it. |
| F8 | Once the quote requirement is removed, "Open Notepad **or** open Calculator" and "Open Paint **after/before** close Notepad" would execute both actions in spoken order. They were blocked on the base only incidentally, by the quote requirement. | correctness defect (latent) | Found in self-review. Alternatives and order words now go to the planner. |
| F9 | Planner deadline failures carried no phase evidence (connect, TLS, sent, headers). | diagnostics defect | Fixed with an httpx trace timeline on every call, including cancelled ones. |
| F10 | Root cause of the 8 s planner timeouts | unconfirmed hypothesis | Not reproducible from the cloud, where Gemini is blocked. Comparison with earlier runs: route 1.9–4.9 s and plan 2.5–4.5 s on 12 Dec (pre-pooling), versus 1 of 7 calls completing today. Candidates are provider latency (thinking default, about 2.7 k input tokens) or pooled-connection behaviour. The new trace line decides it on the next run. **No timeout was increased.** |
| F11 | A non-Hands exception escaping the runtime during *authorization* is reported as `outcome_unknown` | non-blocking limitation | Conservative: never retried. The runtime does not distinguish pre-dispatch failures. |
| F12 | comtypes logged "Using writeable cache directory … site-packages\comtypes\gen" although the lab directory was configured | unconfirmed (hardware) | That line is emitted at import. Existing wrappers are reused read-only. Whether *new* wrappers land in the lab is to be checked with the `Get-ChildItem` command in §9. |
| F13 | Tool guidance contradicted itself ("planner for every multi-step request" next to "use actions_json"), and did not name `app` / `percent` | correctness (prompting) | Fixed. |

Disproved or held (tests):
* per-action authorization and single-use consumption;
* serial desktop mutations and parallel independent reads;
* interruption stops before the next side effect (`superseded`, per-step truth);
* partial completion reporting;
* no retry after an unknown outcome;
* invalid, contradictory, negated or conditional requests never execute.

## 3. Research and alternatives

* Gemini documents that the model "generates structured data output that specifies the function name and suggested arguments". Arguments are proposals that the application must validate and canonicalize, not values to execute directly. Source: https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/models/function-calling and https://ai.google.dev/gemini-api/docs/function-calling
* The pinned LiveKit 1.8.3 `function_tool` passes `actions_json` through as a string. The JSON shape inside it is therefore a model convention, not schema-enforced, so names and types must be canonicalized server-side.
* httpx request extensions (`trace`) expose httpcore connection, TLS, send and response-header events without new dependencies: https://www.python-httpx.org/advanced/extensions/

| Option | Assessment |
|---|---|
| Patch the quote check (normalize punctuation and conjunctions) | Still depends on model wording and script. It fails on paraphrase. |
| Typed per-action JSON schema in the Live tool (array of objects) | Better shape enforcement, but changes the realtime tool contract and enlarges every Live turn's context. Canonicalization is still needed. Deferred. |
| Second model call to verify | Re-introduces the cloud path that is timing out. |
| **Selected: transcript-derived binding.** Canonicalize each proposal with the operation's own typed contract. Resolve references only from verified context. Bind each clause, in spoken order, to the proposal the deterministic grammar derives from that clause. | Independent of model quoting, ordering and parameter naming. Keeps semantic safety (operation and every value re-derived from the user's words). No new dependency, no app-specific workflow. The model's role is reduced to deciding *that* actions are wanted and which references apply. |

## 4. Implementation (changed files)

| File | Change |
|---|---|
| `voice/hands_proposals.py` | `canonical_parameters()` (aliases and number forms via the typed contract, before everything else). The quote is optional, diagnostics only. `bind()` gives order-independent, transcript-ordered clause binding. `explain_corroboration()` reports `no_parse`, `operation_mismatch` or `parameter_mismatch` with the derived keys. Order and choice words go to the planner. Fillers are stripped before target insertion. |
| `voice/hands_goal_tools.py` | Uses the above. Model-filled follow-up targets must match verified context. Question utterances only admit read-only actions. Lab diagnostics via `JARVIS_HANDS_DIAGNOSTICS=1`: stage, category, action index, received and expected parameter names, evidence category, derived operation and keys, clause count and word counts. Never user words or values. |
| `voice/execution_context.py` | A missing optional entity is not a reference. |
| `voice/hands_canonical_commands.py` | Hindi "now" and polite-subject fillers; Devanagari open/close spellings. |
| `voice/hands_latency_tool.py` | Consistent multi-action guidance; parameter names; evidence optional. |
| `hands/provider_adapters.py` | Per-call phase timeline (`tcp_ms`, `tls_ms`, `sent_ms`, `headers_ms`). "Call ended without a response" log on cancellation or error. |
| `tools/windows/*` | The launcher enables diagnostics in the lab only. |
| Tests | `tests/test_multistep_execution.py` (new, 42: Windows reproductions, the generic acceptance set, adversarial cases, interruption, partial completion, rate limit, diagnostics, a real-OPA governed path, and provider phase evidence against a real slow HTTP server). Two expectations in `tests/test_generic_hands_intelligence.py` moved from "quote rejected" to "admission + corroboration rejects", justified in place. |

## 5. Before and after

* `tests/test_multistep_execution.py` on the base source: **22 failed**, 18 passed. The 18 that passed were the adversarial cases, which the base rejected for the wrong reason (missing quotes).
* On the candidate: **42 passed**.
* Full suite with real OPA 1.0.1: **5,235 passed, 16 skipped**. The base was 5,194, all new tests. `ruff check` and `ruff format` are clean.

## 6. Performance (cloud CPU, simulated effectors)

* Before, on Windows: each of the three requests below fell back to the planner, failed at an 8–11 s deadline and executed nothing.
* After, in the cloud, from tool call to verified result with simulated actions:

| Request | p50 | p95 | Planner calls |
|---|---|---|---|
| Mute and open Notepad | 3.1 ms | 4.4 ms | 0 |
| Open calculator then close calculator | 2.8 ms | 4.0 ms | 0 |
| "Abhi 30% kar do" follow-up | 3.2 ms | 4.1 ms | 0 |

* On Windows, the native action costs from the log apply on top of these: open about 260–300 ms, close about 80–160 ms, audio about 110 ms, plus Hello once per session. This is **hardware-dependent**.
* Successful planner calls now log two extra phase fields; the cost of recording them is negligible.

## 7. Remaining limitations and deferred items

| Item | Class |
|---|---|
| Planner deadline root cause (F10) | hardware or provider; the next run's trace decides |
| Elliptical clauses ("open Calculator and Notepad"), increase/decrease and "do that again" without a value | planner path (limitation) |
| A Devanagari app *name* ("नोटपैड") in a Live proposal is not equal to "Notepad" | planner path; the whole-utterance canonical path still handles it |
| Polite questions that are commands ("Notepad khol doge?") | planner path (limitation) |
| Authorization-phase exceptions reported as unknown (F11) | non-blocking |
| A typed `actions` array in the Live tool schema; route-call thinking level from benchmark evidence; hint-assisted routing | deferred enhancements |
| V1 research authorization; native Chrome | separately deferred blockers (untouched) |

## 8. Windows acceptance (one session)

Diagnostics are on automatically in the lab. Speak, waiting for each reply:

1. "Set volume to 50%" → "Okay. Abhi 30% kar do." → "Okay. Abhi volume 40% kar do."
2. "Notepad open karo" → "आप क्लोज कर दो" (or "ab close kar do").
3. "Okay, now mute and open Notepad." → "Unmute and close Notepad."
4. "Open calculator then close calculator."
5. "Open Calculator and open Notepad" → "Close Notepad and open Paint" → "Close Paint and close Calculator".
6. "Set volume to 30% and brightness to 50%."
7. Negative checks:
   * "Open Notepad or open Calculator";
   * "Don't mute and open Notepad";
   * "Open Paint after close Notepad".

   These must not execute directly.
8. One request expected to use the planner: "Open Calculator and Notepad". It may time out; the log must show `Hands provider call ended without a response … sent_ms=… headers_ms=…`.

Pass criteria:
* steps 1–6 execute in the spoken order;
* each logs `Hands live proposal admitted` or `Hands canonical command`, with no planner call;
* zero wrong, reversed or duplicate actions;
* every rejection has a `Hands proposal diagnostic` line;
* every planner failure has a phase line.

## 9. PowerShell (launcher extracted from the candidate commit)

```powershell
$repo = "E:\Jarvis\App"
$branch = "claude/multistep-execution-20261213"
git -C $repo fetch origin $branch
if ($LASTEXITCODE -ne 0) { throw "Fetch failed" }
$c = (git -C $repo rev-parse FETCH_HEAD).Trim()
$lab = "E:\Jarvis\Temp\multistep-20261213"
New-Item -ItemType Directory -Force $lab | Out-Null
$launcher = Join-Path $lab "Start-JarvisPracticalAcceptance.$($c.Substring(0,8)).ps1"
git -C $repo show "${c}:tools/windows/Start-JarvisPracticalAcceptance.ps1" | Set-Content -Encoding UTF8 $launcher
if ($LASTEXITCODE -ne 0) { throw "Extraction failed" }
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force
& $launcher -Commit $c -LabRoot $lab -RunLabel multistep
& $launcher -Commit $c -LabRoot $lab -Report
Get-ChildItem "$repo\.venv\Lib\site-packages\comtypes\gen" -File |
  Where-Object LastWriteTime -gt (Get-Date).AddHours(-3)
```

## 10. Go / No-Go

* **Go** for the Windows session above. The two observed multi-step failures and the follow-up failures are reproduced and fixed through the real governed path, with real OPA, and invalid requests still never execute.
* **No-Go** for merge until:
  1. that session passes;
  2. the planner timeout cause is identified from the new phase evidence (a fix to the planner path, if needed, comes after that evidence);
  3. the separately deferred blockers (V1 research authorization, native Chrome) are resolved.
