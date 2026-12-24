# JARVIS operator

Owner decision, 24 Dec 2026, after the operator bench (`tools/operator_bench`,
results in the project doc `claude/operator-bench-20261224.md`).

## What it is

One background agent that carries out a PC goal ("open WhatsApp and message
Akash 'on my way'"). Gemini Live no longer clicks step by step: it calls
`operator_start` with the goal and answers at once. The operator loops:

1. **Look**: open windows; the controls of the app it works in; a picture and
   its text (OCR) when the app hides its controls (WhatsApp).
2. **Decide**: the operator brain (paid Gemini, `JARVIS_OPERATOR_MODEL`,
   default `gemini-3.8-flash`) returns 1-4 actions.
3. **Act**: every action is a governed `desktop_interact` step through
   `DesktopSession` (Authority, permits, process identity, audit) or the
   governed `open_app` lifecycle. The operator never touches the desktop itself.
4. **Check**: "done" is accepted only when the evidence the brain names is found
   on screen by JARVIS; otherwise it is reported as unconfirmed.

## The owner during a task

* Talking does not break the task. `operator_steer` passes the owner's own
  words to the next decision; `operator_stop` stops it.
* Consequential steps (send, save, delete, Enter where a Send-like control may
  be, Ctrl+W) still need the owner's spoken yes. The operator asks aloud; the
  answer is taken from the owner's transcript by JARVIS itself, never from the
  model. A no stops the task.
* Results and questions are spoken through the active conversation, which stays
  open while the operator works; with none active they are spoken at the next.

## Governed path changes made with it

* `CTRL+T`, `CTRL+N`, `CTRL+TAB`, `CTRL+SHIFT+TAB`, `CTRL+SHIFT+T` are allowed;
  `CTRL+W` is allowed but confirmed first (it can close unsaved work).
* A plain Enter runs without asking where the newline-safe rule holds (a complete
  observation with no send-like control) and at least 5 controls are seen.

## Settings

| Setting | Default |
|---|---|
| `JARVIS_OPERATOR` | `on` when the desktop engine is on and `JARVIS_GEMINI_PAID_API_KEY` is set; `off` restores Live step-by-step |
| `JARVIS_OPERATOR_MODEL` | `gemini-3.8-flash` |
| `JARVIS_OPERATOR_DAILY_LIMIT_INR` | `50` (rupees per day; past it the operator stops and says so) |

Spend is kept in `operator_spend.json` next to `machine.json` (date, rupees,
call count). Limits per goal: 30 steps, 5 minutes.
