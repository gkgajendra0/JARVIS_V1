# Realtime stability: independent root-cause investigation (15 Dec 2026)

Base `7bcfc770`. No earlier diagnosis was assumed. Every claim below is labelled
**confirmed** (measured or reproduced), **hypothesis** or **unresolved**.

## Evidence used

* **Physical voice log.** `acceptance-paid-hands-voice-20261215-155554.jsonl`
  (138 records), read in full; the 49 identical `QueueFull` tracebacks were
  collapsed.
* **Scripted report.** `paid-hands-qualification-20261215-155553.json`.
* **Eight earlier physical voice logs on the same machine.** 12–15 Dec,
  practical / perf / multistep / paid lab / hands-release / g09 runs.
* **Installed dependencies.**
  * livekit 1.1.18, livekit-agents 1.8.3, livekit-plugins-google 1.8.3
    (pinned), google-genai 2.22.0.
  * winapp CLI 0.7.1 (`installation.json`: microsoft/winappCli v0.7.1, sha256
    recorded).
  * The installed sources were read, not just the interfaces.

### Physical timeline (7bcfc770)

| t (s) | event |
|---|---|
| 16.10 | microphone opened (LiveKit `MediaDevices.open_input`, queue 500) |
| 26.889 | wake detected |
| 26.89 → 30.99 | `realtime_session_start` **4,099 ms**; no log line in between |
| 31.071–31.098 | local VAD speaking/listening (epoch 1) |
| 31.149 | free planner client warm |
| 31.149 → 32.452 | no log line (1.3 s) |
| 32.452 | 8 × `QueueFull` (MediaDevices capture queue) |
| 32.478 | `VAD inference is slower than realtime` |
| 32.612 / 32.804 → 34.015 | local VAD speech (epochs 2, 3); one segment |
| 32.661 | paid planner client warm |
| 35.088 | USER "open note" (generation 1, **epoch 3**) → open_app → Windows Hello 4,037 ms |
| 37.659 | USER "pad and then type hello world." (generation 2, **epoch 3**) |
| 39.222 | request 1: "superseded before executor dispatch" (not_started) |
| 39.35 | request 2 claimed, planner path |
| 40.77–40.87 | 40 × `QueueFull` |
| 40.896 | `clear_buffer` (interruption) with **no** user activity |
| 40.922 | request 2: "superseded during orchestration" (not_started) |
| 40.97 | model speaks "Nothing was changed, and the request could not be completed." |

## Confirmed defects

### D1. Microphone capture accumulated stall time as permanent latency, then dropped audio

**The overflowing queue.** It is LiveKit `rtc` 1.1.18
`MediaDevices.open_input`'s `asyncio.Queue(maxsize=queue_capacity)`; JARVIS set
`queue_capacity=500` (5 s).

* **Producer:** the PortAudio callback thread. It checks `q.full()` and then
  schedules `loop.call_soon_threadsafe(q.put_nowait, frame)`.
* **Consumer:** the `_pump` task, which awaits `AudioSource.capture_frame`.
* **Path after the consumer:** `LocalAudioTrack` → `AudioStream`. JARVIS read
  its own microphone back through this publish path, in `_route_input`.
* Only the traceback text names the queue: `Queue.put_nowait(rtc.AudioFrame…duration=0.010)`.
  No other `call_soon_threadsafe(put_nowait, AudioFrame)` exists in the
  installed packages or in JARVIS.

**Mechanism (measured with the installed native FFI, `tests/test_mic_capture.py`).**
`AudioSource` (queue_size_ms 1000) accepts 1 s of audio instantly. After that,
`capture_frame` returns exactly every 10 ms, at real time: 400 frames took 3.0 s.
LiveKit's own issue #209 confirms the Rust buffer intentionally paces at real
time. So the pump can never drain faster than the microphone produces:

| event-loop stall | resulting mic latency (stays) | backlog |
|---|---|---|
| 0.3 s | 300 ms | 0 |
| 1.0 s | 1,000 ms | 0 |
| 1.5 s | 1,501 ms | 49 frames |
| +2.0 s | 2,492 ms | 148 frames |
| queue 50, 0.8 s | 502 ms | **30 frames lost** |

