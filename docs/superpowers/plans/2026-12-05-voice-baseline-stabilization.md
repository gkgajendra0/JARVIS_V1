# Voice stabilization against the owner-tested baseline

Status: staged candidate work; no production promotion or physical acceptance.
Protected main / reference: `29714335695176752bdd6509a94a65ab61474650`.
Failed integrated reference: `35322c969f1d1149356c696dd275ceb54903d2cf`.
Preserve both references and existing labs. No paid fallback or security downgrade.

## Owner-machine evidence

The December 4 baseline used Gemini Live, the same 48 kHz Lenovo microphone
and monitor output. Ordinary questions, pauses, a 24.39 s answer, deliberate
barge-in and standby worked. One speech-recognition error recovered normally.
The baseline does NOT prove the new memory/owner enforcement contract.
The same candidate without ParallelInput worked but held answers for much
longer; a detailed answer did not start playing until roughly 31 s after speech.
The fully integrated candidate rejected both requests; its two independent
transcription calls were cancelled after 2187 and 2172 ms. No completed
transcription or API error was observed for those attempts.

## First correction: exact input completion ordering

The optional early-final path became mandatory for grouped input, but the
native-final listener still cancelled its evidence. Do not treat a native
final as a positive consensus verdict. For an exact closed, bound grouped
request with an already running independent transcription, defer one native
final only until that call's original deadline. Never start a new call from
the final event, extend the provider budget, emit a duplicate final or accept
a different input. Use the original strict captured/native/batch text agreement,
same frozen audio object, activity epoch and transport checks. A mismatch,
timeout, supersession or missing evidence remains a rejection. Existing
single-segment native completion, non-opt-in paths and speaker thresholds
remain unchanged. Real adapter regression exercises native completion while
the independent call is outstanding, with owner, non-owner, unknown and
mismatched results. This does not qualify short/noise segments, live API
success, echo cancellation or natural latency.

## Next architecture decision (not implemented by this correction)

The major native-path latency is a dependency on late canonical input before
private output and memory preparation. Do not remove that dependency while
the model contains private context. Preserve the existing audio engine as
the reference. Research request-bound early transcript finality and a
structurally isolated public conversation context: no private facts, receipts,
project history, sensitive live history or tool results may be restored into
an unverified public transport. Before any private read, route using an
accepted exact request and verify the owner; before subsequent public output
after a private release, retire that transport and all derived context.
A prompt-only separation or interim-text authorization is insufficient.
The exact transport/turn-detection mechanism and allowed context transfer
need characterization against the pinned SDK and owner approval before
implementation. Learning and durable recording must retain existing authority,
deduplication, provenance and consent.

Staged verification: actual event-order replays; short/noise and mixed-speaker
coverage; compare public/private latency and long-answer interruption to
baseline; live Free-only transcription accuracy; full offline CI; owner-machine
memory, security and conversational acceptance. Do not claim speed or acoustic
improvement from this first change. No dependency changes, live provider call,
installation, evidence cleanup or main merge.


## Stage A: native voice plus on-demand personal context (implemented arm)

Owner approved trying the baseline-first architecture on December 5. Start
with a restricted explicit lab arm, `-OnDemandPersonal`, not a change to
production or the protected project arm. The original hardware path, voice
model, native streaming, normal interruption, canonical accepted turns, the
existing personal context tools, automatic learning when enabled, speaker
enforcement, consent, request binding, receipts and private output protection
remain in their existing runtime. Neither parallel input nor the integrated
experimental renderer is activated. The project memory factory is not invoked
and its tools are absent; even an installed profile requesting project voice
is overridden in this isolated lab. No project data is deleted or migrated.
Metrics label the arm `on_demand_personal`.

This is a dependency-isolation experiment with real personal memory, not a
second independent assistant, a fully clean public model, or a completed
public/private router. Same-wake conversation itself can contain sensitive
speech, and the existing personal tool results/receipts can taint a session.
Do not bypass the existing private output gate or treat the model as clean
after such a release. Do not copy private or unclassified history into a new
unrestricted context. Private timing remains subject to native finality.
Project selection, history retrieval and project recording are deliberately
unavailable in this arm only, and remain supported by the unchanged protected
project arm. The final design must restore automatic project routing and
context continuity before integrated acceptance.

Acceptance: fresh isolated seeded fictional lab, explicit machine profile,
`-PersonalContext -PersonalLearning -SpeakerEvidence -RecordDiagnostics
-OnDemandPersonal`, no ParallelInput/AcousticEvidence/Qualification.
Compare the five original baseline questions before requesting memory.
Ask for seeded vehicles and personalized advice without an explicit recall
command; verify actual tool results, exact request owner evidence and no
premature private output. Test a short question, denial, non-owner request
and speaker change after a private release. Verify ordinary speech speed,
long uninterrupted playback, barge-in and normal follow-up. Check receipts
and learning separately with fictional facts. No physical or provider
acceptance is inferred from the construction regressions. The next stage
requires a proven, request-bound routing/retirement contract, not prompt-only
classification, and a safe strategy for sensitive live conversation history.


## Stage A reliability isolation (December 5)

Owner run at 72f4273d, diagnostics 20261205T064007Z-c21ec0: native
general conversation reported 906 ms median (six playback starts, including
one restart), successful vehicle lookup 1532 ms and Gokarna advice 1938 ms.
The first vehicle request failed without playback. At 06:42:14.707 UTC the
automatic wake acknowledgement was scheduled, speech cancelled it at
06:42:15.016, then a generation with a tool call and no logged input words
preceded another generation with the vehicle transcript at 06:42:17.052.
The speaker verdict was no_audio, not a failed retrieval. The native book
opens on a provider reply and drops wordless completed entries at the next
generation, advancing its floor. This is consistent with the lost request
audio, but the log does not prove which native generation owned the PCM.
Do not restore a discarded owner's PCM to a different generation or lower
the threshold to make this pass.

Implement optional `-QuietWake` with `-OnDemandPersonal` only: do not
schedule the competing automatic spoken wake acknowledgement. Preserve
the normal default and standby acknowledgement, wake detector, input path,
native provider interruptions, exact request authority and private gates.
This prevents the specific overlap by construction, not a permanent fix
to the cancelled-ack provider/PCM identity contract. Spoken wake-only
acknowledgement is intentionally absent in this comparison.

At 06:41:18.074, while the owner reports silence, local VAD began speech
during Snowflake output; Gemini reported server_interrupted 17 ms later.
A new generation answered the recognized "more", later unverified
(1.18 s speech). The acoustic cause is still unknown. Allow
`-AcousticEvidence` alongside `-OnDemandPersonal` with no parallel
transcription or alternate renderer. Preserve the existing gated trace,
first two interrupted-handle windows per wake plus final rolling window,
bounded diagnostic audio quota, exact request audio when available,
and sealed storage. Retain snapshots in memory until wake close so disk
and DPAPI do not block barge-in. No standby recording or acoustic tuning.
Do not interpret interrupted-handle snapshots as proof of echo; genuine
barge-in can produce the same event. Compare with user observations and
callback timing. No new provider, paid lane, model or dependency.

Acceptance: same fictional seed, native on-demand mode with QuietWake and
AcousticEvidence. Test wake, wait longer than the old acknowledgement
grace, ask vehicles once; then general questions, uninterrupted detailed
Snowflake and deliberate barge-in. Existing private context is retired
after its protected answer. Compare against prior runs, and use the
bounded local acoustic evidence to establish the next change. No production
or previous lab data changes; no claim that the underlying acoustic defect
or the default wake-acknowledgement race is repaired by this comparison.
