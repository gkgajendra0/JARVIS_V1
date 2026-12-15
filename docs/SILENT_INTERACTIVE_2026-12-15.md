# Silent interactive Hands: first qualification slice

Base: 3909fc2bf3ef83bb24006ed3e682c4c2c78a7cd9.

Owner direction: Gemini voice; one complete spoken instruction at a time;
maintain current desktop context; no routine success announcements while the
owner observes the screen; no app-specific workflow scripts or whole-goal
preplanning for a sequence of separate user instructions.

## Implemented

Opt-in `JARVIS_HANDS_SILENT_INTERACTIVE=1` on the existing latency-optimized
voice tool. A verified single direct local app/window/volume/display change
returns the SDK's ToolResult with reply_required=False. This is not an
authorization change. Explicit verification on the native result AND its
observation is required. Reads, ambiguity, failure, partial/unverified outcomes,
arbitrary UI plans, and unsupported providers keep their original reply policy.
Default is off. No paid OpenAI API is required.

Exact dependency source examined:
- https://github.com/livekit/agents/blob/livekit-agents%401.8.3/livekit-agents/livekit/agents/llm/tool_context.py (ToolResult)
- https://github.com/livekit/agents/blob/livekit-agents%401.8.3/livekit-agents/livekit/agents/llm/utils.py (make_function_call_output)
- https://github.com/livekit/agents/blob/livekit-agents%401.8.3/livekit-plugins/livekit-plugins-google/livekit/plugins/google/realtime/realtime_api.py (NON_BLOCKING non-Vertex silent scheduling)
- https://docs.livekit.io/reference/agents/events/

The SDK tests the serialized no-reply flag. That is not proof that the actual
remote model never emits proactive audio. Real voice playback and subsequent
user-turn identity must be checked on Windows.

## Not implemented or qualified by this slice

The direct proposal set deliberately excludes application-content UI plans.
The existing verified execution context handles some references, but it is not
a live desktop state model. A generic interactive application-control lane
requires real UIA evidence and scoped stable control references, current app
and window revalidation, exact-literal checks, independently verified effects,
and authorization for each accepted complete instruction. It must distinguish
type from send; a send requires an explicitly authorized intended destination
and draft. Never guess a contact. Read-only UI observation and native action
admission should be qualified separately before bypassing the secondary
planner for such operations. Avoid app-specific workflows and grammar growth.

The 3909fc2b text test failed before multi-step execution: free fallback ate the
first-action budget; a dispatched paid request was cancelled without usage,
and subsequent calls were denied. These failures and the audio fixes are
still unresolved/unqualified on the owner's machine. This slice does not
change the deadline, spending ledger, planner, Authority, Windows Hello,
microphone or execution engine. No new paid test should be run merely to
qualify no-reply behaviour.

## Promotion

Run CI against the isolated branch. Do not merge, install or activate on the
basis of this small slice. Complete direct UI qualification and integrate the
actual voice test only when the remaining blockers are addressed. For silent
success specifically, observe that an eligible action is verified, no routine
reply audio follows, the next independent instruction is accepted, and reads
and errors are still spoken. Do not treat a silence or an absent result as
execution success.
