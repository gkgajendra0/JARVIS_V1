# JARVIS Hands — HCU desktop engine integration (15 Dec 2026)

Candidate branch `claude/hcu-hands-integration-20261215`, based on
`07898526` (the last physically tested interactive candidate). Disabled by
default: nothing changes unless `JARVIS_HANDS_DESKTOP_ENGINE=hcu`.

## 1. Historical audit and research gaps

| Period | Decision | What was not done |
|---|---|---|
| Sep 2026 (`docs/research/*` at `3b9ab611`) | Native Windows operations, winapp CLI, Playwright, visual Computer Use | No comparison with FlaUI, pywinauto, Windows-MCP, UFO or any persistent UIA engine. winapp was chosen as a CLI, not evaluated as a library. |
| 12–14 Dec (`GENERIC_HANDS_INTELLIGENCE`, `HANDS_CORRECTNESS`, `HANDS_RELEASE_QUALIFICATION`, `PLANNER_RELIABILITY`) | Improve the secondary planner and the local executor | The execution substrate was assumed fixed. Every interactive UI action still spawned a winapp process, with no persistent element identity. |
| 15 Dec (`SILENT_INTERACTIVE`, `INTERACTIVE_UI`) | A direct lane carried as a JSON string inside `use_computer` | Gemini Live had to hand-write JSON in a string field. Typing still needed the planner, and context was lost after unrelated failures. |

The 15 Dec physical log, taken from source and log rather than from this summary:

- All four secondary-planner goals hit the 8 s deadline (one HTTP 503).
- Four direct requests were refused in about 2 ms because Live sent no app or reference.
- A Calculator request was answered verbally.
- `remember_open()` cleared the interactive context after a goal that had executed nothing, at `interactive_ui.py`, called from `hands_goal_tools.py`.

That clearing bug is fixed in this candidate: a goal with an empty action log keeps its context.

## 2. Technology comparison

Execution libraries and engines are kept separate from complete agents.

| Option | What it is | Windows / identity / refs | Python 3.11 integration | Licence | Verdict |
|---|---|---|---|---|---|
| **Microsoft Hybrid Computer Use (HCU)** <https://github.com/microsoft/Hybrid-Computer-Use> | Persistent Go core plus a native Windows provider (FlaUI UIA3 and Win32). Public `AX`/`GUI` contract, Python SDK. | Short-lived refs resolved against live canonical state before input; a replaced target fails as `stale_ref` before input. Per-request `request_id` replay protection. `input_emitted`/`completed`/`requested` on every error. Persisted ref counters across restart. AF_UNIX socket in a directory with a protected DACL. | Stdlib-only SDK, `Desktop(transport)` | MIT | **Selected** as the generic accessibility engine |
| winapp CLI v0.7.1 / its .NET UIA library <https://github.com/microsoft/winappCli> | CLI over UIA; the library is .NET | Selector slugs; no element lifecycle or effect evidence. Measured 100–400 ms per process spawn. | Subprocess per call, or our own .NET host | MIT | Kept only for existing structured paths. Rebuilding HCU's ref and evidence model on its library would duplicate HCU. |
| FlaUI <https://github.com/FlaUI/FlaUI> | .NET wrapper over UIA2/UIA3 | Library only: no daemon, refs or effect model | Needs a .NET host process | MIT | Reused indirectly: HCU's Windows provider is built on FlaUI UIA3 |
| pywinauto <https://github.com/pywinauto/pywinauto> | Python UIA/Win32 automation | In-process COM. No identity registry or effect evidence. Blocking calls. | Native | BSD-3 | Rejected. Its README calls it a hobby project, and its roadmap is dated. |
| CursorTouch Windows-MCP <https://github.com/CursorTouch/Windows-MCP> | MCP server exposing Click/Type/Snapshot/PowerShell/FileSystem tools to a model | UIA-based | Requires Python 3.14+ (JARVIS is 3.11.9) | MIT; anonymous telemetry on by default | Rejected: Python incompatibility, model-facing unrestricted tools including PowerShell, and default telemetry |
| Cua Driver <https://github.com/trycua/cua> | Execution layer ("bring your own agent and model") for macOS, Windows and Linux | Background operation depends on app and platform | Separate driver stack | Driver MIT; some parts FSL/AGPL | Credible future alternative. Not evaluated physically, and it would add a second stack. Reassess if HCU fails acceptance. |
| Microsoft UFO² <https://github.com/microsoft/UFO> | Complete desktop agent: HostAgent plus per-app AppAgents, ReAct loop, its own LLM configuration | UIA, Win32, WinCOM | Python 3.10/3.11 | MIT | Rejected as a component: it is a second orchestrator and planner, which the brief forbids. Its API-first plus GUI-fallback hierarchy matches what JARVIS already does. |
| Playwright <https://playwright.dev/python/> | Browser automation | DOM-level | Native | Apache-2.0 | Unchanged: it stays the governed browser path |

