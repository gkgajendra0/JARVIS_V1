"""The builder: a fix brief becomes a tested draft pull request, by itself.

Owner decisions 25 Dec 2026:
- the coding agent runs on the owner's Windows PC first, built so it can move
  to GitHub later without major changes;
- it may investigate, research, implement fixes on separate branches, run
  tests and raise pull requests without waiting for approval;
- security fixes are prepared and tested the same way, never merged;
- nothing reaches main without the owner (merging stays on GitHub).

One run (``python -m jarvis.improvement.builder run``):

1. pick the top fix brief not tried in the last 7 days (the supervisor writes
   briefs at every start) or, with ``--security``, the dependency advisories
   from ``pip-audit``;
2. make a git worktree on a new branch ``jarvis/fix/<slug>-<date>`` from
   ``origin/main``: the running JARVIS folder and the owner's data are never
   touched;
3. hand the brief to an ``Executor`` (today: Claude Code, headless, in the
   worktree only, with file edits and a short list of commands allowed, no
   credentials in its environment);
4. gates, run by JARVIS itself, not by the agent: something changed; no
   protected file changed; ruff; the tests the change touches plus the
   brief's tests; the scoreboard proposal (nothing got worse);
5. all green: commit, push the branch, open a DRAFT pull request with the
   proposal, and queue one "review" notice for the owner. Not green: the
   worktree is removed, the attempt recorded, nobody disturbed.

Moving to GitHub later replaces step 3's executor (an issue picked up by a
GitHub workflow); steps 1, 2, 4 and 5 stay as they are.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from jarvis.improvement import notices
from jarvis.improvement.protected import PROTECTED_PATHS, protected_changes

RETRY_AFTER_SECONDS = 7 * 86_400
DEFAULT_MAX_PER_DAY = 2
AGENT_TIMEOUT_SECONDS = 45 * 60
TEST_TIMEOUT_SECONDS = 40 * 60
_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)

Runner = Callable[..., subprocess.CompletedProcess]


def _run(
    args, *, cwd: Path, timeout: float = 600, env=None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        check=False,
    )


@dataclass(slots=True)
class BuildTask:
    key: str
    title: str
    brief: str
    kind: str = "fix"  # fix or security
    tests: tuple[str, ...] = ()


@dataclass(slots=True)
class ExecutorResult:
    ok: bool
    summary: str = ""


class Executor(Protocol):
    name: str

    def run(self, task: BuildTask, workdir: Path) -> ExecutorResult: ...


def agent_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    """The agent's environment: no keys, tokens or passwords of the owner's.

    Without ANTHROPIC_API_KEY, Claude Code uses the owner's own sign-in
    (subscription), so no API spend happens by accident.
    """

    source = dict(os.environ if base is None else base)
    return {k: v for k, v in source.items() if not _SECRET_ENV.search(k)}


AGENT_RULES = """You are fixing one problem in JARVIS, the owner's personal assistant.
Work only inside this folder (a separate copy of the code on its own branch).

Rules (JARVIS checks them after you finish and discards the change if broken):
- Do not change these protected paths: {protected}.
- Reproduce the problem with a new or extended test under tests/ first, then fix it.
- Keep the change small and general: fix the cause for every case, not one sentence or app.
- Use only fictional names and data in tests; never real people, contacts or recordings.
- Run ruff and the tests you touched: {python} -m ruff check <files>; {python} -m pytest -q <tests>.
- You may research on the web. Do not commit, push or open pull requests: JARVIS does that.
- Finish with a short plain summary: what was wrong, what you changed, which tests prove it.
  The repository is PUBLIC and your summary is published: never quote symptoms, evidence,
  error messages, file paths, names or anything personal from the problem text below.