* **`QueueFull` at capacity 500 proves at least about 6 s of unrecoverable
  backlog.** From 32.45 onwards in that session, wake, VAD and Gemini received
  microphone audio more than 5 s late, and lost frames whenever the loop
  jittered. Frames dropped by `if not q.full()` are not even logged.
* **This is a JARVIS integration defect.** The path is designed for publishing
  to WebRTC; JARVIS used it to read its own microphone.
* **Timer-rate alternative rejected.** If the drain ran slower than real time
  (Windows timer granularity), every run would overflow about 16 s after
  microphone open. The eight earlier runs, several minutes each, have zero
  `QueueFull`.

**Correction.** `jarvis/voice/mic_capture.py` owns the PortAudio stream.

* It runs the same per-frame WebRTC APM as `open_input` (AEC + NS + HPF + AGC,
  the same stream-delay formula).
* It stores the capture time of each frame in a bounded buffer (10 s).
* The event loop drains **everything pending** on each wake-up, so after a
  stall it catches up instead of keeping the lag.
* On overflow it drops the oldest audio, counts it and logs a rate-limited
  warning; it never raises in the audio thread.
* The APM and the render-delay estimator are registered on `MediaDevices`
  exactly where `open_input` would put them, so `open_output()` still wires
  the AEC reverse stream (tested).
* Frame timestamps are now capture time, not routing time, which is also more
  correct for the wake pre-roll boundary.

**Alternatives considered.**

* *Raise capacity again.* Rejected: it hides the drop but keeps the latency.
* *`AudioSource.clear_queue` after stalls.* Rejected: it discards speech.
* *Smaller `queue_size_ms`.* Rejected: pacing remains.
* *A separate thread or loop for the voice pipeline.* Deferred: a larger
  rewrite with no evidence that it is needed once the capture catches up.

**Regression.**

* `test_livekit_loopback_keeps_a_stall_as_permanent_microphone_latency`
  reproduces the base behaviour through the real `open_input` and the real FFI.
* `test_owned_capture_catches_up_after_a_stall_without_loss`: after a 0.6 s
  stall, latency is under 150 ms, the sequence is contiguous and nothing is
  dropped.
* Overflow and AEC-wiring tests.

### D2. A cold SDK import blocked the voice event loop at wake

* `LatencyOptimizedHandsGoalAgentTools` is built at wake. It starts the planner
  connection warm-up, which constructs the routed planner client **on the event
  loop** "while the user is still speaking".
* The first construction imports `google.genai` and the lazily loaded
  Interactions client (`google.genai._gaos`). The measurement and profile are
  for this machine (Linux, cold):
  * 1,198 ms in total, against 61 ms warm;
  * `google.genai` 823 ms; `_gaos` 698 ms.
* In the physical log, the free and paid warm-ups (31.149 / 32.661) bracket the
  `QueueFull` burst (32.452) and the VAD warning (32.478).
* **Correction:** a `planner_sdk` task in the existing startup prewarm, which
  runs off-loop before any audio starts. It imports through the approved
  adapter (`provider_adapters.prewarm_planner_sdk`). No key, client or network
  is involved.
* **Remaining cost (measured).** Windows CI measured 1,179 ms cold against
  433 ms warmed. The remaining time is per-client TLS context setup (four
  `ssl.create_default_context` / `load_verify_locations` calls) plus SDK client
  construction, which cannot be prewarmed.
* **Second correction:** the wake-time warm-up now builds the routed clients
  with `StructuredOutputModelAdapter.client_for_off_loop`. That is the
  identical cache entry, with the key (including the pooled loop token)
  computed on the loop and construction done in a worker thread.
* **Tests:**
  * a fresh-process measurement that the import cost is removed;
  * a watchdog-verified test that a 400 ms construction no longer stalls the
    loop and fills the same cache entry the planner uses.

### D3. A model-initiated Gemini generation cancelled the user's current request

**Cause.** In livekit-plugins-google 1.8.3:

1. The plugin ends a generation as soon as the model calls a tool.
2. Any later model output (speech, transcript or another tool call) therefore
   starts a new generation.
3. `RealtimeSession._start_new_generation` then emits a **synthetic
   `input_speech_started`** "to interrupt the previous audio playout".
4. `AgentActivity.interrupt()` calls `_interrupt_background_speeches()`, which
   interrupts the handle whose tool is executing.