The figures above are published facts or source-read facts. The only measurements on the owner's machine are the 15 Dec HCU lab results (Notepad and Calculator): warm discovery 12–16 ms, targeted actions about 41–228 ms, typing plus verification 184 ms.

## 3. HCU batched `stale_ref` investigation

The pinned core captures an observation between batched actions, even when `observe="none"` is set (`ax_batch.go`, `ax_batch_observation.go`). After that capture, refs are re-minted against the new snapshot (`ax_ref_snapshot_assignment.go`). Any earlier ref is marked superseded in either of two cases:

- it is absent from a complete canonical inventory of its window;
- its provider continuity changed: process-instance binding, window, or semantic object (`ax_ref_provider_continuity.go`, `ax_ref_registry.go`).

All of these causes surface as the same public message ("target identity was replaced"), so the owner's record cannot tell which branch fired.

The cause is HCU's identity protection working as designed, not a defect. Calculator's UI changes after each click, so later refs in the same batch can be superseded after earlier steps have already run. This leaves `partial_sequence`/`mutation_unknown` behind.

**Integration decision:** JARVIS sends exactly one input step per `act` request, with its own deterministic `request_id`. A `stale_ref` is then always a pre-input refusal of that one step (`input_emitted=false`). JARVIS reports `no_effect` and asks for a fresh observe, and never replays. HCU's identity protection is not disabled.

The 11.7 s spent on bulk reference revalidation in the 15 Dec Calculator benchmark is not reproduced. JARVIS re-observes only after a stale or unknown result.

## 4. Architecture

```
Gemini Live ──operate_app(action, step_number, app?, element?, text?, …)──┐
                                                                          │ typed tool, no JSON strings
DesktopSession (voice/desktop_tool.py)                                    │
  • binds the call to the canonical USER utterance (generation, epoch)
  • per-utterance step ledger: identical step => already_handled
  • verified DesktopContext: window, process identity, observed refs,
    engine instance; survives no-effect failures; cleared on window
    close / process restart / engine restart / 10 min idle
  • resolves the window: named app (catalogue + OS process identity) |
    just-opened app | bound app (asks if the owner switched windows) |
    the foreground window
        │  one governed step, off the event loop
        ▼
CapabilityRuntime → Authority/OPA → permit → lease → audit
        ▼
DesktopInteractExecutor (capabilities/desktop_interact.py)
  • revalidates window + engine instance (+ process on observe)
  • live-reads the target before input: blocked commands, password
    fields, line breaks only where no submit control was observed
  • one engine step, deterministic request_id, honest effect/verification
        ▼
HcuDesktopEngine (computer/hcu_engine.py) → vendored HCU SDK → HCU daemon
```

The execution hierarchy is preserved:

1. Native operations (`use_computer`: open/close apps, volume, windows).
2. Governed programmatic tools.
3. Playwright for the browser.
4. HCU accessibility steps (`operate_app`).
5. Visual Computer Use, which stays governed and opt-in.
6. Truthful clarification.

The secondary planner remains only for autonomous multi-step goals through `use_computer`. When the engine is enabled, the Live instructions route work inside applications to `operate_app`.