The problem:
"""


class ClaudeCodeExecutor:
    """Claude Code, headless, in the worktree (owner decision: local first)."""

    name = "claude-code"

    def __init__(
        self,
        *,
        command: str = "claude",
        python: str = sys.executable,
        runner: Runner = _run,
        timeout: float = AGENT_TIMEOUT_SECONDS,
    ) -> None:
        self._command = command
        self._python = python
        self._runner = runner
        self._timeout = timeout

    def available(self) -> bool:
        return shutil.which(self._command) is not None

    def run(self, task: BuildTask, workdir: Path) -> ExecutorResult:
        prompt = (
            AGENT_RULES.format(
                protected=", ".join(PROTECTED_PATHS), python=self._python
            )
            + task.brief
        )
        allowed = ",".join(
            [
                "Read",
                "Edit",
                "Write",
                "Glob",
                "Grep",
                "WebSearch",
                "WebFetch",
                f"Bash({self._python} -m pytest:*)",
                f"Bash({self._python} -m ruff:*)",
                "Bash(git diff:*)",
                "Bash(git status:*)",
                "Bash(git log:*)",
            ]
        )
        try:
            result = self._runner(
                [
                    self._command,
                    "-p",
                    prompt,
                    "--output-format",
                    "json",
                    "--permission-mode",
                    "acceptEdits",
                    "--allowedTools",
                    allowed,
                    "--max-turns",
                    "80",
                ],
                cwd=workdir,
                timeout=self._timeout,
                env=agent_environment(),
            )
        except subprocess.TimeoutExpired:
            return ExecutorResult(False, "the coding agent ran out of time")
        except OSError as exc:
            return ExecutorResult(False, f"the coding agent could not start: {exc}")
        if result.returncode != 0:
            return ExecutorResult(
                False, f"the coding agent failed: {result.stderr[-300:]}"
            )
        try:
            summary = str(json.loads(result.stdout).get("result") or "")
        except ValueError:
            summary = result.stdout[-1500:]
        return ExecutorResult(True, summary.strip()[:4000])


_PRIVATE_SECTIONS = ("## Symptoms reported", "## Evidence")
_USER_PATH = re.compile(r"(?i)([a-z]:\\users\\|/home/|/users/)[^\\/\s]+")


def public_text(text: str) -> str:
    """What may appear in the public repository: no symptom or evidence
    sections, no personal folder names (the repository is public)."""

    keep = []
    skipping = False
    for line in text.splitlines():
        if line.startswith("## "):
            skipping = line.startswith(_PRIVATE_SECTIONS)
        if not skipping:
            keep.append(line)
    return _USER_PATH.sub(lambda m: m.group(1) + "<user>", "\n".join(keep))


# -- state ---------------------------------------------------------------------


@dataclass(slots=True)
class Attempt:
    key: str
    at: float
    outcome: str  # pr, failed_gates, no_change, agent_failed, protected
    detail: str = ""
    branch: str = ""
    pr: str = ""


@dataclass(slots=True)
class BuilderState:
    attempts: list[Attempt] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> BuilderState:
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        return cls([Attempt(**row) for row in rows if isinstance(row, dict)])

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps([asdict(a) for a in self.attempts[-200:]], indent=1),
            encoding="utf-8",
        )

    def tried_recently(self, key: str, now: float) -> bool:
        return any(
            a.key == key and now - a.at < RETRY_AFTER_SECONDS for a in self.attempts
        )

    def runs_today(self, now: float) -> int:
        today = datetime.fromtimestamp(now, UTC).date()
        return sum(
            1
            for a in self.attempts
            if datetime.fromtimestamp(a.at, UTC).date() == today
        )


# -- picking work ----------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:40] or "fix"


def brief_tasks(briefs_dir: Path) -> list[BuildTask]:
    """Fix briefs as tasks, most frequent first (the report's order)."""

    tasks = []
    for path in sorted(briefs_dir.glob("fix-brief-*.md")):
        text = path.read_text(encoding="utf-8")
        title_match = re.search(r"^#\s*(?:Fix brief:\s*)?(.+)$", text, re.MULTILINE)
        title = title_match.group(1).strip() if title_match else path.stem
        count_match = re.search(r"(\d+)\s+times?", text)
        tests = tuple(sorted(set(re.findall(r"`(tests/[\w/]+\.py)`", text))))
        tasks.append(
            (
                -(int(count_match.group(1)) if count_match else 0),
                BuildTask(key=path.stem, title=title, brief=text, tests=tests),
            )
        )
    return [task for _, task in sorted(tasks, key=lambda item: item[0])]


def security_tasks(root: Path, *, runner: Runner = _run) -> list[BuildTask]:
    """Known-vulnerable installed packages with a fixed version (pip-audit)."""

    try:
        result = runner(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "--format",
                "json",
                "--progress-spinner",
                "off",
            ],
            cwd=root,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return []
    deps = data.get("dependencies", data) if isinstance(data, dict) else data
    lines = []
    for dep in deps or ():
        for vuln in dep.get("vulns") or ():
            fixes = ", ".join(vuln.get("fix_versions") or ())
            if fixes:
                lines.append(
                    f"- {dep.get('name')} {dep.get('version')}: {vuln.get('id')} (fixed in {fixes})"
                )
    if not lines:
        return []
    brief = (
        "# Security: vulnerable dependencies\n\nInstalled packages with known "
        "vulnerabilities and fixed versions (pip-audit):\n\n"
        + "\n".join(lines)
        + "\n\n"
        "Raise the minimum versions in pyproject.toml to the fixed versions (smallest "
        "safe step), keep everything else unchanged, and run the full test suite. If a "
        "fixed version breaks JARVIS, explain why in your summary instead of forcing it."
    )
    key = "security-" + _slug(" ".join(sorted(lines)))[:30]
    return [
        BuildTask(
            key=key,
            title="Security: vulnerable dependencies",
            brief=brief,
            kind="security",
        )
    ]


# -- the run -----------------------------------------------------------------------


@dataclass(slots=True)
class RunOutcome:
    outcome: str
    detail: str = ""
    pr: str = ""


class Builder:
    def __init__(
        self,
        repo: Path,
        *,
        executor: Executor,
        state_path: Path,
        work_root: Path,
        runner: Runner = _run,
        notify=notices.notify,
        max_per_day: int = DEFAULT_MAX_PER_DAY,
        clock=time.time,
        log=print,
    ) -> None:
        self.repo = repo
        self.executor = executor
        self.state_path = state_path
        self.work_root = work_root
        self._run = runner
        self._notify = notify
        self.max_per_day = max_per_day
        self._clock = clock
        self._log = log

    def _git(self, *args, cwd: Path | None = None, timeout: float = 300):
        return self._run(["git", *args], cwd=cwd or self.repo, timeout=timeout)

    def pick(self, tasks: list[BuildTask], state: BuilderState) -> BuildTask | None:
        now = self._clock()
        return next((t for t in tasks if not state.tried_recently(t.key, now)), None)

    def run(self, tasks: list[BuildTask]) -> RunOutcome:
        state = BuilderState.load(self.state_path)
        now = self._clock()
        if state.runs_today(now) >= self.max_per_day:
            return RunOutcome("skipped", "daily limit reached")
        task = self.pick(tasks, state)
        if task is None:
            return RunOutcome("skipped", "nothing new to fix")
        stamp = datetime.fromtimestamp(now, UTC).strftime("%Y%m%d-%H%M")
        prefix = "jarvis/security" if task.kind == "security" else "jarvis/fix"
        branch = f"{prefix}/{_slug(task.title)}-{stamp}"
        workdir = self.work_root / branch.replace("/", "-")
        attempt = Attempt(key=task.key, at=now, outcome="failed_gates", branch=branch)
        try:
            outcome = self._attempt(task, branch, workdir)
        except Exception as exc:  # noqa: BLE001 - recorded, never raised into JARVIS
            outcome = RunOutcome("failed", f"{type(exc).__name__}: {exc}"[:300])
        finally:
            self._git("worktree", "remove", "--force", str(workdir))
            self._git("worktree", "prune")
        attempt.outcome, attempt.detail, attempt.pr = (
            outcome.outcome,
            outcome.detail,
            outcome.pr,
        )
        state.attempts.append(attempt)
        state.save(self.state_path)
        self._log(f"Builder: {task.title}: {outcome.outcome} {outcome.detail}".strip())
        return outcome

    def _attempt(self, task: BuildTask, branch: str, workdir: Path) -> RunOutcome:
        fetched = self._git("fetch", "origin", "main", timeout=120)
        if fetched.returncode != 0:
            return RunOutcome("failed", "could not fetch origin/main")
        self.work_root.mkdir(parents=True, exist_ok=True)
        made = self._git("worktree", "add", "-b", branch, str(workdir), "origin/main")
        if made.returncode != 0:
            return RunOutcome("failed", f"worktree: {made.stderr[-200:]}")
        result = self.executor.run(task, workdir)
        if not result.ok:
            return RunOutcome("agent_failed", result.summary)
        self._git("add", "-A", cwd=workdir)
        changed = [
            line.strip()
            for line in self._git(
                "diff", "--cached", "--name-only", cwd=workdir
            ).stdout.splitlines()
            if line.strip()
        ]
        if not changed:
            return RunOutcome("no_change", result.summary[:200])
        protected = protected_changes(changed)
        if protected:
            return RunOutcome("protected", ", ".join(protected))
        gate = self._gates(task, workdir, changed)
        if gate:
            return RunOutcome("failed_gates", gate)
        message = (
            f"{'Security' if task.kind == 'security' else 'Fix'}: {task.title}\n\n"
            f"{public_text(result.summary)[:1500]}\n\nBuilt by the JARVIS builder ({self.executor.name}) "
            f"from {task.key}.\n\nCo-Authored-By: Claude <noreply@anthropic.com>"
        )
        committed = self._git("commit", "-m", message, cwd=workdir)
        if committed.returncode != 0:
            return RunOutcome("failed", "commit: " + committed.stderr[-200:])
        # The proposal compares the committed branch with origin/main: the
        # scoreboard before and after, and every file the change touches.
        proposal = self._run(
            [
                sys.executable,
                "-m",
                "jarvis.improvement.proposal",
                "--base",
                "origin/main",
            ],
            cwd=workdir,
            timeout=900,
            env={**os.environ, "PYTHONPATH": str(workdir / "src")},
        )
        if proposal.returncode != 0:
            return RunOutcome("failed_gates", "scoreboard: " + proposal.stdout[-300:])
        sentence = next(
            (line for line in proposal.stdout.splitlines() if line.startswith("I ")), ""
        )
        pushed = self._git("push", "-u", "origin", branch, cwd=workdir, timeout=300)
        if pushed.returncode != 0:
            return RunOutcome("failed", "push: " + pushed.stderr[-200:])
        body = (
            f"{proposal.stdout}\n\n## What the agent says it did\n\n{public_text(result.summary)}\n\n"
            f"## Brief (public part)\n\n{public_text(task.brief)[:6000]}\n\n---\n"
            "Draft opened by the JARVIS builder. "
            "Gates run by JARVIS: protected core untouched, ruff, tests, scoreboard. "
            "Merging is the owner's decision."
        )
        title = (
            f"{'Security' if task.kind == 'security' else 'JARVIS fix'}: {task.title}"[
                :120
            ]
        )
        opened = self._run(
            [
                "gh",
                "pr",
                "create",
                "--draft",
                "--base",
                "main",
                "--head",
                branch,
                "--title",
                title,
                "--body",
                body,
            ],
            cwd=workdir,
            timeout=120,
        )
        if opened.returncode != 0:
            return RunOutcome("failed", "pull request: " + opened.stderr[-200:])
        url = opened.stdout.strip().splitlines()[-1] if opened.stdout.strip() else ""
        number = url.rsplit("/", 1)[-1] if url else ""
        what = "A security fix" if task.kind == "security" else "A fix"
        self._notify(
            "review",
            f"pr-{task.key}",
            f"{what} is ready for your review: {task.title}"
            + (f", pull request {number}" if number else "")
            + (f". {sentence}" if sentence else "."),
        )
        return RunOutcome("pr", "", url)

    def _gates(self, task: BuildTask, workdir: Path, changed: list[str]) -> str:
        python_files = [
            f for f in changed if f.endswith(".py") and (workdir / f).is_file()
        ]
        env = {**os.environ, "PYTHONPATH": f"{workdir / 'src'}{os.pathsep}{workdir}"}
        if python_files:
            lint = self._run(
                [sys.executable, "-m", "ruff", "check", *python_files],
                cwd=workdir,
                env=env,
            )
            if lint.returncode != 0:
                return "ruff: " + lint.stdout[-300:]
        tests = sorted(
            {f for f in changed if f.startswith("tests/") and f.endswith(".py")}
            | set(task.tests)
        )
        tests = [t for t in tests if (workdir / t).is_file()]
        if task.kind == "security":
            tests = ["tests"]
        if not tests:
            return "no test proves the change"
        ran = self._run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
            cwd=workdir,
            env=env,
            timeout=TEST_TIMEOUT_SECONDS,
        )
        if ran.returncode != 0:
            return "tests: " + ran.stdout[-300:]
        return ""


