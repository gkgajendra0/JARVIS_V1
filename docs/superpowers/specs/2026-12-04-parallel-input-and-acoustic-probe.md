# Parallel finalized input and acoustic evidence

The owner approved an opt-in lab path using the existing Free Gemini Flash-Lite
model for an additional audio transcription request per question. No agent-run
cloud or physical voice test is authorized by this implementation. Paid fallback,
production activation, main merge and personality work remain excluded.

## Input finalization

Keep native Gemini Live as the conversational model and leave its microphone,
local VAD, echo cancellation, barge-in and tools intact. The opt-in lab clones
bounded mono 48 kHz post-APM input in memory. A 0.9 s local quiet interval ends
the recording group; it is not itself a canonical transcript or owner evidence.
Pauses shorter than that stay in the same group. Clips over 25 s or with a lost
beginning are not eligible. At most 12 requests per wake; no automatic retry or
Paid fallback; individual calls have an 8 s bound.

Only dispatch when the runtime request/audio book identifies this exact current
activity and the native adapter has a pending transcript. A bounded 4 s readiness
wait handles SDK callbacks establishing that binding after their first interim
event. SDK listener order is not assumed: activity IDs are read next tick, while
new speech blocks in-flight completion immediately.

The batch model receives audio and transcription-only instructions, no private
history, memory, tools or copyable reference transcript. It must return a complete
non-uncertain transcription. Its writing system is hinted from the native text.
Before finalization require strict normalized agreement with both the captured
native pending text and the still-current native generation/input id. Sentence
punctuation and case may differ; word boundaries, negation, signs, decimal/time
separators, units and Hindi vowel marks must remain distinct.

A different utterance, new speech, changed transport, closing wake, missing
binding, native completion, provider error, cancellation or disagreement cannot
certify input. Native protected completion remains available. Finalizing input
does not bypass independent owner verification, routing, grant validation or
explicit-operation consent. A later tail receives its own native input identity.

The option is refused for baseline, qualification, non-Gemini, Paid-fallback,
non-personal, non-enforced-speaker or non-diagnostic labs. Tool exposure stays
unchanged. Normal production does not construct the parallel transcriber.

Persist content-free attempt and terminal outcome records in
`voice-input-usage.jsonl`, including cancellation/failure with unknown token
counts. Log matching/timing metadata without transcripts or audio. Live accuracy,
agreement rate and latency remain acceptance conditions.

## Acoustic evidence

The retained failure lacks aligned actual render, raw capture, processed capture
and APM errors/delays. A separate user-operated CLI opens the same MediaDevices
48 kHz/10 ms shared-APM path with the same processing flags. It plays a quiet,
bounded synthetic speech-band signal and observes native processing without
filtering, muting or changing classification. No memory database or model client
opens. Only a fresh evidence directory is allowed.

Record at most 20 s per stream; seal PCM and callback timing under Windows DPAPI.
Plaintext summary contains call/error counts, delay range, energy and measured
render correlation, never a claimed acceptance verdict. Close both endpoints
and restore processor methods on failure as well as success. Device-specific
AEC correction follows measured evidence, not an unverified threshold change.