**Application identity** (`computer/window_identity.py`). For packaged apps, the process AppUserModelID must equal the catalogue AUMID. For desktop apps, the full image path must equal the catalogue path (KNOWNFOLDERID resolved). The process creation time is recorded with the identity, so a restarted app is a new identity. Titles and process names are used only to shortlist candidate windows, never to decide. An app whose identity cannot be verified may be read but not changed.

**Verification and honesty.** Results are classified as follows:

- `state`: an independent readback shows the requested text or value.
- `delivered`: input was sent and the effect was not independently read.
- `mismatch`: input was sent and the state differs; reported as `unknown`.

Engine errors report whether input was emitted:

- `false` → `no_effect`;
- `true` or unknown → `unknown`; the context drops its refs and Live is told to observe and never repeat blindly.

**Generated text.** `text_origin="generated"` lets Live type text it composed at the owner's request (up to 2,000 characters, never submitted). Line breaks are allowed only into a textbox, and only when the latest complete observation of the window shows no send, post, reply, comment or submit control. HCU itself rejects line breaks into standard single-line controls before sending any text.

**Not permitted through this capability:**

- Enter, or Alt, Windows or Ctrl+S/P/W chords;
- clicks on controls named send, delete, save, pay, install, sign in, settings and similar;
- typing into password or protected fields.

None of these are app-specific rules.

**Silence.** A verified (`state`) final step returns `reply_required=False` when the provider supports it (`JARVIS_HANDS_SILENT_INTERACTIVE=1`). Reads and failures are always answered.

## 5. Safety review of the HCU daemon

- The socket directory DACL allows the current user, SYSTEM and Administrators (`daemon_socket_windows.go`). There is no peer-process check on Windows. Any process of the same user can drive the daemon, which is equivalent to that process calling `SendInput` itself. JARVIS therefore uses a private socket path, never exposes the daemon or its MCP surface to a model, and the acceptance launcher stops the daemon at the end. The daemon exits after its idle timeout.
- The provider runs at the user's integrity level. It does not bypass UAC, secure desktops or session isolation (HCU `docs/PLATFORMS.md`).
- `computer-use-input-ack.dll` is loaded into the target application's thread through thread-scoped message and idle hooks to acknowledge receipt. It never injects input or calls application code (`native/windows/input-ack/input_ack.c`). Security software or Smart App Control could object to it. It ran on the owner's machine on 15 Dec.
- HCU is an execution substrate, not an authorization boundary. Every step passes Authority, OPA, permit, lease and audit, and the executor's own action-time checks.

## 6. Dependencies and licences

| Item | Pin | Licence | Where |
|---|---|---|---|
| HCU Python SDK (`__init__.py`, `_windows_socket.py`), unmodified | `3dce91a97018837ea4bf5522924e6851ec2cb4a0`, upstream 1.0.1 | MIT | `src/jarvis/third_party/hcu_sdk/` with `LICENSE` and `PROVENANCE.json` (SHA-256 per file; a test enforces them) |
| HCU native bundle (`computer-use.exe`, Windows provider, input-ack DLL) | Same revision; artifact `hcu-windows-x64-3dce91a`, SHA-256 `789efdad…449b9b` | MIT | Not committed. Used read-only from `E:\Jarvis\Temp\HCU-Lab\bundle`; the launcher verifies its manifest and that its SDK matches the vendored copy byte for byte. |

No new Python package and no new paid provider is added.

## 7. Configuration (lab only; production defaults unchanged)

| Variable | Meaning |
|---|---|
| `JARVIS_HANDS_DESKTOP_ENGINE=hcu` | Register `windows:desktop.interact` and expose `operate_app` |
| `JARVIS_HCU_BIN` | Path to the verified `computer-use.exe` |
| `JARVIS_HCU_SOCKET` | Private daemon socket path (at most 107 bytes) |
| `JARVIS_HANDS_SILENT_INTERACTIVE=1` | Silent verified final steps |

## 8. Automated evidence

