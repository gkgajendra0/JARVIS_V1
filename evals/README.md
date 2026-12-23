# JARVIS scoreboard suites

These files decide whether a change makes JARVIS better. The self-improvement
loop is measured against them, so it must never change them.

- `*.jsonl`: one case per line, fictional data only (no owner names, no
  recordings). `//` lines are comments.
- `app_catalog.json`: the fictional installed-app list the Hands suites use.
- `baseline.json`: the accepted scores and the known failing cases.

Run: `python -m jarvis.improvement.scoreboard` (scores),
`--check` (fail on any drop or newly failing case), `--write-baseline`
(record new scores; only in a change the owner approves).

Protection: `.github/CODEOWNERS` assigns this folder and the scoring code to
the owner. Turn on "Require review from Code Owners" for `main` in the
repository's branch protection so no change here can merge without the
owner's review.

A score below 100% is expected: failing cases are the known gaps the
improvement loop works on. Fixing a gap raises the score; the new baseline is
part of that same reviewed change.
