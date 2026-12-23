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
| Fix briefs | `python -m jarvis.improvement.briefs`; also written by the supervisor at every start to `operations/improvement/` with `report.md` | Each candidate becomes a brief: frequency, symptoms, evidence, the Self Model component (purpose, source, tests, docs), guarding suites, the rules a fix must meet, and the protected paths. Executor-neutral: the input for stage 3. |
| Scoreboard | `python -m jarvis.improvement.scoreboard [--check]` | Locked, deterministic suites per part with a baseline; `--check` fails on any drop or newly failing case. Runs in CI via `tests/test_scoreboard_gate.py`. |

First baseline (23 Dec 2026): hands_app_grounding 81%, hands_completion 100%,
owner_correction 85%, voice_output_safety 33%.

First loop through the gaps (23 Dec 2026, same day): all four suites at 100%
after fixes, and the suites grew (voice 6 to 10 cases, grounding 21 to 22,
corrections 13 to 15). Closing the grounding gap found a real fault: the
Devanagari word "ओपन" (open) grounded to the app Paint. Fixed: a spoken name
must start with the name's first sound.

## Stage 4 pieces already in place

- Dependency scout: `.github/dependabot.yml`, weekly (Saturday 06:00 IST).
  Patch and minor updates come as one grouped pull request, majors one by
  one, plus GitHub Actions. CI and the scoreboard gate check them; the owner
  merges. Nothing merges by itself.
- Model scout for Gemini Live: `jarvis.provider_model_lifecycle` reads
  Google's deprecation page, probes the recommended replacement, migrates and
  rolls back on failure (built before this loop; reused).
- Runtime repair (stage 2): provider resilience with retries and target
  cooldowns (`jarvis.provider_resilience`, `jarvis.model_routing.health`);
  supervisor restart with bounded budget and rollback; repair attempts
  interrupted by a supervisor stop are closed as inconclusive.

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
