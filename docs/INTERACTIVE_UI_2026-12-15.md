# Direct interactive desktop context — qualification candidate

Parent: ddad03ed4e1a860f1b9fd858ac78fc0cf1b0b617 (reviewed silent success).

## Implemented

Opt-in JARVIS_HANDS_INTERACTIVE_UI=1. No new provider or tool enum, no app-specific
workflow, no natural-language grammar expansion. Single Live proposal through
the existing use_computer actions_json field. Existing structural admission,
app resolver, canonical Authority, permit and request lease are retained.
The direct lane handles inspect, local accessible-element search, get_value,
and focus only. Search is a bounded search of the observed accessibility tree,
not an application-level chat/content search.

Session state is derived from a verified app open or scoped UI result. It expires
after 60 seconds or two USER generations. A different/failed/ambiguous operation
clears the state. Explicitly named targets must be present in the current request.
For a control read/focus, the same catalog identity, exact HWND/PID and exact
observed selector/type/name must be re-established. The intended app must have
one foreground window. No selector guessing, no automatic fallback after the
direct execution begins, no repeat of an uncertain mutation. A focus success
requires actual get-focused readback. Private reads remain governed, including
the observation needed before focus.

The pinned WinApp CLI v0.7.1 source (UiListWindowsCommand, UiInspectCommand,
UiGetFocusedCommand, UiElementScrubber) establishes array-shaped list-windows
JSON, nested inspect windows/elements, get-focused hasFocus/element, and
window-handle targeting. See:
https://github.com/microsoft/WinAppCli/blob/v0.7.1/docs/ui-automation.md

## Limits

This is NOT the full WhatsApp workflow. The existing desktop executor explicitly
blocks send, share, save, delete and other persistent/high-risk UI terms.
Do not weaken those restrictions or reclassify external effects as reversible
local changes. Direct typing and general activation still require separate
admission and postcondition design, including secure controls, exact literal
data, draft/recipient verification, and appropriately scoped authority.
An exact selector/handle is not a permanent object identity and a bounded
inspection is not a complete desktop view. The candidate does not qualify
arbitrary UI mutation. Verified direct focus uses the existing optional silent
success mechanism; inspection, search, readback and failed focus remain spoken.
The Live model chooses the semantic action; structural and material checks do
not independently prove all possible natural-language intents. Direct content
mutation is therefore deliberately excluded.

No changes to secondary planner deadlines, paid budget policy, wake/audio,
Windows Hello, autonomous execution, or the reviewed silent-success allowlist.
No physical test requested for this partial implementation.
