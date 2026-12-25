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

## Stage 3: the builder (`jarvis.improvement.builder`), not active until the owner approves

Owner boundaries (25 Dec 2026): the coding agent runs on the owner's PC first,
GitHub later; it may investigate, research, fix on branches and open draft
pull requests without waiting; security fixes are prepared and tested, never
merged; notices only for fix-ready, critical or intervention.

Trust boundary (reviews 25 Dec):
- **Trusted, on the PC (main's code):** picks a fix brief or `pip-audit`
  advisories; clones the public repository into a throwaway run folder (never
  the production checkout or its `.git`; hooks off); gives the model only the
  public, redacted part of the brief; reads the agent's patch as data (no
  links, submodules, unsafe paths; agent files never read through links);
  refuses protected-core changes and private data (`privacy.py`: secrets,
  e-mails, phones, personal paths, the owner's local term list); commits
  FIRST, then has that exact commit validated; publishes exactly that commit
  (remote branch verified to point at it) as a draft pull request naming the
  commit and the diff digest.
- **Untrusted, in throwaway containers (`sandbox.py`):** the coding agent
  (Claude token only, Claude API only) in its own writable clone; then, each
  on its own fresh copy of the committed change: clean dependency install
  from the commit's own dependency list plus a rescan of the exact installed
  versions (PyPI only; a missing, malformed or incomplete scan fails); ruff;
  the change's tests; **main's own versions of every changed existing test**
  run against the candidate; the scoreboard proposal (no network, no
  credentials). Unprivileged user, no capabilities, read-only root, limits.
- The removed/weakened-test count (`proposal.weakened_tests`) is a
  supplemental check only; integrity rests on the independent tests above,
  the protected scoreboard, GitHub CI and the owner's review.
- **Publishing identity:** the builder's own GitHub account and token
  (this repository only, contents + pull requests); it refuses to publish as
  the owner, so it can never produce the owner's `/approve-protected <sha>`.
- **Protected from autonomous change:** the whole `src/jarvis/improvement/`
  package, `tools/builder/`, `tools/ci/`, the activation script, the
  supervisor and release controls (`protected.py`).
- **Durable:** `builder.db` + an OS lock (one run; crashed runs recovered,
  an existing PR recorded); `notices.db` claim -> speak -> confirm.
- **Acceptance bound to the exact builder:** `builder acceptance` (isolation
  probes, privacy canary, one real Claude Code run with clean install,
  sandboxed tests and a draft PR that is published then withdrawn) records
  the builder-files hash and sandbox image; the scheduled run pauses with one
  notice whenever they no longer match. `Register-JarvisImprovementBuilder.ps1`:
  checks, `-SaveToken`, `-Acceptance`, `-Activate` (typed ACTIVATE).

## Stage 3: production on release slots (`jarvis.promotion.owner_release`)

Owner decision 25 Dec: every production update runs from an exact Phase-7
release slot, is watched for three days, and can return to the Last Known
Good. Owner-merged commits do not have Phase-7's governed evidence, so the
module reuses the release mechanics (slots, active / Last Known Good /
recovery records the production supervisor starts from, the compatibility
rules) under an honest `promotion_owner_<sha>` record instead of inventing it.
`deploy` (replacing `git pull`): commit must be on origin/main; it runs on its
own Python environment built from its own dependency list (`release_env`,
shared by releases with the same dependencies), so updates never change what
the Last Known Good runs on; every start path uses it, and so does the
scoreboard run on the release. A release whose own environment is missing or
broken is never started on another interpreter: it goes straight back to the
Last Known Good, whose environment is checked again at that moment (if that
one is broken too, the owner is told). Watch: real
exposure (runtime, spoken turns, tasks done/failed, failures, latency,
stalls, crashes); no use is insufficient evidence (window extends to 14 days,
then the owner is asked). Automatic rollback only for 3 failed starts, 3
crashes in 30 minutes or a failing scoreboard on the release, and only when
safe (same schema versions, unchanged machine configuration, the Last Known
Good's environment present and healthy - checked at deploy time and again at
rollback time - once per release); otherwise the owner is told.
The owner's procedure: `docs/WINDOWS_ACCEPTANCE.md`.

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
