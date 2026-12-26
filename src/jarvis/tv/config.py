"""Configuration for the TV agent, read from the environment or machine.json.

Kept self-contained (like :mod:`jarvis.operator.brain`) so the agent can be
switched on per machine without touching the main frozen settings object. The
feature is ON by default; set ``JARVIS_TV_CONTROL_ENABLED=0`` to turn it off.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

TV_PORT = 36669
DEFAULT_PROTOCOL_VERSION = 3290
DEFAULT_MAX_STEPS = 25


@dataclass(slots=True, frozen=True)
class TvConfig:
    enabled: bool = True
    camera_device_index: int = 0
    camera_backend: str = "dshow"
    camera_width: int = 1280
    camera_height: int = 720
    host: str = ""
    mac: str = ""
    port: int = TV_PORT
    protocol_version: int | None = DEFAULT_PROTOCOL_VERSION
    max_steps: int = DEFAULT_MAX_STEPS
    settle_seconds: float = 1.2
    read_timeout_seconds: float = 6.0
    calibration_path: str = ""

    @property
    def configured(self) -> bool:
        """True once the owner-verified TV address and MAC are both set."""

        return bool(self.host.strip() and self.mac.strip())


def _load_machine() -> dict:
    try:
        from jarvis.machine_config import load_machine_settings

        settings = load_machine_settings()
    except (OSError, RuntimeError, TypeError, ValueError, ImportError):
        return {}
    return settings if isinstance(settings, dict) else {}


def _raw(key: str, machine: dict) -> str:
    value = os.environ.get(key)
    if value is not None and value.strip():
        return value.strip()
    stored = machine.get(key)
    if stored is None:
        return ""
    return str(stored).strip()


def _as_bool(raw: str, default: bool) -> bool:
    if not raw:
        return default
    return raw.strip().casefold() in {"1", "true", "yes", "on"}


def _as_int(raw: str, default: int) -> int:
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def load_tv_config(machine: dict | None = None) -> TvConfig:
    data = _load_machine() if machine is None else machine
    protocol_raw = _raw("JARVIS_TV_PROTOCOL_VERSION", data)
    protocol = (
        _as_int(protocol_raw, DEFAULT_PROTOCOL_VERSION)
        if protocol_raw
        else (DEFAULT_PROTOCOL_VERSION)
    )
    camera_default = _as_int(_raw("JARVIS_VISION_LENOVO_DEVICE_INDEX", data), 0)
    return TvConfig(
        enabled=_as_bool(_raw("JARVIS_TV_CONTROL_ENABLED", data), True),
        camera_device_index=_as_int(
            _raw("JARVIS_TV_CAMERA_DEVICE_INDEX", data), camera_default
        ),
        host=_raw("JARVIS_TV_HOST", data),
        mac=_raw("JARVIS_TV_MAC", data),
        port=_as_int(_raw("JARVIS_TV_PORT", data), TV_PORT),
        protocol_version=protocol,
        max_steps=_as_int(_raw("JARVIS_TV_MAX_STEPS", data), DEFAULT_MAX_STEPS),
        calibration_path=_raw("JARVIS_TV_CALIBRATION", data),
    )