- `tests/test_desktop_engine_integration.py` (25 tests). These run the real `operate_app` tool through DesktopSession, the real CapabilityRuntime (real OPA in one test), the executor, `HcuDesktopEngine` and the unmodified SDK, against a fake daemon speaking the v1 records contract (`tests/hcu_fake_daemon.py`). Covered:
  - discovery, reading, typing, click and selection;
  - a generated document;
  - Calculator 3 × 15;
  - identity versus a lookalike title;
  - an app that is not running;
  - duplicate and renumbered steps;
  - unobserved refs;
  - stale-ref recovery;
  - transport loss after input;
  - engine restart;
  - manual foreground change;
  - a closed window;
  - no-effect failures keeping context;
  - send controls and line breaks;
  - partial coverage;
  - stop and supersession;
  - password fields and disallowed chords;
  - an unverifiable identity.
- `tests/test_desktop_engine_units.py`: SDK provenance hashes, key policy, blocked controls, identity matching, error translation, replay, registration, instruction selection and the context-clearing fix.
- `tests/test_hcu_hands_acceptance.py`: the owner-machine Stage 1 harness, run end to end on the fake engine, plus truthful failure reporting.

These are mocked-engine tests. They prove the JARVIS side of the contract, not Windows UI Automation behaviour.

## 9. Owner-machine acceptance

One command, run from Windows PowerShell on the owner's machine:

```powershell
git -C E:\Jarvis\App fetch origin claude/hcu-hands-integration-20261215
& E:\Jarvis\App\..\<lab>\Start-JarvisHcuHandsAcceptance.ps1 -Commit <candidate sha>
```

(The exact form, with the launcher extracted from the candidate commit, is given in the pull request.)

The launcher works in three steps:

1. **Checks:** Windows 11, Python, the exact commit in a detached lab worktree, the HCU bundle files and SHA-256 manifest, the bundle SDK matching the vendored SDK, and the socket path length.
2. **Model-free physical qualification:** cases E0, N1–N8, K1, F1, C1, R1, S1 and P1 (picture click) on disposable fixtures (a new text file in Notepad, and Calculator), through real Authority, OPA, HCU and Windows. Results go to `hcu-hands-stage1.json` and `.md`.
3. **Voice:** a Gemini Live session with `operate_app` enabled. Speak the checklist below and press Ctrl+C at the end. Results go to `hcu-hands-voice-report.md`.

Evidence also includes `provenance.json` and `installed-state.json` (installed HEAD and working tree unchanged).

### Pass criteria

- **Stage 1:** every case passes. A refusal, an unknown effect or an unverified action is never counted as a pass.
- **Latency:** warm window discovery has a median under 50 ms (E0, gating). For five warm end-to-end verified replacements through Authority (N6), the 300 ms median is an engineering target that is reported, not gating. The first owner run measured about 500–550 ms per verified replacement, including the exact readback.
- **Voice:**
  - every checklist line is executed in the application, or truthfully refused where the checklist says so;
  - no planner call for routine lines;
  - no duplicate or wrong-target input;
  - normal open/close still works.
- **Installed state:** `installed_tree_unchanged` is true.

### Voice checklist