def _improvement_dir() -> Path:
    from jarvis.self_awareness import default_incident_store_path

    return default_incident_store_path().parent / "improvement"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="one attempt: the top brief, or --security")
    run.add_argument("--repo", type=Path, default=Path.cwd())
    run.add_argument("--security", action="store_true")
    run.add_argument("--max-per-day", type=int, default=DEFAULT_MAX_PER_DAY)
    sub.add_parser("status", help="recent attempts")
    args = parser.parse_args(argv)
    folder = _improvement_dir()
    state_path = folder / "builder.json"
    if args.command == "status":
        for attempt in BuilderState.load(state_path).attempts[-20:]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(attempt.at))
            print(
                f"{when}  {attempt.outcome:13} {attempt.key}  {attempt.pr or attempt.detail}"
            )
        return 0
    executor = ClaudeCodeExecutor()
    if not executor.available():
        print("Claude Code (claude) is not installed or not on PATH.")
        notices.notify(
            "intervention",
            "builder-no-claude",
            "My self-improvement builder needs Claude Code installed and signed in on this PC.",
        )
        return 2
    if shutil.which("gh") is None:
        print("GitHub CLI (gh) is not installed or not on PATH.")
        notices.notify(
            "intervention",
            "builder-no-gh",
            "My self-improvement builder needs the GitHub CLI installed and signed in on this PC.",
        )
        return 2
    tasks = security_tasks(args.repo) if args.security else brief_tasks(folder)
    builder = Builder(
        args.repo,
        executor=executor,
        state_path=state_path,
        work_root=folder / "worktrees",
        max_per_day=args.max_per_day,
    )
    outcome = builder.run(tasks)
    print(f"{outcome.outcome}: {outcome.pr or outcome.detail}")
    return 0 if outcome.outcome in {"pr", "skipped"} else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
