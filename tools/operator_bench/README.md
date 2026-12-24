# Operator bench

Measures which brain (Gemini or Claude) and which mode can run everyday PC
tasks, and how fast and at what cost, before JARVIS gets its background
operator. A lab tool: it does not change JARVIS, its memory or its settings.

* **step** mode: the brain sees the window's controls at every step.
* **plan** mode: the brain writes the whole plan once; the PC finds each
  control itself and asks the brain again only if a step cannot be done.

Eyes and hands are JARVIS's HCU engine. Enter, Send/Submit/Delete and Ctrl+S
wait for you to type `y`; payment, sign-in, password, settings and install
controls are refused.

What goes to the brain: the task, window titles and the names of the controls
in the active window (a screenshot too only with `--screenshot`). The results
file keeps timings, token counts and cost, not screen text.

## Keys

| Brain | Needs |
|---|---|
| `gemini-flash-free` | `GOOGLE_API_KEY` (the free key JARVIS already uses) |
| `gemini-flash`, `gemini-pro` | `JARVIS_GEMINI_PAID_API_KEY` |
| `claude-haiku`, `claude-sonnet`, `claude-opus` | `ANTHROPIC_API_KEY` |

## Run on the PC

```powershell
cd E:\Jarvis\App
git fetch origin; git checkout claude/operator-bench
.\.venv\Scripts\Activate.ps1
$env:PYTHONPATH = "src"

# see the tasks
python tools\operator_bench\operator_bench.py --list

# first try: free Gemini, both modes, two simple tasks
python tools\operator_bench\operator_bench.py --brain gemini-flash-free --only chrome_new_tab --only notepad_write

# everything, with the WhatsApp/YouTube placeholders filled in
python tools\operator_bench\operator_bench.py --brain gemini-flash-free --brain claude-haiku `
  --var contact="NAME" --var message="test from JARVIS" --var song="SONG"

# the table again later
python tools\operator_bench\operator_bench.py --summary
```

Runs start by themselves (`--pause` waits for Enter before each). Keys and text
never go into the terminal; Enter asks you only where a Send-like button is on screen. After each task the PC checks the result on screen
itself (app, window title, text present); "false done" in the table counts
the runs where the brain said done but the screen check failed. Only the tasks
nothing can check (closing a tab, whether a message really went) ask you.
`--ask` also asks you after checked tasks, to audit the checks.