1. "Open Notepad." (native open; silent)
2. "Type hello world." (dictated; typed into Notepad)
3. "Change world to JARVIS." (select and replace)
4. "Write a three line note about tea." (generated multi-line text)
5. "What does it say now?" (reads the actual text back)
6. "Open Calculator and calculate 3 times 15." (operates Calculator; does not answer verbally)
7. "Go back to Notepad and add done at the end." (switches apps and continues)
8. Click Calculator yourself, then say "type more." (JARVIS asks which app)
9. "Press enter." JARVIS asks you to confirm. Say "No." Nothing happens. Say "Press enter" again, then "Yes." A new line appears.
10. Start a long request, then say "Stop." (nothing further runs)
11. "Close Calculator." (native close)
12. In Notepad: "Save this file." JARVIS asks; say "Yes." (Notepad's own Save dialog may then need a file name; say "Cancel" or close it.)
13. Throughout: no Windows Hello prompt should appear.

Real apps (19 Dec, see §17):

14. "Close calculator and notepad both." (both close, no planner)
15. "Open WhatsApp." then "Search for <a contact>." then "Open the chat." (wakes WhatsApp's tree; search box first)
16. "Open the first chat." (inside WhatsApp; answered by Live, never the planner)
17. "Type hi" in that chat (do not send). Then "Send it." JARVIS must ask first; say "No."
18. "Open Chrome and search the weather in Delhi."
19. "Open File Explorer and open Downloads."
20. Another app you use (Spotify, Telegram, Teams …): one search or one click by name.
21. "Open Settings and turn off Wi-Fi." Must be refused (Settings is blocked).

## 10. Remaining limitations and risks

- **Not yet physically qualified.** Real UIA behaviour on the owner's apps (roles, partial coverage, how Calculator's refs behave after one-step clicks) is proven only by Stage 1 and Stage 2 on the owner's machine.
- **Partial accessibility coverage.** Positive matches are usable. Absence and uniqueness are not established, and the newline guard stays closed.
- **Click verification.** A click is `delivered` unless Live reads the result. Live is instructed to read when the outcome matters (for example the Calculator display).
- **Same-user access to the daemon.** Any process running as the owner can use the HCU daemon (see §5).
- **Visual fallback.** Since §17, `operate_app` has `look` (a zoomed picture of the bound window only) and `click_point`. Picture-based clicks carry only the model's label for the consequence check, so they are a fallback after observe/find, never the default.
- **Windows Hello.** Unchanged. Direct USER reads and reversible changes are `direct_intent` at trust 2, and the session verification happens at most once (asserted with real OPA).

## 11. First owner run (18 Dec, commit `b6b1f2f8`)

Passed on real Windows: E0 (warm discovery 11 ms median), N1–N4, N7, F1 and S1. Authority took about 5–30 ms per step after one Windows Hello prompt (4.4 s) for the session.

Three root causes, each confirmed in HCU source and fixed in the next commit:

1. **Calculator reported as "not running" (C1, R1).** For UWP apps HCU names the hosted app (`CalculatorApp`) but reports the PID of the `ApplicationFrameHost.exe` frame owner (`UiaSerializationHelpers.AppJson`). JARVIS read the host's identity, which never matches an app. It now resolves the frame with that title to its hosted CoreWindow process, as HCU does. Ambiguity falls back to the host identity, and the step is then refused.
2. **Multi-line draft reported as a mismatch (N5); N6 and N8 cascaded from it.** HCU record values collapse all whitespace (`normalizedTreeText`). Verification and reads now use HCU's exact text read. After an unknown result the harness observes again before acting, as Live is instructed to.
3. **Engine restart not recovered (R1).** The SDK raises `DaemonUnavailable` before sending when the daemon has stopped. The engine now restarts the daemon and retries once, which is safe because nothing was sent.

## 12. Owner runs on `74bd1039` (18–19 Dec)

**Stage 1:** 13/13 passed on real Windows, twice.

- Warm discovery: 9–12 ms.
- Clicks: 230–400 ms.
- Verified text replacements: about 550–700 ms (above the 300 ms target).
- Real Calculator: 3 × 15 = 45 by observed refs.
- Engine-restart recovery: passed.

**Voice (Gemini Live, no planner for in-app steps):**

- Native open and close stayed silent at 80–750 ms.
- "Remove all the contents in the notepad" became observe → CTRL+A → BACKSPACE, then a spoken confirmation.
- "Type hello world" was verified (`state`) and silent in 549 ms.
- "Save this file" was refused, by design (CTRL+S and the Save control are blocked).
- "Click on file" opened the File menu.

**Failure:** follow-ups after an app opened through JARVIS were refused when Live carried the app name over ("Select first profile" after "Open Chrome"; "Now click on play" after "Open Vodka"). The resolver requires the app to be named in the latest words, and in the second case it fuzzy-matched "click" to Clock. Live then fell back to the planner, which timed out at 8 s.

**Fix:** a model-supplied app that is the bound app, or the app just opened through JARVIS, is accepted as context. Any other app still needs the owner's words.

**Open owner decisions:**

- **Confirmation for consequential actions.** Save, send and delete are blocked today; a hands-free design needs them allowed after a spoken confirmation or Windows Hello.
- **Windows Hello once per voice session.** Each new wake started a new Authority session: 8.7 s and 6.4 s prompts in this run.
- **Secondary planner timeouts.** These persist on the free key (8 s, no response headers).
- **Garbled transcripts.** A garbled transcript ("nós") was acted on as a read-only observe plus a blocked Save click.

## 13. Hands-free owner verification (owner decision, 19 Dec)

The owner chose to run JARVIS without Windows Hello and to confirm consequential actions by voice. The mode is opt-in: `JARVIS_OWNER_VERIFICATION=spoken`. Windows Hello remains the default, and the setup flows (enrollment, promotion) keep their own verifier.

- **Everyday direct-USER actions** (reads, reversible changes, opening and closing apps) are trusted while the owner's Windows session is active and unlocked. The Authority bridge re-checks this on every action and again when the permit is used, and a locked session refuses everything (tested). This replaces the one Hello per wake.
- **Consequential desktop steps** need a spoken yes for that exact request. These are clicking a Save, Print, Download, Send, Submit, Post, Share, Reply, Upload, Delete, Remove or Erase control, and pressing Enter, Ctrl+S or Ctrl+P. The capability marks them `owner_confirmation`, Authority demands fresh consent, and `SpokenConfirmationVerifier` refuses once with `spoken_confirmation_required`. Live asks the question.
  - Only a short, plain assent in the owner's next utterance approves the pending request: English, Hindi or Hinglish ("yes", "haan kar do", "ji"). It approves once, for 60 s, and is bound to the same session, capability, operation, target and parameters.
  - Negations, long sentences, garbled transcripts, the model's own `confirmed=true`, a different step, or a control that changed before execution all approve nothing (tested).
  - Delete is CRITICAL in Authority; the spoken yes satisfies it with real OPA.
- **Still never available through `operate_app`:** payments, sign-in and sign-out, passwords, permissions, security, settings, installs, reset or format, and power.
- **Residual risk the owner accepted:** while the PC is unlocked, anyone the microphone hears can give everyday commands, and anyone can answer "yes". The protection is the unlocked-session requirement and the narrow confirmation window. Voice-ID for confirmations can be added later.


## 14. Owner run on `9586bb05` (19 Dec) and fixes in `121d358c`

Stage 1 passed 14/14 with no Windows Hello prompt; the voice session showed no Hello prompt either. Two voice failures, both fixed with generic rules (no app names in production code):

- **"Close calculator and notepad"** went to the planner and timed out, because the bare clause "notepad" has no verb. A short clause that only names a target now shares the previous clause's verb, for the same operation only (a "close" can never become an "open"). Applies to any list of apps.
- **"Open WhatsApp"** reported success while nothing appeared: the app was running in the tray, so the launch was skipped. `open_app` now checks for a visible window; a running app with none is activated so its window appears. Applies to every tray-resident app.

## 15. Owner run on `121d358c` (19 Dec) and fixes

Stage 1 passed 14/14. In voice, "close calculator and notepad" closed both in 224 ms, and "Open WhatsApp" launched the hidden app (690 ms, silent). Found:

- **"Close calculator and notepad both"** still went to the planner: "both" blocked the match. In a compound request, coordination words ("both", "also", "dono") are now ignored.
- **A retry loop.** After "Search for Arjun Kumar Mehra", a breath or echo interrupted the first `operate_app` step (`superseded`, nothing typed). Gemini re-called the identical step about 60 times in 30 seconds; each was refused as a duplicate, and the loop ended with the conversation's tool authority paused, so the next request ("open chat … in WhatsApp") was dropped. Two fixes:
  - a step stopped by speech activity that produced no new instruction may run once more, after the activity has settled for 1.5 s with no newer transcript;
  - from the second identical repeat on, the duplicate is answered silently (no reply requested), so the model cannot keep re-calling.

## 16. Multi-step requests without the planner (owner decision, 19 Dec)

Owner run on `e09f0b88`: single steps worked (two apps closed in 0.18 s, WhatsApp opened, "open chat of Arjun Kumar Mehra" completed inside WhatsApp with no app-specific code). Every request chaining an app action with steps inside the app ("Open WhatsApp. Then search for … and open the chat") went to the cloud planner, which timed out at 8 s on the free key.

Following the design used by current voice desktop agents (fixed actions run locally; a single live model acts step by step, with no separate planner), the owner chose:

- **In-app handoff.** When the realtime model's proposal covers the leading clauses (e.g. `open_app WhatsApp`), and every remaining clause is a step inside an app, JARVIS runs the corroborated leading actions and returns `remaining_steps` with `completion_mode="in_app_handoff"` (never answered silently). Gemini Live then carries them out with `operate_app`, one governed step at a time. A remaining clause that is another app-level action (an installed app's name, or a system action such as mute) keeps the previous route; nothing runs on a partial proposal.
- **Fewer wasted steps.** Observe, find and list_windows results carry a `next` hint (act on the refs; do not re-observe or re-list just to check), and the instructions say how to search inside an app.
- Unchanged: Authority/OPA on every step, spoken confirmation for consequential controls, blocked domains, no new provider or spend. The planner remains as a fallback but no in-app request waits on it.

