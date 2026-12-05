# Verified follow-up latency and short-request recovery

Scope: repair the live 01b41a2b failures from the retained lab
`memory-v1-voice-gate-01b41a2b-7676e22be23548818c472adf4d172d13`.
Casual Hindi/Hinglish personality, backchannels, laughter and provider changes
are parked at the user's request.

## Behavior

Honor the provider's explicit `input_transcription.finished` signal in the
Free Gemini adapter. Do not promote an interim, local silence, output EOF,
or a generation-complete event to a final user transcript. Without a provider
final, retain the existing protected fallback. Preserve distinct request ids
and avoid duplicate acceptance at later tool/turn completion. Record boundary
metadata without transcript or audio content. Actual early-final availability
is a live acceptance condition, not an assumption proven by a synthetic event.

An ordinary follow-up may use context already supplied to this exact model
session only after its own canonical transcript and positive owner verdict,
completed local routing, unchanged project selection and no additional context
or routing requirement. Keep the first request, new projects, ambiguous routing,
forget/consent changes and unknown/non-owner speech on the protected path.
Do not discard and regenerate a verified same-context answer merely because
Gemini omitted the preparation tool. Never reuse an older turn's evidence.

Too-short speech remains unknown under the existing 1.5 s quality policy.
After ending and clearing that private session, give one neutral audible
request to repeat in a full sentence through a fresh system-only session,
then offer a bounded fresh listening session. No private fact or original
answer is spoken; no original mutation is replayed. One recovery per wake
activation prevents a loop. The repeat must independently verify. Unknown
for other reasons and positive non-owner evidence do not authorize recovery
of private content.

## Boundaries

No new provider/dependency, speaker threshold change, Hello change, production
activation, main merge, Paid evaluation or agent-operated live inference.
Keep retained labs intact. Keep baseline/read-only tool exposure unchanged.
The user monitors CI manually; report its link/status without waiting loops.

## Acceptance

Real pinned SDK/runtime with synthetic events: provider final before answer
completion, multiple/missing finals, no invented canonical input, same-context
follow-up with omitted tool, routing that needs new context, owner/non-owner
and newer speech during waits. Short owner/other PCM cannot release facts;
neutral recovery uses cleared context, runs once, and a fresh independently
verified repeat can answer. Preserve consent-refusal, forgetting, closure and
restart regressions. Live acceptance must separately measure early-final
availability, first audible response and full capture.
