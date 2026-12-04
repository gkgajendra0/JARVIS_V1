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
