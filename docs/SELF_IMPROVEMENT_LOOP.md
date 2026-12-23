# JARVIS self-improvement loop

Owner decision, 23 Dec 2026: JARVIS should repair and upgrade itself across
every part, proving each change and asking the owner before it reaches main.
Research and blueprint: the "Self-repairing, self-upgrading JARVIS" doc
(23 Dec 2026). This file tracks what is built.

## The loop

Find a weakness or a better technology -> build a candidate in a sandbox ->
score it against the current version -> shadow-run it -> owner approval ->
release with a trial and automatic rollback -> record the result.

Protected core (never changed by the loop itself): permissions and policy,
spending limits, the scoreboard (`evals/`, `src/jarvis/improvement/scoreboard.py`),
rollback.

## Stage 1a (built): notice and measure

| Piece | Where | What it does |
| --- | --- | --- |
| Failure signals | `jarvis.improvement.signals` | Hands tasks that failed, had an unknown effect, did nothing or could not be planned, and owner corrections ("गलत", "wrong") become incidents. No transcript text is stored. |
| Incident lifecycle | `jarvis.incidents.service` | Recovery marks open incidents mitigated; the same problem again reopens one incident and counts up. |
| Improvement report | `python -m jarvis.improvement.report --days 7` | Problems ranked by how often they happened; 3+ times in the window, or error severity, = improvement candidate. |
| Scoreboard | `python -m jarvis.improvement.scoreboard [--check]` | Locked, deterministic suites per part with a baseline; `--check` fails on any drop or newly failing case. Runs in CI via `tests/test_scoreboard_gate.py`. |

First baseline (23 Dec 2026): hands_app_grounding 81%, hands_completion 100%,
owner_correction 85%, voice_output_safety 33%.

First loop through the gaps (23 Dec 2026, same day): all four suites at 100%
after fixes, and the suites grew (voice 6 to 10 cases, grounding 21 to 22,
corrections 13 to 15). Closing the grounding gap found a real fault: the
Devanagari word "ओपन" (open) grounded to the app Paint. Fixed: a spoken name
must start with the name's first sound.

## Next stages

1. Stage 1b: tracing of every turn, tool call and cost (OpenTelemetry GenAI,
   local); model-based suites (memory recall, speech) on the free tier.
2. Stage 2: more runtime repair policies (provider fallback with circuit
   breaker, action verification).
3. Stage 3: self-fix pilot: an improvement candidate becomes an engineering
   change; a coding agent writes the fix on a branch; the scoreboard gate and
   tests decide; the owner approves the merge.
4. Stage 4: scouts (dependencies, models, research) and shadow runs; Phase 7
   update with trial and rollback switched on.
5. Stage 5: the Phase 10A control loop picks targets; weekly owner report.
