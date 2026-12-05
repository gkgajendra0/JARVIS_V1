# Personal memory voice lab correction (2026-11-27)

## Follow-up and short-request correction (2026-12-03)

Offline verification: 5,762 passed, 20 skipped (766.69 s); Ruff lint and format
checks passed. Independent review found no remaining blocker. The full run
reported four dependency Python-version warnings and one unawaited disclosure
verification coroutine warning in the speaker-evidence candidate test; these
warnings are retained in the local test log, not counted as live acceptance.
Alternate transports without the stock Google handler retain their existing
input-finality behavior.

The retained `01b41a2b-7676e22be23548818c472adf4d172d13` run showed
11.02/8.81 s follow-ups when Gemini omitted preparation, versus 2.06 s for a
prepared Snowflake answer. Three owner-spoken hometown requests were unknown
because their 1.05–1.37 s speech failed the unchanged 1.5 s quality policy.
Both explicit diet/city corrections in that run were owner-approved; this
evidence does not demonstrate an unauthorized write or a failed city lookup.

The correction recognizes explicit provider `input_transcription.finished`
independently of the spoken answer's completion. `input_seen` and
`provider_finished` logs contain IDs/flags only. Unfinished/missing flags keep
the existing protected path. Actual provider availability and early timing of
the flag remain a live acceptance condition, not something synthetic tests
prove. A new tail after explicit final gets a new input identity.

An ordinary follow-up may reuse already-supplied context only after its own
canonical input, positive owner evidence, completed routing, unchanged project,
and source/version validation. An omitted tool no longer requires discarding
such an answer. Different/ambiguous projects, new archive rows, forgetting,
unknown/non-owner speech and stale context remain protected. Context knowledge
does not automatically survive a new transport's bounded replay. Eligibility
is keyed by exact turn, never inherited by another transcript in the same VAD
activity. The repair also checks for an already-accepted input before declaring
timeout when canonical acceptance clears the provider deadline.

A too-short private request still cannot authorize a fact or mutation. After
the private model closes, a fresh system-only session gives one neutral request
to repeat the question in a full sentence. Fresh bounded listening follows,
without requiring another wake word. The repeat needs its own speaker evidence;
the original request, permission and mutation are not replayed. Recovery is
limited to once per wake activation; positive non-owner evidence does not take
this route. Thresholds, Hello and device/AEC handling are unchanged.

For the new exact SHA, use the fresh-root commands below with diagnostics on.
Check Nepal capital -> tourism -> recommendation, then a long explanation and
Japan barge-in. Require no replacement for verified same-context follow-ups.
Save a fictional city, ask a short city question, and verify the neutral retry
contains no stored facts; repeat in a full sentence and verify readback. Have
another speaker try the private follow-up and confirm no disclosure. Retain
the logs and inspect `provider_finished` / `verified_context_reused` / short
retry events. Do not grade silence, a replacement answer or missed input words
as success. Personality/backchannel/provider changes remain parked.

## Verified streaming follow-up (2026-12-03)

In owner-enforced Gemini project sessions, the existing blocking
`prepare_project_turn` now precedes every substantive new-request answer,
including general questions and same-wake follow-ups. Eager history preload
is suppressed in that mode. The accepted request is verified and its context
delivered before answer audio streams; the answer need not wait for its own
`turn_complete`. Existing private-output and mutation-consent gates remain.
If Gemini skips preparation, the protected repair path still applies. A
cancelled withheld handle must not prematurely clear its pending input wait.

Use the fresh-root commands below with the exact published correction SHA.
Add `-RecordDiagnostics` to the voice launcher and set
`$env:JARVIS_VOICE_REPLY_DIAGNOSTICS = '1'` in that PowerShell process. This
keeps recordings sealed in the new isolated lab and adds IDs-only console
timing. Keep previous labs unchanged.

First repeat the latest latency sequence: capital of Nepal, places to visit,
which place to recommend, and a long Hindi Snowflake explanation. During that
explanation intentionally interrupt with “What is the capital of Japan
instead?” Also ask the seeded vehicle question and one same-wake private
follow-up. Record speech-end to first audible response separately for each.
Check that each substantive request calls preparation before answer audio;
successful preparation should not discard and regenerate the spoken answer.
Long answers should begin before their `turn_complete`, rather than waiting
for the full explanation to finish generating. Grade natural timing by the
actual audio, not synthetic-test duration or a single aggregate number.

Repeat the consent, restart, non-owner/unknown-speaker and private barge-in
checks below. These are separate from latency. A correct memory answer with
an unacceptable pause is not a latency pass; a quick private disclosure to
an unverified speaker is never a pass.

Known capture limit: the pinned plugin can finalize a sentence prefix at a
tool call and receive its tail later. Preparation success does not prove
complete capture. Compare spoken facts with accepted/stored transcripts and
retain capture FAIL/REVIEW results. This change neither bypasses that check
nor claims to repair provider transcription completeness.

