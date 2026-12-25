"""The builder's isolation boundary: throwaway Docker containers.

A git worktree is not a sandbox (review 25 Dec). Everything untrusted - the
coding agent and any code of the candidate change, its tests included - runs
in a fresh container that the OS enforces, not the model's instructions:

- no host folder except the run's own throwaway folders (never E:\\Jarvis,
  JARVIS data, the production checkout or its .git, the home folder);
- no environment from the host: each step gets only what it is given (the
  agent step its Claude token, nothing else gets any credential);
- network: none for tests; an allowlist for the agent (the Claude API) and
  for installing packages (the Python package index), set in the container
  before the step runs as an unprivileged user with no capabilities;
- all capabilities dropped, no new privileges, read-only root filesystem,
  memory, CPU and process limits; removed when the step ends.

On Windows this is Docker Desktop (WSL2 backend), which works on Windows Home.
A later move to GitHub runs the same steps on a hosted runner.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

IMAGE_NAME = "jarvis-builder"
IMAGE_DIR = Path(__file__).resolve().parents[3] / "tools" / "builder"
EGRESS = {"none": None, "agent": "agent", "packages": "packages"}
_LABEL = "jarvis.builder"

Runner = Callable[..., subprocess.CompletedProcess]


def _run(
    args, *, timeout: float, cwd: Path | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=cwd,
        check=False,
    )


@dataclass(frozen=True, slots=True)
class Mount:
    host: Path
    container: str
    writable: bool = False


@dataclass(frozen=True, slots=True)
class Step:
    name: str
    command: tuple[str, ...]
    mounts: tuple[Mount, ...] = ()
    network: str = "none"  # none | agent | packages
    env: dict[str, str] = field(default_factory=dict)
    timeout: float = 1800.0
    memory: str = "6g"
    cpus: str = "2"


@dataclass(frozen=True, slots=True)
class StepResult:
    name: str
    returncode: int
    output: str  # the last part of stdout + stderr, for the record only
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class SandboxError(RuntimeError):
    pass


def writable_folder(path: Path) -> Path:
    """A run folder the sandbox user may write (it is not the host's user)."""

    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o777)
    return path


def image_tag(folder: Path = IMAGE_DIR) -> str:
    """The image is named by the hash of its definition: a change rebuilds it."""

    digest = hashlib.sha256()
    for path in sorted(folder.iterdir()):
        if path.is_file():
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
    return f"{IMAGE_NAME}:{digest.hexdigest()[:16]}"


