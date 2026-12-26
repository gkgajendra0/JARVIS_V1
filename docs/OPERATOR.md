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

## The execution contract (reviews 25 Dec 2026)

Generic for every application; enforced by JARVIS (`jarvis.operator.outcome`),
not by the brain's prompt. Protected from autonomous change.

- **Every effect is recorded.** Each step that can change something is an
  Effect: requested → authorized (the owner's yes, when needed) → attempted
  → delivered / unknown / not done; "invalidated" when the owner corrected
  the task before it ran. Its identity is the action, the app, the control's
  name (never its short-lived ref) and the payload.
- **Done is checked against that record.** The evidence must be a phrase on
  one line, with no negation on it, new since the task began and about the
  task; OCR tolerance is a misread letter in a long word (or 0/o-type
  confusions), never another word. In a window with a send/submit control,
  or after any consequential step, done requires a consequential step the
  owner authorized to have been delivered after the text was entered, that
  text gone from every input box, and the text showing as a new line that
  is not editable. This does not depend on the goal's language.
- **Unknown outcomes.** An effect with an unknown outcome blocks "done". A
  step that needed the owner's yes (sending, deleting, paying...) is never
  repeated when its outcome is unknown: an unchanged screen does not prove a
  message did not reach a server. The task ends "unconfirmed" and JARVIS asks
  the owner to check. Other steps are repeated only if JARVIS observes no
  change on the screen since just before they ran. The brain's word is not
  evidence.
- **Recipient.** JARVIS cannot know who a chat belongs to, so it does not
  claim to. The confirmation question names the window JARVIS reads (and, in
  a window with a send control, asks the owner to check it is the right chat
  or recipient); "done" says "sent ... in <window>", never "sent to <name>".
- **Corrections.** Each owner correction is a new revision; a step decided
  under an older revision is never attempted, also when the correction
  arrives while the owner is being asked to confirm it.
- **Picture clicks** are judged by the actionable control under the point,
  or, when none, by the whole text line the label matched ("account" inside
  "Delete account" is a delete); a spot nothing identifies needs the owner's
  yes (`unverified`).
- **Spending.** Every call, each retry too, reserves its maximum cost first
  and is refused if that could pass the daily limit; the real cost settles
  the reservation; a call whose billing is unknown stays counted. The total
  is shared by every task of the day. A damaged record locks paid calls for
  the rest of the day, durably; the damaged file is kept. If a reservation
  cannot be saved, no call is made; if a cost cannot be saved after a call,
  that ledger makes no further calls (fail closed).
- **Stopping** always ends a task as "stopped".

Known limit: an incoming message with exactly the sent text, arriving in the
same moment, cannot be told from the sent one by reading the screen.