5. JARVIS's request lease (`VoiceInvocation.is_current` requires a
   non-interrupted handle) reports "superseded during orchestration", and the
   tool result never returns to Gemini.

**Evidence.**

* **Physical:** `clear_buffer` at 40.896 with no user activity, the supersession
  at 40.922, and the model's speech at 40.97.
* **Reproduced** with the real `AgentSession`, the real `AgentActivity` and the
  real plugin session; only the websocket was scripted
  (`tests/test_gemini_generation.py`): the executing tool's handle ends with
  `interrupted=True`.
* **Upstream:** livekit/agents#8003 (open: "a model-initiated generation is not
  a user barge-in", which still applies at 1.8.8), #8925, PR #8265 (open; skips
  the event for tool continuations).

**Correction.** `JarvisGeminiRealtimeSession`, in the approved adapter
`livekit_session.py`, skips the synthetic event only for generations triggered
by model output or a tool call. Each of these is unchanged:

* the server's `interrupted` (Gemini's own VAD heard the user);
* a generation started by new user input transcription;
* `generate_reply`;
* JARVIS's local barge-in and activity epochs.

The model's speech is then queued behind the current speech, not used to cancel
it. LiveKit's scheduler moves past a handle once its generation is done, so this
cannot deadlock. Pinned to plugin 1.8.3 by a test.

**Tests:**

* base reproduction;
* the fix for model speech and for a second tool call;
* server-detected user speech still cancels;
* new user transcription still cancels.

### D4. One utterance, two executable requests

* Both transcripts carry **activity epoch 3**. The epoch advances only on a local
  VAD speech onset, so local VAD (250 ms minimum silence) heard one continuous
  utterance, which Gemini (800 ms) finalized as two turns.
* The first request was admitted as soon as it was claimed and reached Windows
  Hello. Nothing could recognise it as a fragment.

**Correction** (`hands_goal_tools.py`, generic, no grammar):

* **Hold an unfinished utterance.** A transcript finalized while local VAD still
  reports the owner speaking is held until the speech ends plus one provider
  endpointing window (800 ms + 400 ms). The hold is bounded at 3 s of continued
  speech, after which behaviour is as before. If a newer transcript arrives
  meanwhile, the held request is superseded before anything runs, including
  Windows Hello.
* **No cost for completed utterances.** When local VAD has already ended (the
  normal case), there is no hold. This is tested.
* **Join fragments of one activity.** The newest request's goal joins earlier
  transcripts of the **same activity epoch** whose requests never ran: they were
  superseded and not_started, still pending under the execution lock, or never
  claimed. The join is limited to a 12 s window.
* **Never joined:** anything that executed, a stop, or another epoch.
* The canonical conversation history is not rewritten.

**Tests** (`tests/test_utterance_admission.py`):

* the exact 7bcfc770 order;
* a mid-speech hold followed by a join;
* an executed fragment, a separate activity and a stop are each never joined;
* no hold for a completed utterance;
* the bound.

## Hypotheses and unresolved questions

* **H1. What blocked the loop in the physical run.** It is **unresolved**.
  * D2 is a confirmed stall source in the 31.15–32.45 window.
  * The 4.1 s first session start is unexplained. On Linux its blocking part is
    113–159 ms (pydantic schema generation in `_build_connect_config`); the
    connect itself is async.
  * Earlier first starts took 2.1–2.5 s with no overflow.
  * The **event-loop watchdog** (`loop_watchdog.py`, on by default) will report
    each stall of 200 ms or more with its stack in the next physical run.
* **H2. Why Gemini split mid-word at "note|pad".** This is a **hypothesis**:
  * During a loop stall no audio is sent, so Gemini sees a wall-clock gap.
  * Google's guide treats pauses of more than 1 s as stream pauses
    (`audioStreamEnd`); whether its server VAD counts a delivery gap as silence
    is undocumented.
  * With D1 and D2 fixed, gaps are shorter and are followed by catch-up. D4
    covers any split that remains.
* **"VAD slower than realtime."** LiveKit measures one 32 ms window, including
  the wait for the event loop after `run_in_executor` (threshold 200 ms). It is
  consistent with a loop stall; executor or CPU contention was not measured.