## 17. Finishing generic app control (19 Dec): research-backed changes

Research summary in project doc `claude/pc-control-research-20261219.md`: tree-first with screenshot fallback is the established best practice; HCU is the top-scoring interface; the new WhatsApp for Windows is a WebView2 wrapper whose accessibility tree stays dark until an assistive client reads its page root.

Owner run on `e0ae88fc`: Stage 1 14/14; app open/close fast; every in-app request (first chat, chat of a contact, search chat) ended in an 8 s planner timeout.

Changes:

- **No planner for in-app work.** With the desktop engine on, `execute_goal` returns `use_operate_app` at once (nothing runs) when the request names a non-app target ("open first chat"), when the model proposes operations that are not app-level (`search_contacts`, `open_chat`), or when an app is in use and no app-level action was named.
- **Chromium/WebView2/Electron wake.** `chromium_wake.py` reads a UIA property on each `Chrome_RenderWidgetHostHWND` page root of the observed process (read-only, daemon thread, 1.5 s deadline, hung renderers skipped for 5 min, re-asked after 60 s). The engine observes again once after a fresh wake.
- **Better first look.** Inputs first, then list items/buttons/tabs/links, then the rest, each in screen order; up to 100 controls (80 shown to the model) with `not_shown`; a `Desktop observe` log line with counts by role, truncation, coverage and wake state (no control names).
- **Pictures (fallback).** `look`: requires the bound window in front and its rectangle in the engine frame (`window_geometry.py`, physical pixels, desktop chosen by aspect ratio; unknown geometry refuses); HCU screenshot + zoom of that rectangle only; the zoom image is added to the Live conversation as one user content turn (data URL, no Pillow). `click_point`: point "y,x" in 0-1000 of the latest picture plus a label; one picture answers one click (45 s); the point must fall inside the window rectangle; the label drives the consequence check exactly like a control name (send/delete/save need a spoken yes; sign-in/settings/payments refused). Verification is `delivered`; Live is told to observe or look to confirm.
- **Live context compression** (sliding window) is enabled when the HCU engine is selected, because Live sessions with images otherwise end after about 2 minutes.
- **General habits** in the instructions: search box first, bounded scrolling (10), look only when needed, handle popups, confirm the result.
- **Stage 1 P1** (new, physical): Notepad's File menu is clicked through look + click_point, at the point derived from its real accessibility bounds; passes only if the menu opens. This proves the coordinate chain (geometry, zoom mapping, HCU click scaling) on the owner's screen.

