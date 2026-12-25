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
import ast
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
    weakened: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Ready to ask the owner: nothing got worse, no existing test removed
        or weakened, protected core untouched."""

        return not self.regressions and not self.protected and not self.weakened

    def sentence(self) -> str:
        """One line JARVIS can say to the owner."""

        if self.regressions:
            return (
                "I tried a change but it made something worse, so I am not "
                f"proposing it ({self.regressions[0]})."
            )
        if self.weakened:
            return (
                "I tried a change but it removed or weakened an existing test, so "
                f"I am not proposing it ({self.weakened[0]})."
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
        lines.append(
            "- Existing tests: "
            + (
                "none removed or visibly weakened (supplemental check)"
                if not self.weakened
                else "REMOVED OR WEAKENED: " + "; ".join(self.weakened)
            )
        )
        lines.append(f"- Files changed: {len(self.changed_files)}")
        return "\n".join(lines) + "\n"


def compare(
    results: list[SuiteResult],
    baseline: dict[str, Any],
    changed_files: list[str],
    weakened: list[str] | None = None,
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
        weakened=tuple(weakened or ()),
    )


# -- tests that got weaker ------------------------------------------------------

_SKIP_MARKS = {"skip", "skipif", "xfail"}


def _test_facts(source: str) -> dict[str, tuple[int, bool]]:
    """Each test function: (number of checks, skipped or expected to fail).

    Checks are assert statements and pytest.raises / pytest.warns uses; an
    assert of a constant (``assert True``, ``assert 1``) is not a check.

    SUPPLEMENTAL ONLY (review 25 Dec): counting checks catches careless
    weakening, not a determined one (a real assertion can be replaced by a
    trivial one that still counts). Test integrity rests on independent
    tests: the scoreboard (protected), main's own versions of every changed
    test run against the candidate (the builder), GitHub CI, and review.
    """

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    facts: dict[str, tuple[int, bool]] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}::")
            elif isinstance(
                child, ast.FunctionDef | ast.AsyncFunctionDef
            ) and child.name.startswith("test"):
                checks = 0
                for inner in ast.walk(child):
                    if (
                        isinstance(inner, ast.Assert)
                        and not isinstance(inner.test, ast.Constant)
                    ) or (
                        isinstance(inner, ast.Attribute)
                        and inner.attr in {"raises", "warns"}
                        and isinstance(inner.value, ast.Name)
                        and inner.value.id == "pytest"
                    ):
                        checks += 1
                skipped = any(
                    _SKIP_MARKS
                    & {n.attr for n in ast.walk(d) if isinstance(n, ast.Attribute)}
                    for d in child.decorator_list
                )
                facts[f"{prefix}{child.name}"] = (checks, skipped)

    visit(tree, "")
    return facts


def weakened_tests(
    base_sources: dict[str, str | None], head_sources: dict[str, str | None]
) -> list[str]:
    """Existing tests the change removed, skipped or gave fewer checks.

    Keys are test file paths; None means the file does not exist on that side.
    New tests are always fine; renaming a test counts as removing it.
    """

    problems = []
    for path in sorted(base_sources):
        before = _test_facts(base_sources[path] or "")
        after = _test_facts(head_sources.get(path) or "")
        for name, (checks, skipped) in sorted(before.items()):
            if name not in after:
                problems.append(f"{path}::{name} removed")
                continue
            now_checks, now_skipped = after[name]
            if now_skipped and not skipped:
                problems.append(f"{path}::{name} now skipped")
            elif now_checks < checks:
                problems.append(
                    f"{path}::{name} has fewer checks ({now_checks} < {checks})"
                )
    return problems


def _source_at(ref: str | None, path: str, cwd: Path | None) -> str | None:
    if ref is None:
        file = (cwd or Path.cwd()) / path
        return file.read_text(encoding="utf-8") if file.is_file() else None
    out = subprocess.run(
        ["git", "show", f"{ref}:{path}"],
        capture_output=True,
        text=True,
        cwd=cwd,
        check=False,
    )
    return out.stdout if out.returncode == 0 else None


def weakened_against(
    base: str, files: list[str], *, cwd: Path | None = None
) -> list[str]:
    tests = [f for f in files if f.startswith("tests/") and f.endswith(".py")]
    base_sources = {f: _source_at(base, f, cwd) for f in tests}
    base_sources = {f: src for f, src in base_sources.items() if src is not None}
    head_sources = {f: _source_at(None, f, cwd) for f in base_sources}
    return weakened_tests(base_sources, head_sources)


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
    files = changed_files(args.base)
    proposal = compare(
        run_all(args.evals),
        baseline_at(args.base),
        files,
        weakened_against(args.base, files),
    )
    text = proposal.markdown()
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0 if proposal.ready else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
