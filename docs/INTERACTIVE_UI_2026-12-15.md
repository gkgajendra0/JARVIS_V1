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

## Independent review and corrections (Claude, 15 Dec)

Reviewed `ddad03ed..c07316d9` against the winapp **v0.7.1 tag source**
(`microsoft/winappCli` e3cd0b94), the real Notepad `inspect` output captured on
the owner's machine (Stage B, 15 Dec) and the production voice path.

**Confirmed and kept.**
* Element fields are always written: `UiJsonContext` is CamelCase with
  `WhenWritingNull`, and `IsEnabled`/`IsOffscreen` are non-nullable bools.
* The lane is governed end to end. The tool maps `operation_hint="planner"` to
  empty, and execution goes through `LeaseAwareCapabilityRuntime` →
  `CapabilityRuntime` (Authority, OPA, one-time permit). `DIRECT_USER` reads and
  focus get `direct_intent` with no Windows Hello.
* Existing blocked persistent/high-risk UI terms still refuse selectors and
  queries.
* There is no canonical-parser precedence conflict.

**Corrected.**
1. *CI blocker:* Ruff I001 in `hands_goal_tools.py`.
2. *High — false verified "not found".*
   * Search filtered, and focus/get_value matched, a candidate list already
     truncated to 60.
   * Reproduced: in a 71-control window, `search "Send"` returned `[]` with
     `verification_passed`.
   * Search and control revalidation now use winapp's own window-scoped
     `ui search -w` (`SearchAsync`). It covers the whole tree, resolves a slug
     to zero or one element exactly, and prefers an exact AutomationId.
   * 60/25 are reporting limits only, and truncation is reported.
3. *High — real windows exceed the output bound.*
   * Every action ran a full `inspect` at depth 8.
   * The measured real output is 566 characters per element (Notepad: 52
     elements, 29.4 KB), so the adapter's 100,000-character cap is hit at
     about 175 elements.
   * Only the explicit `inspect` action walks the tree now. An oversized window
     returns "ask me to find a specific element" instead of a generic failure.
4. *Medium — failure reporting.* A pre-action refusal of `focus` was reported as
   `outcome_unknown`. Failures before `ui focus` runs are now `no_effect`, as
   are winapp's documented no-effect codes. Only post-command failures are
   unknown.
5. *Medium — same-named controls.* Several observed controls with the same name
   could be chosen by the model alone. Now the owner must say which one, by its
   type or its exact selector.
6. *Medium — several windows.* Any app with more than one visible window was
   refused. The single foreground window (the one the owner sees, including an
   owned dialog) is now selected. Window and selector revalidation is unchanged.
7. *Low — context after a refusal.* A refusal that ran nothing cleared the
   verified context, forcing the owner to re-name the app. It now survives;
   every action revalidates anyway.

**Not corrected — prerequisite for typing, activation and sending.**
* v0.7.1 `list-windows -a <name>` resolves its target in three tiers: an exact
  process name, then a process name *containing* the string, then a window
  *title* containing it.
* JARVIS passes the catalogue display name, and nothing binds the chosen window's
  process to the resolved catalogue identity. This applies equally to the
  existing `open_app` verification (`winapp status`).
* The correct fix is native: compare the window's AppUserModelID
  (`SHGetPropertyStoreForWindow` / `GetApplicationUserModelId`) or the process
  image path with the catalogue `app_id`. That needs physical validation
  (packaged, Win32 and UWP frame-hosted apps).
* A process-name guard was rejected: it would cut off apps such as Microsoft
  Edge and Teams, which winapp reaches only by title.

**Tests.** `tests/test_interactive_ui_integration.py` drives the real voice tool,
lease runtime, `CapabilityRuntime` (one test with real Authority and OPA),
structured executor and winapp adapter against an argv-level winapp v0.7.1
stand-in, with the cloud planner forbidden. Run against unmodified `c07316d9`,
5 of its 10 tests fail on the defects above.
