"""Safety-bounded hands: a thin wrapper over the proven VIDAA manual client.

Only the allowlisted remote keys from :mod:`jarvis.vidaa.manual` can be sent,
and apps can only be launched by an exact name the TV itself reports. The agent
never reaches the VIDAA client directly; it goes through here, so the key
allowlist and the private-LAN target check are enforced in one place.
"""

from __future__ import annotations

from typing import Any, Protocol

from jarvis.vidaa.manual import REMOTE_KEYS, VidaaManualError

#: Every KEY_* code the agent is allowed to send (derived from the proven CLI).
ALLOWED_KEY_CODES = frozenset(REMOTE_KEYS.values())


class VidaaClient(Protocol):
    def connect(self, timeout: float = ...) -> bool: ...

    def send_key(self, code: str) -> Any: ...

    def get_apps(self) -> Any: ...

    def launch_app(self, payload: Any) -> Any: ...

    def disconnect(self) -> None: ...


def resolve_key(name: str) -> str:
    """Map a friendly name or KEY_* code to an allowlisted KEY_* code.

    Raises :class:`VidaaManualError` for anything not on the allowlist, so an
    unexpected suggestion from the brain can never reach the TV.
    """

    text = str(name or "").strip()
    friendly = text.lower().replace("_", "-")
    if friendly in REMOTE_KEYS:
        return REMOTE_KEYS[friendly]
    code = text.upper().replace("-", "_")
    if not code.startswith("KEY_"):
        code = "KEY_" + code
    if code in ALLOWED_KEY_CODES:
        return code
    raise VidaaManualError(f"remote key not allowed: {name!r}")


class TvRemote:
    """Persistent remote session exposing only safe, allowlisted actions."""

    def __init__(self, client: VidaaClient) -> None:
        self._client = client
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self, timeout: float = 10.0) -> bool:
        self._connected = bool(self._client.connect(timeout=timeout))
        if not self._connected:
            raise VidaaManualError("VIDAA remote did not connect")
        return self._connected

    def send_key(self, name: str) -> bool:
        code = resolve_key(name)
        return self._client.send_key(code) is not False

    def list_apps(self) -> list[str]:
        apps = self._client.get_apps() or []
        return [
            str(app["name"])
            for app in apps
            if isinstance(app, dict) and app.get("name")
        ]

    def launch_app(self, name: str) -> bool:
        want = str(name or "").strip().casefold()
        if not want:
            raise VidaaManualError("no app name given")
        apps = self._client.get_apps() or []
        for app in apps:
            if not isinstance(app, dict):
                continue
            if str(app.get("name") or "").casefold() == want:
                payload = {k: app[k] for k in ("appId", "name", "url") if k in app}
                return self._client.launch_app(payload or app.get("name")) is not False
        raise VidaaManualError(f"app not installed on TV: {name!r}")

    def close(self) -> None:
        try:
            self._client.disconnect()
        except OSError:
            pass
        self._connected = False


def build_remote(config: Any) -> TvRemote:
    """Build a connected remote from TvConfig using the proven VIDAA auth path."""

    from types import SimpleNamespace

    from jarvis.vidaa.manual import new_client, validate_target

    validate_target(config.host, config.port, config.mac)
    args = SimpleNamespace(
        host=config.host,
        port=config.port,
        mac=config.mac,
        protocol_version=config.protocol_version,
        persist_tokens=True,
    )
    remote = TvRemote(new_client(args))
    remote.connect()
    return remote