* **winapp 0.7.1 element JSON.** The binary has a `selector` member;
  Microsoft's docs define the selector as a unique AutomationId or a slug. The
  real Notepad output is captured by Stage B (raw `ui inspect --json` per case,
  plus a read-only `ui get-value` check of every extracted selector).
* **Scripted g09 (2/3).** The planner, given only `open_app` succeeded and no UI
  elements, invented a selector. Grounding refuses it (`ungrounded_ui`), and
  production then observes. In voice, JARVIS now observes proactively after a
  verified open, but the planner-only harness does not. Left as an honest "NO";
  Stage B t02 is the physical check.

## Performance (measured)

* **Base physical run:**
  * wake to active session: 4,102 ms;
  * Windows Hello strong verification: 4,037 ms (open_app; required by
    policy, unchanged);
  * transcript to final: 1,074 ms;
  * transcript to reply audio: 6,957 ms.
* **Scripted (7bcfc770):**
  * route-to-plan median 9,630 ms;
  * g07 lost about 6 s to two bounded 3 s free attempts. This is the
    qualified cooldown policy, unchanged.
* **Removed from the voice loop:** the 0.7–1.6 s cold import (D2).
* **No longer accumulates:** loop stalls stop adding permanent microphone
  latency (D1).
* **No added latency on completed utterances** (D4).
* **New stage evidence:**
  * microphone delivery lag and drops (`Microphone delivery delayed`,
    `Microphone capture closed`);
  * event-loop stalls with stacks;
  * admission holds and joins.
  * All of these are summarised in the "Realtime stability" section of the
    consolidated report.

## Stage B: physical Hands from exact text

`tools/windows/hands_text_acceptance.py` (launcher `-HandsText`) enters each
exact transcript into `LatencyOptimizedHandsGoalAgentTools.execute_goal`, the
production voice entry point, on a production-built capability runtime with the
lab's paid budget. That keeps routing, planning, grounding, the ledger, real UI
observations, Authority/OPA, permits (Windows Hello), cancellation (a barge-in
by activity epoch), verification and the truthful result. Only the microphone
and the realtime model are absent. Cases t01–t08 are generic primitives:

* open;
* open then UI literal;
* literal entry;
* keyboard actions;
* independent operations;
* partial failure;
* cancellation during execution;
* a multilingual literal.

Each probed case writes the raw winapp output, the extracted selectors, whether
each one resolves (read-only) and an independent readback of the expected
literal.

## Physical acceptance (one consolidated batch)

Close Notepad and Calculator first. Then:

```powershell
git fetch origin claude/realtime-stability-20261215
git show <COMMIT>:tools/windows/Start-JarvisPracticalAcceptance.ps1 > $env:TEMP\Start-JarvisPracticalAcceptance.ps1
powershell -ExecutionPolicy Bypass -File $env:TEMP\Start-JarvisPracticalAcceptance.ps1 -Commit <COMMIT> -LabRoot E:\Jarvis\Temp\realtime-stability-20261215 -PaidHandsQualification -PaidHandsCases g07,g08,g09 -HandsText -ThenVoice -PaidDailyCapInr 50 -PaidMonthlyCapInr 200 -PaidCeilingInr 200
```

The launcher runs these steps in order:

1. **Scripted g07–g09.** Planner only.
2. **Stage B, t01–t08.** Approve Windows Hello when asked and leave the keyboard
   alone. The run stops before voice if any case fails; the report opens.
3. **Voice.** Say the following:
   1. "Jarvis" and, without pausing, "Open Notepad and then type Hello World."
   2. "Jarvis", wait for "Yes?", then "Type Good Morning in Notepad."
   3. "Open Calculator and Notepad."
   4. "Select all the text in Notepad and delete it."

   Then press Ctrl+C.

The run passes when:

* **Stage B report:**
  * every case is correct;
  * t02 and t03 have readback `True`;
  * `selectors resolving` is non-zero for the Notepad probes.
* **Voice report, "Realtime stability" section:**
  * legacy QueueFull 0;
  * microphone dropped 0;
  * every listed event-loop stall carries a stack (record them);
  * no "superseded during orchestration" without user speech.
* **Voice 3.1:** completes once, either directly or as a "continuation joined"
  goal, with the text typed once.
