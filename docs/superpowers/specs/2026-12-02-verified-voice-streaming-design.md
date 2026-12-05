# Restore verified streaming voice

The authorized goal is natural response timing with existing request-bound
speaker privacy, consent and learning isolation. Base: `a9664cad` on the
existing review branch. No merge, production activation, Paid evaluation,
provider/hardware calls, dependency installs or retained-lab modifications.

## Observed problem

The latest live run generated a Snowflake answer about 0.8 s after speech,
but first playback occurred about 35.7 s afterward. The private gate waited
for canonical input, which the pinned Google plugin finalizes at turn end.
Project preload also interrupts a first answer and requests another answer
after owner verification. Increasing hold limits repaired loss, not latency.

## Approaches considered

1. Reuse the existing blocking preparation tool before each answer. The pinned
   Google plugin finalizes input when it emits a tool call, so authorization
   can precede the spoken generation. No new service or authorization path.
2. Honor the provider's transcription `finished` field earlier. The SDK has
   this field but the installed plugin ignores it; retained logs do not prove
   that live conversational input supplies it early. Useful future adapter
   compatibility work, insufficient as the only latency remedy now.
3. Add an independent transcription pipeline. This would add services/models,
   synchronization and possibly cost, beyond the existing tested tool path.

Implementation recommendation (agent's technical choice): approach 1. Do not
release based on interim input or voice-only provisional activity evidence.

## Proposed behavior

For owner-enforced Gemini project sessions, use blocking request preparation
before a substantive answer, including ordinary questions and follow-ups.
No eager history preload that forces interruption/regeneration. The tool
returns the application's already-prepared canonical result only after
exact-request speaker verification and currentness checks. Then the owner
answer streams normally; the private gate remains in place.

If the model skips preparation, output remains protected by the existing
fallback. Gemini does not support forced per-response tool choice in the
pinned adapter; do not pretend prompt compliance is a safety boundary or
promise live latency without acceptance. Record whether a request used
preparation and whether a fallback interrupted/re-requested its answer.

Tool-call finality is the plugin's accepted transcript boundary, not proof
that the whole spoken sentence has arrived. A real-SDK prefix/tail regression
preserves this known capture limitation and requires diagnostics to flag the
unsaved tail. Complete capture and provider tool selection remain live
acceptance checks; this patch does not certify either from synthetic events.

When the fallback cancels a context-withheld handle, LiveKit can report a
speaking-to-listening transition without an audible answer. Do not clear that
request's final-input wait while project repair is pending. Existing repair
and final-input bounds still apply; ordinary completed playback keeps its
usual cleanup.

System greetings, baseline/read-only tool exposure, Hello, speaker thresholds,
explicit mutation guards and audio-device/AEC lifetime stay unchanged. The
unenforced historical fast path stays available under its existing policy.

## Verification

Use actual pinned AgentSession/plugin with synthetic server events and real
memory storage. A blocking prepare call must finalize the correct input,
wait for its own speaker verdict, deliver project context and allow the first
answer frame before a deliberately delayed answer turn-complete. Require no
discarded spoken answer and no duplicate replacement on this successful path.
Repeat for a same-wake follow-up, owner barge-in, non-owner/unknown speaker,
speaker switch, skipped tool, absent final input, consent refusal and closure.
Retain existing fallback regressions explicitly. Measure speech-end to first
audio separately from model generation and verification work.

Offline evidence qualifies ordering, not provider tool selection or hardware
timing. Final acceptance uses a fresh isolated Free-lane lab at the exact
published SHA, with latency and privacy graded separately.
