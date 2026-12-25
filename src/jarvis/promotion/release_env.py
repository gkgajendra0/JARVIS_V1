"""One Python environment per release dependency set (review 25 Dec 2026).

A shared environment lets an install for one version change what another
version runs on: after an update installs newer packages, the Last Known Good
may no longer run, and a rollback could land on a broken environment. So each
release runs on an environment built from its OWN dependency list:

- environments are keyed by a digest of what defines them (Python version,
  platform, the release's dependencies and the extras production uses), so
  releases with the same dependencies share one and nothing is reinstalled;
- an environment is built aside, checked (``pip check`` and importing
  JARVIS from the release), and only then put in place, with a record of
  what it was built from; a half-built one is never used;
- the extras are the ones production runs with today: every extra whose
  packages are all installed in the environment JARVIS runs on now (no list
  to keep in sync by hand);
- environments no release refers to any more are removed.

Building needs the package index (as any install does); it happens when the
owner deploys, never during a rollback, which only switches to an environment
that already exists and is healthy.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

Runner = Callable[..., subprocess.CompletedProcess]
MARKER = "jarvis-release-env.json"


MANAGED_ATTEMPT_PREFIX = "promotion_owner_"


class ReleaseEnvironmentMissing(OSError):
    """A managed release's own environment is missing or broken: it is not
    started at all - never on another interpreter (review 25 Dec)."""


class ReleaseEnvError(RuntimeError):
    pass


def _run(
    args, *, cwd=None, env=None, timeout: float = 3600
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _project(source_root: Path) -> dict:
    try:
        return tomllib.loads(
            (source_root / "pyproject.toml").read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise ReleaseEnvError(
            f"the release has no readable pyproject.toml: {exc}"
        ) from exc


def installed_extras(source_root: Path) -> list[str]:
    """The extras production uses: those fully installed in this environment."""

    from importlib import metadata

    from packaging.requirements import InvalidRequirement, Requirement

    project = _project(source_root).get("project", {})
    own_name = str(project.get("name") or "").casefold()
    extras = project.get("optional-dependencies", {})
    used = []
    for name, requirements in sorted(extras.items()):
        satisfied = True
        for raw in requirements:
            try:
                requirement = Requirement(raw)
            except InvalidRequirement:
                satisfied = False
                break
            if requirement.marker is not None and not requirement.marker.evaluate():
                continue
            if requirement.name.casefold() == own_name:
                # An extra made of the project's other extras: its parts are
                # judged one by one.
                satisfied = False
                break
            try:
                version = metadata.version(requirement.name)
            except metadata.PackageNotFoundError:
                satisfied = False
                break
            if requirement.specifier and not requirement.specifier.contains(
                version, prereleases=True
            ):
                satisfied = False
                break
        if satisfied and requirements:
            used.append(name)
    return used


def python_in(env: Path) -> Path:
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


@dataclass(frozen=True, slots=True)
class ReleaseEnv:
    path: Path
    digest: str

    @property
    def python(self) -> Path:
        return python_in(self.path)


class ReleaseEnvironments:
    def __init__(
        self,
        root: Path,
        *,
        base_python: str = sys.executable,
        runner: Runner = _run,
        extras: Callable[[Path], list[str]] = installed_extras,
    ) -> None:
        self.root = root
        self._base = base_python
        self._run = runner
        self._extras = extras

    def spec(self, source_root: Path) -> dict:
        project = _project(source_root).get("project", {})
        extras = sorted(self._extras(source_root))
        optional = project.get("optional-dependencies", {})
        return {
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "platform": f"{sys.platform}-{platform.machine()}",
            "dependencies": sorted(project.get("dependencies", [])),
            "extras": {name: sorted(optional.get(name, [])) for name in extras},
        }

    def digest(self, source_root: Path) -> str:
        payload = json.dumps(self.spec(source_root), sort_keys=True).encode()
        return hashlib.sha256(payload).hexdigest()[:16]

    def healthy(self, env: Path) -> bool:
        try:
            marker = json.loads((env / MARKER).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not python_in(env).is_file() or marker.get("digest") != env.name:
            return False
        return (
            self._run(
                [str(python_in(env)), "-m", "pip", "check"], timeout=300
            ).returncode
            == 0
        )

    def ensure(self, source_root: Path) -> ReleaseEnv:
        """The environment for this release, built if it does not exist yet."""

        digest = self.digest(source_root)
        target = self.root / digest
        if target.exists() and self.healthy(target):
            return ReleaseEnv(target, digest)
        self.root.mkdir(parents=True, exist_ok=True)
        building = self.root / f"{digest}.building-{os.getpid()}"
        shutil.rmtree(building, ignore_errors=True)
        try:
            self._build(source_root, building)
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
        shutil.rmtree(target, ignore_errors=True)
        building.replace(target)
        marker = json.loads((target / MARKER).read_text(encoding="utf-8"))
        marker["digest"] = digest
        (target / MARKER).write_text(json.dumps(marker, indent=1), encoding="utf-8")
        return ReleaseEnv(target, digest)

    def _build(self, source_root: Path, env: Path) -> None:
        def step(args, what: str, timeout: float = 3600, extra_env=None) -> None:
            done = self._run(
                args,
                timeout=timeout,
                env={**os.environ, **(extra_env or {})} if extra_env else None,
            )
            if done.returncode != 0:
                tail = ((done.stderr or "") + (done.stdout or ""))[-400:]
                raise ReleaseEnvError(f"{what} failed: {tail}")

        spec = self.spec(source_root)
        extras = ",".join(spec["extras"])
        target = f"{source_root}[{extras}]" if extras else str(source_root)
        step([self._base, "-m", "venv", str(env)], "creating the environment", 600)
        python = str(python_in(env))
        step([python, "-m", "pip", "install", "--upgrade", "pip"], "updating pip", 900)
        step(
            [python, "-m", "pip", "install", target],
            "installing the release's dependencies",
        )
        step([python, "-m", "pip", "check"], "checking the installed dependencies", 300)
        step(
            [python, "-c", "import jarvis, jarvis.dev_control"],
            "importing JARVIS from the release",
            300,
            {"PYTHONPATH": str(source_root / "src")},
        )
        (env / MARKER).write_text(
            json.dumps({"spec": spec}, indent=1), encoding="utf-8"
        )

    def prune(self, keep: set[str]) -> list[str]:
        """Remove environments no release refers to (never one being built)."""

        removed = []
        if not self.root.is_dir():
            return removed
        for path in self.root.iterdir():
            if (
                path.is_dir()
                and ".building-" not in path.name
                and path.name not in keep
            ):
                shutil.rmtree(path, ignore_errors=True)
                removed.append(path.name)
        return removed
