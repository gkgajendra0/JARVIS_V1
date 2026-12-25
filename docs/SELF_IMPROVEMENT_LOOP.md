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
| Failure signals | `jarvis.improvement.signals` | Hands tasks that failed, had an unknown effect, did nothing or could not be planned, and owner corrections ("गलत", "wrong") become incidents. Since 24 Dec also: owner speech of 1 s+ that never became a transcript (the request was silently lost), and operator goals that ended failed or unconfirmed. No transcript text is stored. |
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

Operator suite (24 Dec 2026): `operator_safety` locks which operator steps
need the owner's spoken yes (Enter, Ctrl+W/S/P; Enter only free where a full
view shows no send-like control and 5+ controls), which chords are refused,
when "done" is accepted on screen, and that the brain cannot pre-confirm a
step. 21/21 at the first baseline.

## Stage 3 piece built: proposals

`python -m jarvis.improvement.proposal --base origin/main` runs the scoreboard
on a candidate branch, compares it with the baseline as it is on the base
branch (not the candidate's copy), checks the changed files against the
protected core, and writes the pull-request summary plus one sentence JARVIS
can say ("hands_app_grounding: 22 of 22 now pass (was 20). Nothing got
worse. Should I add it to main?"). Exit status 0 only when nothing got worse
and the protected core is untouched. A proposal is never a merge.

## Owner boundaries (25 Dec 2026)

1. The coding agent runs on the owner's Windows PC first; the design must let
   it move to GitHub later without major changes.
2. Three-day observation after every production merge: regressions,
   performance, reliability, recurring failures.
3. The agent may investigate, research, fix on separate branches, run tests and
   open pull requests without waiting for approval.
4. Security fixes are prepared and tested automatically, never merged without
   the owner.
5. Automatic rollback only for objectively verified critical regressions, with
   safeguards and a notification.
6. Notify only: a fix ready for review, a critical issue, the owner's
   intervention needed.

## Stage 3: the builder (`jarvis.improvement.builder`)

`python -m jarvis.improvement.builder run [--security]`, scheduled daily at
03:30 on the PC by `tools/windows/Register-JarvisImprovementBuilder.ps1`.

1. Work: the top fix brief not tried in 7 days, or `pip-audit` advisories.
2. A git worktree on `jarvis/fix/<slug>-<date>` (or `jarvis/security/...`)
   from `origin/main`, under the improvement folder: never the running JARVIS
   folder, never the owner's data.
3. The `Executor` does the change. Today `ClaudeCodeExecutor`: `claude -p` in
   the worktree, edits plus `pytest`/`ruff`/`git diff|status|log` only, web
   research allowed, no credentials in its environment (so it uses the
   owner's Claude sign-in, no API spend), told the repository is public.
4. JARVIS's own gates: something changed; no protected path; ruff on changed
   files; the changed and brief tests pass (a change without a test is not
   proposed; security runs the whole suite); commit; `proposal` (nothing worse).
5. Green: push, open a DRAFT pull request (public part of the brief only:
   symptoms, evidence and personal folder names are stripped), one "review"
   notice. Otherwise the worktree is removed and the attempt recorded quietly.
   At most 2 attempts a day; `builder status` lists them.

Moving to GitHub later: replace the executor with one that files the brief as
an issue for a GitHub workflow running the same agent; the workflow then runs
`builder` steps 4-5 (`proposal`, protected check, tests) in CI. Steps 1, 2, 4
and 5 do not change.

## Stage 3: version watch and rollback

- `jarvis.improvement.deployments` + `guard` (called by the supervisor): each
  started commit is a version, watched for 3 days with the previous one as
  rollback target. Automatic rollback only when the new version fails
  `scoreboard --check` on the PC, fails to start 3 times, or exits
  unexpectedly 3 times in 30 minutes; only inside the window; only to a
  version that started at least once; once per version; never with
  uncommitted changes; an unknown scoreboard result is not proof. The owner
  is told every time. `JARVIS_VERSION_WATCH=off` disables it.
- `jarvis.improvement.watch`: failures a day, new recurring problems,
  spoken-turn latency and event-loop stalls compared with the week before;
  `watch.md` at every start; one notice if a version ends its window worse.
- `jarvis.improvement.notices`: only critical, intervention and review;
  deduplicated; spoken after the first answer of a conversation, critical
  first, at most two per conversation.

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
