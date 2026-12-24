"""Proposals: what a candidate change did, in words the owner can judge.

Stage 2 of the self-improvement loop. Whoever builds a candidate (the coding
agent, a person), the proposal is made the same way: the scoreboard is run on
the candidate and compared with the accepted baseline, the changed files are
checked against the protected core, and the result is one short summary for
the pull request and one sentence JARVIS can say:

    "I fixed hands_app_grounding: 22 of 22 now pass (was 20). Nothing got
    worse. Should I add it to main?"

A proposal is never a merge: the owner approves on GitHub, and the gates
(tests, scoreboard ``--check``, ``protected-paths``) still run there.

    python -m jarvis.improvement.proposal [--base origin/main] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jarvis.improvement.protected import protected_changes
from jarvis.improvement.scoreboard import (
    BASELINE,
    EVALS_DIR,
    SuiteResult,
    regressions,
    run_all,
)


@dataclass(frozen=True, slots=True)
class SuiteChange:
    suite: str
    before_passed: int | None
    before_total: int | None
    after_passed: int
    after_total: int
    fixed: tuple[str, ...]
    broken: tuple[str, ...]

    @property
    def improved(self) -> bool:
        return bool(self.fixed) or (
            self.before_passed is not None and self.after_passed > self.before_passed
        )


@dataclass(frozen=True, slots=True)
class Proposal:
    changes: tuple[SuiteChange, ...]
    regressions: tuple[str, ...]
    protected: tuple[str, ...]
    changed_files: tuple[str, ...]

    @property
    def ready(self) -> bool:
        """Ready to ask the owner: nothing got worse, protected core untouched."""

        return not self.regressions and not self.protected

    def sentence(self) -> str:
        """One line JARVIS can say to the owner."""

        if self.regressions:
            return (
                "I tried a change but it made something worse, so I am not "
                f"proposing it ({self.regressions[0]})."
            )
        improved = [c for c in self.changes if c.improved]
        if improved:
            parts = []
            for change in improved:
                was = (
                    f" (was {change.before_passed})"
                    if change.before_passed is not None
                    else ""
                )
                parts.append(
                    f"{change.suite}: {change.after_passed} of {change.after_total} "
                    f"now pass{was}"
                )
            what = "; ".join(parts)
        else:
            what = "no score changed"
        protected = (
            " It touches protected files, so it needs your label first."
            if self.protected
            else ""
        )
        return f"I have a change ready: {what}. Nothing got worse.{protected} Should I add it to main?"

    def markdown(self) -> str:
        lines = ["## Proposal", "", self.sentence(), "", "### Scoreboard", ""]
        lines += [
            "| Suite | Before | After | Fixed | Newly failing |",
            "| --- | --- | --- | --- | --- |",
        ]
        for c in self.changes:
            before = (
                f"{c.before_passed}/{c.before_total}"
                if c.before_passed is not None
                else "new suite"
            )
            lines.append(
                f"| {c.suite} | {before} | {c.after_passed}/{c.after_total} | "
                f"{', '.join(c.fixed) or '-'} | {', '.join(c.broken) or '-'} |"
            )
        lines += ["", "### Gates", ""]
        lines.append(
            "- Scoreboard: "
            + (
                "no regressions"
                if not self.regressions
                else "; ".join(self.regressions)
            )
        )
        lines.append(
            "- Protected core: "
            + (
                "untouched"
                if not self.protected
                else "CHANGED (owner label needed): " + ", ".join(self.protected)
            )
        )
        lines.append(f"- Files changed: {len(self.changed_files)}")
        return "\n".join(lines) + "\n"


def compare(
    results: list[SuiteResult], baseline: dict[str, Any], changed_files: list[str]
) -> Proposal:
    changes = []
    for result in results:
        recorded = baseline.get(result.suite)
        before_failures = set(recorded.get("failures", [])) if recorded else set()
        after_failures = set(result.failures)
        changes.append(
            SuiteChange(
                suite=result.suite,
                before_passed=int(recorded["passed"]) if recorded else None,
                before_total=int(recorded["total"]) if recorded else None,
                after_passed=result.passed,
                after_total=result.total,
                fixed=tuple(sorted(before_failures - after_failures)),
                broken=tuple(sorted(after_failures - before_failures)),
            )
        )
    return Proposal(
        changes=tuple(changes),
        regressions=tuple(regressions(results, baseline)),
        protected=tuple(protected_changes(changed_files)),
        changed_files=tuple(changed_files),
    )


def changed_files(base: str, *, cwd: Path | None = None) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
    )
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def baseline_at(base: str, *, cwd: Path | None = None) -> dict[str, Any]:
    """The accepted baseline as it is on ``base`` (not the candidate's copy)."""

    out = subprocess.run(
        ["git", "show", f"{base}:evals/{BASELINE}"],
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
    )
    return json.loads(out.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--evals", type=Path, default=EVALS_DIR)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    proposal = compare(
        run_all(args.evals), baseline_at(args.base), changed_files(args.base)
    )
    text = proposal.markdown()
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0 if proposal.ready else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