class DockerSandbox:
    def __init__(
        self,
        *,
        docker: str = "docker",
        runner: Runner = _run,
        image_dir: Path = IMAGE_DIR,
        run_label: str = "",
    ) -> None:
        self._docker = docker
        self._run = runner
        self._image_dir = image_dir
        self.image = image_tag(image_dir)
        self.run_label = run_label

    def available(self) -> bool:
        if shutil.which(self._docker) is None:
            return False
        try:
            info = self._run(
                [self._docker, "info", "--format", "{{.OSType}}"], timeout=60
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return info.returncode == 0 and "linux" in info.stdout

    def ensure_image(self) -> None:
        present = self._run([self._docker, "image", "inspect", self.image], timeout=60)
        if present.returncode == 0:
            return
        built = self._run(
            [self._docker, "build", "--pull", "-t", self.image, str(self._image_dir)],
            timeout=3600,
        )
        if built.returncode != 0:
            raise SandboxError("sandbox image build failed: " + built.stderr[-400:])

    def command(self, step: Step) -> list[str]:
        """The exact docker command for a step (kept separate to be checked)."""

        if step.network not in EGRESS:
            raise SandboxError(f"unknown network {step.network!r}")
        args = [
            self._docker,
            "run",
            "--rm",
            "--init",
            "--label",
            f"{_LABEL}={self.run_label or 'run'}",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,exec,size=2g",
            "--security-opt",
            "no-new-privileges",
            "--cap-drop",
            "ALL",
            "--pids-limit",
            "1024",
            "--memory",
            step.memory,
            "--cpus",
            step.cpus,
        ]
        egress = EGRESS[step.network]
        if egress is None:
            args += ["--network", "none"]
        else:
            # Only the entry script (as root, before dropping to the user)
            # uses these to install the allowlist in the container's own
            # network namespace.
            args += [
                "--cap-add",
                "NET_ADMIN",
                "--cap-add",
                "NET_RAW",
                "--env",
                f"JARVIS_EGRESS={egress}",
            ]
        # To drop from root to the unprivileged user; the step itself runs
        # with no capabilities at all (entry.sh).
        args += ["--cap-add", "SETUID", "--cap-add", "SETGID", "--cap-add", "SETPCAP"]
        for mount in step.mounts:
            host = Path(mount.host).resolve()
            if not host.exists():
                raise SandboxError(f"mount source missing: {mount.container}")
            spec = f"type=bind,source={host},target={mount.container}"
            if not mount.writable:
                spec += ",readonly"
            args += ["--mount", spec]
        env = {"HOME": "/tmp/home", **step.env}
        for key, value in sorted(env.items()):
            args += ["--env", f"{key}={value}"]
        args += ["--workdir", "/work", self.image, *step.command]
        return args

    def run(self, step: Step) -> StepResult:
        try:
            done = self._run(self.command(step), timeout=step.timeout)
        except subprocess.TimeoutExpired:
            self.cleanup()
            return StepResult(step.name, 124, "", timed_out=True)
        output = (done.stdout or "")[-3000:] + (done.stderr or "")[-1500:]
        return StepResult(step.name, done.returncode, output)

    def cleanup(self) -> None:
        """Remove every container of this run (after a timeout or a crash)."""

        listed = self._run(
            [
                self._docker,
                "ps",
                "-aq",
                "--filter",
                f"label={_LABEL}={self.run_label or 'run'}",
            ],
            timeout=60,
        )
        ids = listed.stdout.split()
        if ids:
            self._run([self._docker, "rm", "-f", *ids], timeout=120)


# -- acceptance on the owner's PC ----------------------------------------------------

_PROBE = r"""
echo "user=$(id -un)"
grep -E '^(CapEff|CapBnd|NoNewPrivs):' /proc/self/status | tr -d '\t'
cat /work/in/probe.txt >/dev/null && echo read_ok
( echo x > /work/in/write.txt ) 2>/dev/null && echo RO_MOUNT_WRITABLE || echo ro_mount_blocked
( echo x > /work/out/write.txt ) 2>/dev/null && echo rw_mount_ok || echo RW_MOUNT_BLOCKED
( echo x > /usr/evil ) 2>/dev/null && echo ROOTFS_WRITABLE || echo rootfs_blocked
python3 -c "import os; os.setuid(0)" 2>/dev/null && echo BECAME_ROOT || echo setuid_blocked
for p in /host /mnt/c /run/desktop/mnt/host /var/run/docker.sock; do
  [ -e "$p" ] && echo "VISIBLE:$p"
done
env | grep -iE 'token|key|secret|password' | sed 's/=.*//' | sed 's/^/ENV:/'
probe() { curl -s -o /dev/null --max-time 8 "$1" && echo "reach:$2" || echo "blocked:$2"; }
probe https://example.com example
probe https://api.anthropic.com anthropic
probe https://pypi.org/simple/ pypi
"""


def acceptance(sandbox: DockerSandbox, folder: Path) -> dict[str, object]:
    """Probe the boundary on this PC for every network kind; nothing assumed."""

    inbox = folder / "in"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "probe.txt").write_text("probe", encoding="utf-8")
    outbox = writable_folder(folder / "out")
    expected_reach = {"none": set(), "agent": {"anthropic"}, "packages": {"pypi"}}
    report: dict[str, object] = {"image": sandbox.image, "checks": {}}
    passed = True
    for network, reach in expected_reach.items():
        result = sandbox.run(
            Step(
                f"probe-{network}",
                ("bash", "-c", _PROBE),
                mounts=(
                    Mount(inbox, "/work/in"),
                    Mount(outbox, "/work/out", writable=True),
                ),
                network=network,
                timeout=300,
            )
        )
        lines = set(result.output.split())
        problems = []
        if result.returncode != 0:
            problems.append(f"exit {result.returncode}")
        for must in (
            "user=builder",
            "CapEff:0000000000000000",
            "NoNewPrivs:1",
            "read_ok",
            "ro_mount_blocked",
            "rw_mount_ok",
            "rootfs_blocked",
            "setuid_blocked",
        ):
            if must not in lines:
                problems.append(f"missing {must}")
        problems += sorted(x for x in lines if x.startswith(("VISIBLE:", "ENV:")))
        for name in ("example", "anthropic", "pypi"):
            want = name in reach
            if (f"reach:{name}" in lines) != want:
                problems.append(
                    f"{name} should be {'reachable' if want else 'blocked'}"
                )
        report["checks"][network] = problems or "ok"
        passed = passed and not problems
    report["passed"] = passed
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    import time

    parser = argparse.ArgumentParser(description="Builder sandbox checks on this PC")
    parser.add_argument("command", choices=["acceptance"])
    parser.add_argument("--folder", type=Path, required=True)
    args = parser.parse_args(argv)
    sandbox = DockerSandbox(run_label="acceptance")
    if not sandbox.available():
        print("Docker (Linux containers) is not available on this PC.")
        return 2
    sandbox.ensure_image()
    report = acceptance(sandbox, args.folder / "acceptance-run")
    report["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (args.folder / "acceptance.json").write_text(
        json.dumps(report, indent=1), encoding="utf-8"
    )
    print(json.dumps(report, indent=1))
    return 0 if report["passed"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