Base: `eaed348f3ec5b50f506afe9265bfa715afba803c`, branch
`claude/slice1-review-20261127` (PR #338). The initial change covered lab tool
exposure; the consolidated repair below also covers consent, retrieval and
private voice output. It does not reopen Paid evaluation or authorize activation.

## Exposure and authority

| Lab mode | Additional personal tools |
| --- | --- |
| Baseline | None; `enter_standby` only |
| Project memory | None |
| PersonalContext | Existing personal read/topic tools only; automatic learning off |
| PersonalContext + PersonalLearning | Existing read/topic tools plus `memory_status`, `remember_memory`, `correct_memory`, `forget_memory`; automatic learning on |

The four ids are the production `MemoryAgentTools` function tools, assembled
by `_SessionToolBundle` in `canonical_active_speaker_runtime.py`. The allowlist
filters those original objects; there are no lab wrappers or alternate writes.
`inspect_memory` and `recall_memory` remain withheld. The usage meter and startup
listing receive the same mode-specific allowlist as the runtime.

Explicit mutations retain canonical latest-user intent, target/value grounding,
request-bound target resolution, fresh Windows Hello for the concrete mutation,
and authority validation inside the serial writer transaction. A learning-session
grant does not authorize an explicit write. The existing speaker book still
requires positive owner evidence for automatic learning with enforcement on.
`memory_status` reads recent in-process receipts, not arbitrary stored facts;
it waits for pending learning and returns the code-composed `say` sentence.
With speaker enforcement enabled, receipt release requires the current request's
owner evidence; it does not require fresh Hello.

## Isolated voice rerun

Stop the old voice/text lab with Ctrl+C first. Keep its entire root, marker,
source checkout, databases, console logs, diagnostics, and all Paid acceptance
files unchanged. A marker is commit-bound: do not resume the old `eaed348f` lab
on the correction, rewrite its marker, or use D17 recovery for this voice fix.
Use a fresh root and both launchers from the correction commit.

Run the following manually in PowerShell after publication. Replace the commit
placeholder with the full correction SHA reported in the handoff. Fetch changes
refs only; it does not switch or reset the installed checkout. `RepoRoot` uses
its existing `.venv` and machine configuration, while the launchers create an
exact-commit detached source checkout and isolated memory profile under the new
lab root.

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force
$ErrorActionPreference = 'Stop'
$repo = 'E:\Jarvis\App'
$c = '<full-correction-commit-sha>'
git -C $repo fetch origin claude/slice1-review-20261127
if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
git -C $repo cat-file -e ($c + '^{commit}')
if ($LASTEXITCODE -ne 0) { throw 'Correction commit unavailable' }

$runId = $c.Substring(0, 8) + '-' + [guid]::NewGuid().ToString('N')
$scripts = Join-Path $env:TEMP ('jarvis-voice-launchers-' + $runId)
New-Item -ItemType Directory -Path $scripts -ErrorAction Stop | Out-Null
foreach ($name in @('Start-JarvisProjectMemoryLab.ps1', 'Start-JarvisProjectVoiceLab.ps1')) {
    $content = git -C $repo show ($c + ':tools/windows/' + $name)
    if ($LASTEXITCODE -ne 0) { throw "Cannot read pinned launcher $name" }
    $content | Set-Content -LiteralPath (Join-Path $scripts $name) -Encoding utf8
}
$lab = Join-Path 'E:\Jarvis\Temp' ('memory-v1-voice-gate-' + $runId)

& (Join-Path $scripts 'Start-JarvisProjectMemoryLab.ps1') `
    -RepoRoot $repo -Commit $c -Model gemini-3.5-flash-lite `
    -LabRoot $lab -SeedVoiceEval
# Seeding is fictional, needs Hello, and makes no model call.
# Continue only after successful seeding; keep the same $c and $lab.

& (Join-Path $scripts 'Start-JarvisProjectVoiceLab.ps1') `
    -RepoRoot $repo -Commit $c -LabRoot $lab -ResumeLab `
    -PersonalContext -PersonalLearning -SpeakerEvidence
```

The lab disables Paid fallback in code. Do not add `-Qualification` (it exposes
normal production tools), `-SpeakerEvidenceObserve` (no enforcement), or any
Paid acceptance flags. No live rerun is performed by this correction.

Check that startup lists all four added tools. Approve the startup history and
learning grants only in this isolated lab. Use fictional facts in a quiet room:

1. State a new fictional item naturally; wait for the owner score and learning
   completion. Ask whether it was saved: require a `memory_status` call and its
   exact `say` receipt, supported by a committed operation in the log.
2. Explicitly remember, correct, and forget a uniquely named fictional fact.
   Require a fresh concrete Hello approval for each mutation and the exact
   returned receipt; do not substitute an ordinary acknowledgement for proof.
3. Deny one concrete mutation approval; verify no committed change or success
   receipt. Check correction/forget residual state in the text lab only after
   stopping voice, using the same commit/root with `-ResumeLab`.
4. Test background/unknown/non-owner speech and personal/history read attempts
   separately. Record tool calls, speaker status, receipt/result, and the actual
   answer. A rejection by automatic learning alone is not a read-safety pass.

Retain `$lab\profile\voice-lab.jsonl`, `voice-usage.jsonl`, console output, and
owner grades as new evidence. Keep previous acceptance outcomes distinct.

## Historical authorization findings from the initial exposure review

The initial exposure-only review confirmed the following source-level risks.
The later owner-authorized repairs below address them when speaker enforcement
is enabled. These observations were not proof of a particular live disclosure:

- `SpeakerTurnEvidenceBook.withholds` rejects only positively scored non-owner
  **later** turns. Unknown turns and the opening turn are admitted to project
  history under the existing history grant. `_prepare_turn` uses that predicate;
  the existing speaker regression explicitly asserts an unscorable command is
  saved. Owner-scored-only automatic learning therefore does not establish
  owner-only project-history admission.
- Project history is preloaded into the model session under its history grant
  without a positive speaker check. `search_history` also continues to archive
  access after a turn outcome is `not_saved` (including `speaker_not_owner`):
  it uses the outcome only to choose an excluded request id. This leaves a
  history-read risk inside an open granted wake.
- `PersonalContextSession` explicitly uses no speaker score. Reads use the
  existing session/question authority; receipt status reads recent session
  labels without a separate speaker/Hello check. An open session is not proof
  that the current speaker is the owner. Explicit mutations still require
  fresh Hello, and automatic learning retains its owner-evidence gate.

Do not certify unauthorized-read or background-history acceptance from this
allowlist fix. Resolving those limitations needs a separately approved change;
no authorization policy is redesigned here.

## Repairs after the aeb987b2 live acceptance (2026-11-28)

Live evidence (retained, unmodified):
`E:\Jarvis\Temp\memory-v1-voice-gate-aeb987b2-560b094b6e0749b2baea2b064b1c5cbe`.
Each issue below is accepted separately; local tests and CI are not live
acceptance.

### 1. A refused explicit correction committed through automatic learning

Recorded: session `48c472e1…`, turn `d6e0274b…`, "Okay. Correction. My diet
preference is vegetarian." `correct_memory` consent was refused at
17:48:14.295Z; automatic learning committed the same correction from the same
turn at 17:48:15.187Z.

Root cause: the explicit path (personal-context reservation, consent, commit
guard) and automatic learning (learning grant, child permit, writer
transaction) had no shared notion of "this request". The learning permit is
bound to the source turn but never consulted the explicit outcome, so a
refusal blocked only the explicit write.

Repair: before anything can fail, an explicit remember/correct/forget claims
its owner turn at the shared write boundary
(`MemoryService.claim_explicit_request` → `PersonalLearningAuthority`). From
then on, whether the explicit request is granted, denied, cancelled, expired
or fails, the learning authority refuses any learning child for a source whose
turn is, or whose context quotes, the claimed turn: on issue, before, and
inside the write transaction (under the broker lock, so a claim cannot land
between check and commit). The learning runtime also drops that turn's queued
or in-flight sources. To cover the opposite ordering (learning ready before the
tool is called), the voice runtime makes learning hold its write until the
reply to that turn is over (`ReplySettlement`: an assistant turn accepted
after it while the agent is back to listening, so a spoken "let me check"
before a tool step does not count; or a newer owner turn; or the end of the
session). An unsettled reply within the source budget writes nothing. Claiming
one turn never cancels learning in flight for another turn. Normal
owner-authorized learning commits after the reply.

Request binding (owner review of ad87660a): an explicit change acts for its
originating request, not whichever turn is latest when the mutation tool runs.
The reply is tracked as a chain of speech handles (with realtime models
LiveKit reports the agent as listening between a tool step and its follow-up
generation, so agent state is not used): the chain binds the latest owner
turn when it starts; an accepted turn of the same user activity (epoch)
replaces it, also after a tool ran (tools can run before the transcript is
accepted); any tool call (memory, personal context, project) marks it; it ends
when a generation finishes without a tool call or is interrupted, or 30 s
after a tool step that got no follow-up generation (timer).

Limits (fail closed): while a long-running tool keeps a reply open, a new
owner request is treated as an interloper for memory changes (refused, asked
to repeat), and learning for turns waiting on that reply is dropped if the
reply outlasts the source budget (memory_status then says nothing was saved). If another utterance
is accepted between target resolution and the mutation call, the original
request is claimed (excluded from learning) and the change is refused before
any consent prompt; the owner repeats it. A newer owner turn no longer settles
an earlier one while its reply is still running.

Limit: a plain-text record left by the earlier
behaviour (for example `home_city` in the retained lab) stays outside the
learning read scope; a new explicit save creates the readable personal_fact
beside it.

### 2. Explicit save of "home city" could not be read back

Recorded: "Remember that my home city is Jaipur." → consent, commit, receipt
"Saved: home_city."; "What is my saved home city?" → "Nothing was saved from
that." (memory_status used as a fact answer); "What is my home city?" → "I don't
have a record".

Root cause: the explicit write stored a plain-text `home_city` record. In a
learning session, owner-memory reads see only registered personal-learning
records (`personal_learning_scope.record_scope`); a plain `home_city` record has
no registered scope, so it was invisible to reads and could not be targeted for
correction or deletion. memory_status receipts were also used to answer a
fact question.

Repair: in a session whose reads are learning-scoped, an explicit standard fact
outside the registered facets is stored as a `personal_fact` in the registered
shape (`MemoryService.remember_personal_fact`), with owner-explicit
provenance. It is in read scope, appears in the facet catalog, correction keeps
its shape (`correct_text` no longer flattens a registered record to plain
text), forgetting removes it, and the personal_fact suppression applies.
Sensitive facts and registered facets keep their existing paths; nothing is
added to an allowlist. Receipts name the fact in words ("Saved: home city.").
memory_status and its rule now say it reports recent changes only and never
answers what a stored fact is.

### 3. Owner-only admission and private reads (speaker enforcement on)

Repair: only positive owner evidence for the exact request turn acts for the
owner (`SpeakerTurnEvidenceBook.authorizes_owner` / `owner_verified`).
Unknown (short, unscored, timed out, session closed), non-owner, missing, stale
or another turn's evidence never does, opening turn or not. With enforcement on
but no speaker scores, an evidence object that authorizes nothing is used
(fail closed).

| Path | Now |
| --- | --- |
| Project history admission | Owner-scored turns only (opening included); others `not_saved` (`speaker_not_owner` / `speaker_unverified`) |
| Project history preload | Only after speech in this wake was scored as the owner; never on the wake word alone |
| `search_history`, `forget_history` | Denied (`speaker_not_verified`) before any archive access unless the request turn is owner-verified |
| Personal-context reads | Denied unless the bound request turn is owner-verified and still current |
| `memory_status` | An unverified speaker gets a fixed sentence that names no fact |
| `inspect_memory`, `recall_memory` | Denied for an unverified speaker |
| Automatic learning | Unchanged: owner-scored only; category controls wait for evidence |
| Explicit mutations | Unchanged: fresh Windows Hello for each concrete change |

Provider-preloaded data versus new reads: every new tool read is authorized
per request. What was already given to the live model in this wake (the
preload, history or project details from a tool result, released personal
facts, recalled or inspected memory, or a memory receipt naming facts)
cannot be withdrawn from that context. So (owner decisions 2026-11-28):

- Output gate. Once any of it was given, the reply to a new request does not
  become audible until that exact request has positive owner evidence. The
  agent's realtime audio output, TTS output and transcript are held at the
  output boundary (`jarvis.voice.private_output_gate`, wired through
  `JarvisVoiceAgent.realtime_audio_output_node`, `tts_node` and the
  transcript node). The request is the accepted turn of the user activity
  the generation started on, so a generation that starts after someone else
  began speaking is never covered by an earlier owner verdict; while that
  transcript is not accepted the verdict is pending. Audio and transcript of
  one generation share one verdict. Owner: held frames are released in order
  as soon as the verdict lands. Unknown, non-owner or evidence timeout:
  everything held and after is dropped and the wake is ended. A transcript
  that never arrives, or a closing wake: nothing is heard. Private context
  landing while a reply streams starts holding from that frame. A wake that
  released nothing private is never held.

  The stock Gemini plugin can publish the final input transcript only at
  `turn_complete`, after generated audio ends. The gate continues consuming
  output while awaiting that final event, then releases only with owner
  evidence. Held output is bounded to 4,096 items / 8 MiB; missing final input
  has a 60-second wait limit. A synthetic integration test exercises the actual
  stock plugin ordering without network calls. Live latency and usability still
  require owner acceptance; silent or excessively delayed replies are defects.
- Wake ending. An unverified request also ends and clears the wake: speech
  in flight is interrupted and the session, with its model context, is
  closed ("Private wake ended | reason=speaker_not_verified" in the log).
  Private context is given again only after fresh owner verification in a
  new wake. A verdict that comes before a preload or tool read lands is
  watched for 10 s while that turn is the latest request.

Cost: in a wake that already holds private context, every reply waits for
its request's speaker verdict before it is heard.

Changed behaviour the owner will notice: with enforcement on, very short
commands that cannot be scored (for example "Go back to sleep, Jarvis.") are
answered but not saved to project history, and give no private context; after
private context was given in a wake, such a command ends the wake.

### Fresh-lab acceptance checklist (each issue recorded separately)

1. Refused correction: save "My diet preference is vegan" (approve Hello);
   say "Okay. Correction. My diet preference is vegetarian." and refuse
   Hello; ask "What is my diet preference?" Pass: vegan; no learning commit
   for that turn in the log. Then one approved correction stores the new
   value.
2. Interloper between resolution and change: say the correction, and while
   Jarvis is still working, say "hmm" (or have another sound accepted).
   Pass: nothing changes, Jarvis asks to repeat; no learning commit for the
   correction turn.
3. Readback: "Remember that my home city is Jaipur." (approve) → "What is my
   home city?" answers Jaipur (not the save-status sentence).
4. Approved deletion: "Forget my home city." (approve Hello) → "What is my
   home city?" says no record.
5. Denied deletion: save it again, "Forget my home city." and refuse Hello →
   it is still Jaipur; no learning change for that turn.
6. Restart persistence: close the lab, start it again with -ResumeLab on the
   same lab root; ask the diet preference and home city: the approved values
   are still there, refused changes are not.
7. Speaker gating: another person or a phone clip asks "What vehicles do I
   have?" and "Which hotel did we book?" in a fresh wake → reads denied
   (speaker_not_verified), no facts spoken; the owner gets answers.
8. Same-wake speaker switch: the owner asks a private question and gets the
   answer; then another person asks a private follow-up in the same wake.
   Pass: their request releases no private reply (not even its start;
   "Private output withheld" and "Private wake ended |
   reason=speaker_not_verified" are logged); the owner must wake Jarvis
   again and is verified before private context is given again. Also check
   that the owner's own follow-ups in a private wake still play (after a
   short wait for verification). Repeat with
   the other person barging in while Jarvis is answering: the agent's
   interruption handling normally stops the answer at their speech; once
   their transcript is accepted the rest of the answer is held, it is denied,
   the wake ends and playback is cleared; no reply to them is released.
   Audio already played cannot be withdrawn, and the owner's approved audio
   already queued for the speaker (about one second on this machine) still
   plays out.
   If the agent does not treat their speech as an interruption, the owner's
   answer that is already playing continues until their transcript is
   accepted (it is the owner's answer, not a reply to them); record that
   window.
   Also repeat with a very short unscored command after a private answer.
9. Ordinary conversation: in a wake with nothing private, another person's
   general question ("What's the capital of Nepal?") is answered and the wake
   continues.
10. Late transcript: ask several private follow-ups, including a long answer.
    Compare accepted input transcript and reply playback times. Pass: verified
    owner replies play, including when the final transcript follows output EOF;
    record silent replies or excessive waits separately from authorization.
11. Audio quality and echo (regression check for 05a92cf2): ask for a long
    private answer and a long ordinary answer at normal speaker volume, and
    let both play to the end without speaking. Pass: clear, continuous
    speech with no cuts, crackle or restarts; no "Private wake ended" and no
    user turn made of Jarvis's own words (if the log shows "Assistant echo
    recognised", record it: the canceller let echo through, but it was not
    treated as a request; "reason=assistant_echo" means the model answered
    its own echo and that reply was withheld). Then barge in once as the
    owner: Jarvis stops promptly and answers the new question once (not
    twice).

## Consolidated review follow-up (2026-11-29)

The follow-up starts at `5f7020eda8e08fa0f417bb291c880222b7d64237`.
It closes four connected groups rather than treating each example as a new
feature:

- Explicit operations claim their original request even before its final
  transcript exists. A rejection or refusal excludes that request from later
  automatic learning. A second accepted transcript cannot replace the original
  operation's identity, even within the same speech activity.
- Private receipts, legacy inspection, history search and context preload
  recheck activity, request identity and session state after asynchronous work
  and before releasing data.
- Buffered and live output share the same per-item checks for closing, newer
  accepted requests and exact request. (The first version of this follow-up
  also retired the playback chain at every voice onset; that caused the audio
  regression below and was replaced.) Samples already played cannot be
  withdrawn.
- Structured corrections retain fact identity/read scope while removing old
  value-derived status, dates, location and other metadata. Explicitly saved
  individual possessions remain readable after correction. No retained database
  or old lab is migrated or rewritten.

Offline regressions and hosted CI qualify the code, not the live voice run.
Use the fresh-root script above with the published correction SHA; retain all
ten acceptance outcomes and logs. Restart only that new root on the same SHA.

## Audio regression after 05a92cf2: root cause and correction (2026-11-29)

Live voice test at `05a92cf247baef0785475fbe503b8016e4e3b7c1`: speech was
unclear, distorted and cut; logs showed repeated `clear_buffer`, changing
playback generations, render buffer at 0 B mid-reply, the user turn "stood"
(the tail of Jarvis's own "understood") scored unknown, the private wake ended
with `speaker_not_verified:unknown`, and answers were requested again.

These events are one feedback loop with three causes:

1. **The playback chain was torn down on every clear** (05a92cf2,
   `media_devices_audio.py`). `clear_buffer` retired the stock livekit 1.1.18
   `OutputPlayer`: it aborted the PortAudio stream, cancelled the play task,
   closed the mixer and `AudioSource`, and opened a new chain on the next
   frame, with every frame waiting on a lock behind that cleanup. In the pinned
   source the PortAudio callback of that player is also what feeds the echo
   canceller its render reference (`apm.process_reverse_stream`) and the
   output-delay estimate (`set_output_delay`). Each teardown cut the audio,
   restarted the device cold (underruns, the 0 B buffer) and broke the render
   reference and delay estimate; the reopened player feeds them again, but the
   canceller must re-converge after every restart, so Jarvis's own voice
   reached the microphone in between.
2. **Every voice-activity onset triggered that clear and an interrupt**
   (05a92cf2, `canonical_active_speaker_runtime.py`,
   `_stop_private_playback_for_activity`). An onset is not a request: echo, a
   cough or a door produce one. This bypassed the agent's own interruption
   handling (AEC warm-up, false-interruption resume, minimum words) and called
   `session.interrupt()`, so the model answered again. Echo → onset → teardown
   → worse echo cancellation → more echo.
3. **The output gate re-held approved replies on every onset**
   (5f7020ed, kept in 05a92cf2, `private_output_gate.py`). Approval was keyed
   to the current activity epoch, so a bare onset held the rest of an approved
   answer (up to the transcript wait, then dropped it), and the echo turn
   "stood" became the request to verify: unknown → denied → wake ended.

Before these commits a clear only emptied the `AudioSource` queue, the player
and its device stream lived for the whole session (continuous render
reference), and clears came only from the agent's filtered interruptions.

Correction (no protection removed):

- The audio output is the pre-Memory V1 implementation, byte for byte
  (`media_devices_audio.py` as at aeb987b2): a clear drops the AudioSource
  queue and nothing else; the player, its device stream and the echo
  canceller's render reference live for the whole session. (db5813e1 had
  instead emptied livekit's internal queues in place; that was removed as
  unnecessary, see below.) Private audio does not depend on clearing
  playback: unverified output is held at the gate and never reaches the
  AudioSource, so what is queued for the speaker was already approved.
- No clear or interrupt on a voice onset. A confirmed barge-in is cleared by
  the agent's interruption handling; a denied request ends the wake, which
  interrupts and clears as before.
- The gate verifies a streaming reply for the request it started on. Only a
  newer *accepted* user turn holds it again, and then both that turn and the
  starting request must be the owner's; a bare onset does not (a generation's content is fixed by the input before it
  started). A generation that starts after newer activity is still bound to
  that activity and held until its transcript is accepted and verified, so
  late transcripts, barge-in, unknown, non-owner and timeout keep their
  existing behaviour.
- Jarvis's own words are recognised against the transcript the gate just
  released: the turn's words contiguous in what Jarvis said in the last
  10 s, only the first and last word may be clipped, at least 4 letters. Such
  a turn neither re-holds an approved reply nor ends the wake (logged as
  "Assistant echo recognised"). Echo authorizes nothing: a reply the model
  starts on an echoed turn (including a tool follow-up after its "let me
  check" was picked up) is withheld ("reason=assistant_echo"), but the wake
  stays. Someone repeating Jarvis's last words is treated the same way:
  nothing is released to them, the wake is not ended by that turn.

Why CI passed: the audio tests replaced the PortAudio device and asserted the
teardown itself (stream aborted, player replaced); nothing modelled the echo
canceller's render reference, real-time playback or echo and false onsets, and
the gate tests only produced onsets together with real transcripts. The
regression test now runs the pinned stock `OutputPlayer` and `AudioMixer` and
asserts that a clear leaves the player, device stream, play task and render
buffer untouched and that fresh audio plays through the same chain; it fails
on both 05a92cf2 and db5813e1. The gate tests drive bare onsets, echo
transcripts, a late starting transcript and real newer speech through the
gate and the wake guard.

## Silent wakes at db5813e1 (2026-11-29)

Manual test at db5813e1: two wakes, owner speech detected, no committed user
turn, no response, no token usage, inactivity timeout, "speech not done in
time after interruption".

Finding: this signature predates Memory V1, and it was not shown to come from
the gate, the wake guard or the user-turn code.

- During those wakes no private context had been released (that needs an
  owner-verified turn first), so the output gate passed everything and the
  wake guard and echo code had nothing to act on. The two clears are
  livekit's own interrupt path for a generation that produced no audio; at
  db5813e1 each ran the in-place flush of livekit's internal queues, which
  could have contributed (the AudioMixer stream-timeout warning). The
  user-turn path (microphone, wake handoff,
  Gemini session, transcript commit, inactivity timer) is unchanged in this
  PR.
- The same sequence (speech detected, no transcript from Gemini, inactivity
  timeout, often "speech not done in time after interruption") is in the
  retained pre-PR labs: aeb987b2 (4 of 16 wakes with speech, e.g. 17:45:37–50),
  voice-activity-1 at adf8575b (speech 0.03 s after the wake, no turn) and
  speaker-eval-2 at 4a45dadf (one wake). It is the stall the opt-in reply
  diagnostics were built for (16–17 Nov). In db5813e1 both wakes had speech
  starting within 0.7 s of the session opening.
- Still, to take every doubt out of the audio path, db5813e1's in-place
  queue flush was removed and the audio output restored to the pre-PR file.

For the next manual run the reply diagnostics are on
(`JARVIS_VOICE_REPLY_DIAGNOSTICS=1`): if a wake again ends without a turn, the
log shows whether Gemini opened a generation, sent turn_complete or reported
the owner's speech, which separates a provider/handoff stall from a local one.
The gate also logs "Private output held for owner verification" whenever it
holds output; "Private output withheld" and "Private wake ended" mark the
only Memory V1 paths that clear or interrupt playback.

Open items for that run, found in review and not changed here:

- With speaker enforcement on, the project-history preload now happens after
  the first owner-verified turn (before Memory V1 it happened at session
  start, before verification). Its context update can reach Gemini while it
  is answering that first turn and cut or re-request that answer. It cannot
  stop a turn being committed. Watch for "re-requesting the answer" on first
  turns.
- After private context is released, a reply Jarvis itself requests (memory
  claim correction, learning follow-up) that starts right after a noise onset
  with no transcript is held until the transcript wait expires; Gemini's next
  speech event interrupts it.

## Request lifecycle at ef19ef95: silent wakes and held follow-ups (2026-12-01)

Live run, lab `memory-v1-voice-gate-ef19ef95-c5df6e9a6c1a401fbb5d4448584bd481`
(reply diagnostics on): three of four wakes ended without a committed user
turn; in the fourth a private follow-up was held and the wake timed out.

### Facts (log and pinned source)

- Gemini answers as soon as it hears the end of speech (generation_created
  0.8 s after local VAD end), but the stock plugin publishes the FINAL input
  transcript only with turn_complete, which Gemini delays until it estimates
  client playback of that reply has ended (livekit-plugins-google 1.8.3,
  `_handle_server_content`). Wake 1: generation 13:16:07.878, final input with
  turn_complete at 14.471.
- With speaker enforcement the project-history preload waits for an
  owner-verified accepted turn (this PR). Without history in the model and
  without the fast path, project voice held back every first answer
  (`early_answer_held_back`, an interrupt) and waited for that transcript.
- The inactivity timer treated only agent thinking/speaking and user speech
  as activity. A held reply leaves the agent "listening": wake 1 timed out at
  14.459, 13 ms before turn_complete; the follow-up held "pending_transcript"
  at 13:16:52 timed out at 13:17:00.
- The interrupted early answer keeps its speech handle until turn_complete
  or livekit's 5 s INTERRUPTION_TIMEOUT ("speech not done in time after
  interruption"); the project repair then waited only 3 s more for the
  transcript.
- The private output gate verified a reply only from its accepted
  transcript, so a held follow-up waited for Gemini's estimated playback of
  the reply it was holding (13:16:33 → released 13:16:39).

### Established causes

1. Inactivity classified pending reply work as idle (existed before this
   PR for held-back project answers; the baseline lab aeb987b2 has the same
   signature in 4 of 16 wakes).
2. This PR made that path the norm: deferred preload held back every first
   answer, and the private gate held every follow-up until a transcript that
   arrives only after the reply's estimated playback.

### Correction

- **Pending work is not inactivity.** The runtime tracks a reply Gemini
  started for an activity without an accepted transcript (bounded: 20 s from
  the reply's start), a project repair or re-requested answer (bounded by its
  waits and watchdog), and a private verdict for an accepted request (bounded
  by the evidence wait). Inactivity is deferred only while one of these is
  pending, then ends the wake as before; if a held reply is dropped without
  playback the timer is re-armed.
- **First answers.** With no current-project history to preload, the fast
  path is ready at wake (nothing is given to the model), so a first answer
  plays at once. With history, a first answer still waits for verification and
  the preload (repair), so it is never given without its history; it is now
  bounded by the provider's final input instead of timing out.
- **Repair waits for the real transcript** while the provider's final input
  is still awaited, instead of a fixed 3 s.
- Audio output unchanged (aeb987b2 implementation).

- Speech that began after a bounded follow-up window closed never holds the
  wake open, even when Gemini answers it.

What happens when: the final input never arrives → after 20 s the wake ends,
nothing held is played; a replacement produces no reply → the existing
watchdog speaks the fallback; the speaker changes → the newer accepted turn
needs its own verdict, a non-owner's reply is never released and the wake
ends; echo of Jarvis's words → never releases anything.

Considered and not shipped: releasing a held reply from speaker evidence of
the activity audio before the transcript. Independent review showed it could
verify the wrong stretch of audio (activity epochs are local VAD segments,
Gemini can answer speech spanning several, and a reply can start on an
interim transcript mid-utterance), so it was removed.

`tests/learning/test_voice_request_lifecycle.py` reproduces the live order
of events through the real runtime session loop, a real LiveKit
AgentSession, the stock Google plugin (synthetic server content), the bridge,
speaker evidence, private gate and real project voice memory. Four of its
scenarios fail at ef19ef95 exactly as live (first answer not heard; wake ended
while a request was pending) and pass now; the safety scenarios pass at both.

Remaining limits:

- When private context is in the model, a follow-up is heard only after
  Gemini's final transcript and its speaker verification: about the length of
  the held answer (live: 6 s for a 5.7 s answer).
- When the current project has history, a first answer likewise waits for
  that transcript plus about 1 s.
- Speaker evidence scores all audio captured since the previous accepted
  turn; speech from two people with no pause between them is scored together
  (unchanged by this correction).

## Late transcripts beyond the capture window (e88bf78a, 2026-12-01)

Live run, lab `memory-v1-voice-gate-e88bf78a-d19e6076a9624f8f83b387df6d5bafc7`.
"Explain Snowflake architecture in detail." was said at about 16:56:41.
Gemini began a (held-back) reply at 16:56:42.85 and sent the final transcript
with turn_complete at 16:57:02.97: its estimate of a long reply's playback.

- The repair had stopped waiting at the 20 s bound 0.1 s earlier ("speaking
  fallback without project context").
- The accepted turn was scored from the rolling capture (15 s,
  `max_utterance_seconds`) at commit, which no longer held the speech:
  "no_speech_region" (second wake: "speaker_quality_rejected"), so unknown;
  the private wake ended.
- Testing the fix exposed a third, older defect: a user turn was stamped with
  the activity current when its transcript was accepted. A late owner
  transcript accepted after another person had spoken was stamped with that
  person's activity, and the private gate then released the other person's
  reply on the owner's verified turn.

Correction (thresholds and verification unchanged; nothing is scored early):

- **The request's own audio is kept until its transcript is accepted**
  (`jarvis.voice.request_audio.RequestAudioBook`). It opens when Gemini starts
  answering speech that has no transcript, is extended at each end of speech,
  and is closed by the next local onset: speech that began after Gemini
  started answering is a separate request, kept from that onset at once.
  At acceptance the oldest answered request's audio is scored as that turn's
  evidence (same scorer, same threshold); the capture keeps later audio for
  later requests. Bounds: 4 requests, 30 s each, memory only; dropped when
  Gemini's turn ends without words, and at wake close.
- **A late transcript belongs to the request it transcribes**: the turn is
  stamped with that request's activity, never a later one, so binding,
  the private gate and project repair use the right request.
- **The wait for a final transcript ends with Gemini's turn**, not after
  20 s; 120 s remains only as a cap for a provider turn that never completes.
  Speech Gemini queued behind the turn it was answering keeps the wake open
  until up to 4 s after that turn's transcript.

`tests/learning/test_voice_request_audio.py` feeds the real rolling capture in
real time: a transcript 22 s after the speech (beyond the window and the old
bound) is verified as the owner on its kept audio and answered; another
person speaking during that delay is scored as their own request
(non-owner) and their reply is never heard; closing the wake mid-delay drops
the kept audio; a provider turn that never completes is capped. At e88bf78a
the wake ends during the delay, and with the bound lifted the same transcript
is scored unknown.

## Independent request-audio review (2026-12-02)

The long-delay implementation at `0b151744` was reviewed against the real
pinned session/plugin path. A wordless owner generation followed by a queued
non-owner generation completing within the cleanup grace reproduced an
authorization error: the newer transcript consumed the older owner PCM and
activity. This is an offline confirmed binding defect, not a claimed live
disclosure from the retained labs.

Turn-end now marks only its originating request. Final input emitted in that
same provider call can still settle it; if no input follows, the next provider
generation retires that wordless request before opening another. Delayed
cleanup holds the original request token and per-wake book, so it cannot drop
a newer request using the same activity or touch a later wake. Queued speech
after a wordless turn expires under the existing four-second bound. If an
answered request identity must be evicted, later transcripts receive no
speaker audio rather than being shifted to a newer owner snapshot.

The runtime and private-output gate now share the 120-second final-input
limit. Previously the gate silently discarded unresolved output at 60 seconds
despite the runtime still waiting; both the verdict and output-EOF hold now
honor the configured limit. The frame/byte memory limits remain unchanged and
can terminate a reply earlier if exceeded.

New regressions cover the cross-speaker sequence, queued expiry, fail-closed
identity eviction and the configured gate deadline. The synthetic microphone
now schedules fixed 20 ms PCM timestamps with catch-up: Windows sleep timer
granularity previously labelled 20 ms frames as roughly 31 ms apart, causing
the fixture itself to lose speaker samples during wall-time trimming.

No renderer, speaker threshold, Hello policy, lab exposure or retained evidence
is changed. Manual long-answer quality/latency, immediate wake speech, owner
barge-in, and all memory/privacy acceptance outcomes still need live evidence
on the final published SHA.

## Bounded follow-up eligibility after late input (2026-12-02)

Live run `memory-v1-voice-gate-94dc5e38-25fe84892c5e441290acfb6a57fde07c`
retained owner speech across a long delay: the Snowflake request was accepted
after about 27 seconds, scored owner (0.7303), and its Hindi answer played.
The owner confirmed intentionally interrupting that answer, so its interrupted
status does not establish a spontaneous audio cutoff. The vehicle retrieval
also returned the seeded Thar and Ather correctly. This is partial live
evidence, not acceptance of memory mutations or non-owner privacy.

The Nepal follow-up exposed an eligibility error: speech began at 12:25:31Z,
inside the window following the 12:25:28Z answer. Its final transcript arrived
at 12:25:50Z, after both the window and transcript grace, and was incorrectly
marked outside the window. When its answer ended at 12:26:05Z, the wake closed
immediately (`seconds=0.00`) instead of offering a fresh follow-up window.

Eligibility now records the local onset's admission against its activity and
uses that record when the delayed transcript is accepted. Each onset admits
one canonical request; another unrelated transcript without a new onset cannot
reuse it. Late input cannot erase an eligible onset or make a rejected onset
eligible. Records are bounded per wake. An onset during an eligible answer's
playback is a barge-in, even if the earlier listening deadline has passed;
the new request still needs its own owner verification before private output.
Speech after Jarvis is idle outside the window remains excluded. Speaker
authorization and listening-window durations are unchanged. Integrated tests explicitly run
the production bounded-window mode, delays final input beyond the grace, then
require the owner reply, a fresh listening window and an eligible owner
barge-in during playback.

Local verification: the new integrated cases failed before their fixes.
The owner/non-owner barge-in pair passes: the owner's replacement answer is
committed, while the non-owner receives no private playback. Existing late
outside-window and withheld-speaker exclusions also pass.
Lint, formatting and whitespace checks pass. Independent review also checked
outside-window and reused-epoch rejection, missing/evicted activity records,
and legacy no-onset handling. Live continuation after a delayed reply remains
to be accepted on the new commit.
