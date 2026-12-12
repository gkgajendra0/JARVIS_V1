from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Self

from jarvis.authority.tooling import (
    OPA_PROBE_TIMEOUT_SECONDS,
    AuthorityToolError,
    describe_launch_failure,
    resolve_opa_binary,
)


class LocalOpaError(RuntimeError):
    pass


def default_step3_policy_path() -> Path:
    configured = os.getenv("JARVIS_STEP3_POLICY_PATH")
    if configured:
        return Path(configured).expanduser()
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "policies" / "step3_authority.rego"


def _resolve_opa_binary() -> Path:
    try:
        return resolve_opa_binary()
    except AuthorityToolError as exc:
        raise LocalOpaError(str(exc)) from exc


def _reserve_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ManagedOpaServer:
    """Short-lived loopback OPA process owned by the current JARVIS command."""

    def __init__(
        self,
        *,
        policy_path: str | Path | None = None,
        startup_timeout_seconds: float = OPA_PROBE_TIMEOUT_SECONDS,
    ) -> None:
        if startup_timeout_seconds <= 0:
            raise ValueError("OPA startup timeout must be positive")
        self._policy_path = (
            Path(policy_path).expanduser()
            if policy_path is not None
            else default_step3_policy_path()
        )
        self._startup_timeout_seconds = startup_timeout_seconds
        self._process: subprocess.Popen[str] | None = None
        self._port: int | None = None
        self._instance_dir: tempfile.TemporaryDirectory[str] | None = None
        self._nonce: str | None = None

    def is_running(self) -> bool:
        """True only while the OPA process this object started is alive."""

        process = self._process
        return process is not None and process.poll() is None

    @property
    def endpoint(self) -> str:
        if self._port is None:
            raise LocalOpaError("OPA server is not running")
        return f"http://127.0.0.1:{self._port}/v1/data/jarvis/authority/decision"

    def start(self) -> Self:
        if self._process is not None:
            raise LocalOpaError("OPA server is already running")
        if not self._policy_path.is_file():
            raise LocalOpaError(f"Step 3 policy file is missing: {self._policy_path}")

        binary = _resolve_opa_binary()
        # A per-start secret loaded as OPA data proves that the listener on the
        # loopback port is the process started here (the port is reserved and then
        # released before OPA binds it, so another local listener could win it).
        self._nonce = secrets.token_hex(16)
        self._instance_dir = tempfile.TemporaryDirectory(prefix="jarvis-opa-")
        instance = Path(self._instance_dir.name) / "instance.json"
        instance.write_text(
            json.dumps({"jarvis_managed_instance": {"nonce": self._nonce}}),
            encoding="utf-8",
        )
        self._port = _reserve_loopback_port()
        try:
            self._process = subprocess.Popen(
                [
                    str(binary),
                    "run",
                    "--server",
                    # No outbound version check/telemetry from the authority server.
                    "--disable-telemetry",
                    "--addr",
                    f"127.0.0.1:{self._port}",
                    str(self._policy_path),
                    str(instance),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            self.close()
            raise LocalOpaError(
                f"OPA could not start: {describe_launch_failure(exc)}"
            ) from exc
        deadline = time.monotonic() + self._startup_timeout_seconds
        health_url = f"http://127.0.0.1:{self._port}/health"
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                self.close()
                raise LocalOpaError("OPA exited before becoming healthy")
            try:
                with urllib.request.urlopen(health_url, timeout=0.25) as response:
                    healthy = response.status == 200
            except (OSError, TimeoutError, urllib.error.URLError):
                time.sleep(0.05)
                continue
            if healthy and self._identity_verified():
                return self
            if healthy:
                self.close()
                raise LocalOpaError(
                    "the loopback OPA listener is not the process JARVIS started"
                )
            time.sleep(0.05)
        self.close()
        raise LocalOpaError(
            f"OPA did not become healthy within {self._startup_timeout_seconds:g} s"
        )

    def _identity_verified(self) -> bool:
        url = f"http://127.0.0.1:{self._port}/v1/data/jarvis_managed_instance/nonce"
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, TimeoutError, urllib.error.URLError, ValueError):
            return False
        return (
            isinstance(payload, dict)
            and isinstance(self._nonce, str)
            and secrets.compare_digest(str(payload.get("result", "")), self._nonce)
            and self.is_running()
        )

    def close(self) -> None:
        process = self._process
        self._process = None
        self._port = None
        self._nonce = None
        instance_dir = self._instance_dir
        self._instance_dir = None
        try:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2.0)
        finally:
            if instance_dir is not None:
                instance_dir.cleanup()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