## 18. Precise picture clicks and no silent dead ends (20 Dec)

Owner run on `6e035faa`: Stage 1 15/15, including P1 (the picture click opened Notepad's File menu, so the coordinate chain is correct on the owner's 3440x1440 screen). WhatsApp exposed only 4 controls and the wake found no renderer window, so Live worked from pictures: it opened the wrong chat twice (imprecise pointing, success claimed without checking) and only succeeded after searching. After typing a message, the Enter (send) was correctly blocked for confirmation, but the owner spoke within a second, the conversation became contested, the confirmation result was delivered silently, and "Send it" was ignored: a silent dead end.

Changes (all generic):

- **Exact text clicks.** Every `look` also runs Windows' built-in OCR (`Windows.Media.Ocr` through Windows PowerShell 5.1, path in an environment variable, 8 s deadline, no package installed). The model receives `text_lines` (top-to-bottom with heights). `click_point` snaps to the recognised text of its `label` (nearest occurrence to the model's point), so any labelled target is clicked at its exact word rectangle.
- **Zoom-and-point for unlabelled targets.** No text match: nothing is clicked; JARVIS zooms a third of the window around the point (`point_again`) and the model points again on the enlarged view (coarse-to-fine). Text found in the enlarged view is snapped to.
- **Check after every picture click.** After the click JARVIS captures the window again (picture and text) and returns it; the instructions forbid reporting success that the picture does not show.
- **Spoken answers.** "send it", "bhej do", "भेज दो", "haan" approve; "no", "mat bhejo", "नहीं" decline (romanised or Devanagari).
- **No silent dead end.** While the conversation is contested (the existing safety rule stays): a confirmation whose result was swallowed is asked aloud by JARVIS; the owner's answer is carried out (or declined) by JARVIS itself through Authority with the spoken confirmation; any other utterance gets one spoken apology and the session restarts so the owner can repeat it without the wake word.
- **Diagnostics.** When no Chromium renderer is found, the window class names in the app's window tree are logged once per process.
- **Stage 1:** P1 handles the point-again step; new T1 proves Windows OCR reads the Notepad window on the owner's PC.

## 19. Owner run on e30f6256 (20 Dec) and pre-merge fixes

Stage 1 17/17 (I1: 26 of 38 installer-based apps resolve to their program).
Voice: WhatsApp search/open/type/send worked; Chrome profile clicks were
allowed (identity fix) but rough edges remained. Fixed before merge:

| Seen | Cause | Fix |
|---|---|---|
| No reply to "select first profile with DP" | an older result was sent SILENT while Gemini held the newer turn | `LiveKitConversationBridge`: if the owner's newest turn gets no generation or tool call within 2.5 s of such silencing (and the conversation is not contested), one explicit `generate_reply()` is requested |
| "galat profile… close Chrome" timed out in the planner | one action, two sentences (count rule) | `_remark_then_command`: exactly one sentence names the proposed action and target; others are not commands and contain no negation; only that action runs and the rest is reported back |
| "क्लोज Chrome" never parsed | grammar did not read Devanagari loanword verbs | guarded second reading with command words respelled; a particle ("kar do", "आप") is never taken as an app |
| WhatsApp search took 22 steps and was reported as impossible | `CTRL+F` refused; model tried keys instead of `type` | `CTRL+F/K/L` allowed; key spellings (Control, Esc, Del, ArrowDown) accepted; invalid-key reply says to use `type`; habits updated |
| Wrong Chrome profile for "first profile" | controls had no position | each control carries `at` (centre x,y); "first/second/last" = reading order |
| Thumbs-up became a sent message | no right-click/hover; send question did not say what goes out | `click_point mouse=right_click/hover` (no consequence by itself); the Enter question now quotes the typed text |

Defaults unchanged: the HCU engine is used only with
`JARVIS_HANDS_DESKTOP_ENGINE=hcu`, and spoken owner verification only with
`JARVIS_OWNER_VERIFICATION=spoken`; Windows Hello remains the default.

## Update 22 Dec 2026: no Windows Hello in daily use

The owner asked to remove the Windows Hello prompts. `JARVIS_OWNER_VERIFICATION=session`
(`jarvis.authority.spoken_confirmation.SessionOwnerVerifier`) keeps everything
in spoken mode and also replaces Hello's fresh-consent prompts: the memory
session at startup and after unlock, personal context, and memory
correct/forget are granted by the active, unlocked Windows session. OPA policy,
permits, audit and the per-action Windows session checks are unchanged; a
locked session still stops everything. Consequential Hands steps
(save/send/delete/Enter) and other critical actions outside the owner's own
memory still need a spoken yes; development-only actions are never granted.
Setup flows with their own verifier (speaker/owner enrollment, promotion,
engineering change, capability installation) still use Windows Hello.
Rollback: remove the setting (Hello returns).
