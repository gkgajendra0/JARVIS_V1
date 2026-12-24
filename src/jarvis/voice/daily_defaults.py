"""Daily-use defaults for the owner's normal launcher.

Owner decision 22 Dec 2026: the normal ``Start-Jarvis.ps1`` start must behave
like the qualified Hands lab without typing settings each time:

* owner verification ``session`` (no Windows Hello in daily use);
* the HCU desktop engine (``operate_app``) when its executable is installed,
  with silent interactive mode, as in ``Start-JarvisHcuHandsAcceptance.ps1``;
* the background operator (``JARVIS_OPERATOR=on``) when the engine is on and
  the paid Gemini key is present (owner decision 24 Dec 2026).

An explicit value in machine.json or the environment always wins, so
``JARVIS_OWNER_VERIFICATION=hello`` or ``JARVIS_HANDS_DESKTOP_ENGINE=off``
restores the old behaviour. Applied only by the production voice entrypoint.
"""

from __future__ import annotations

import logging
import os
from collections.abc import MutableMapping
from pathlib import Path

from jarvis.machine_config import export_process_settings, load_machine_settings

LOGGER = logging.getLogger(__name__)

HCU_EXECUTABLE = "computer-use.exe"


def jarvis_home() -> Path:
    """The installation root: ``E:\\Jarvis`` for this file at
    ``E:\\Jarvis\\App\\src\\jarvis\\voice\\daily_defaults.py``.
    (23 Dec 2026: parents[3] gave ``App``, so the engine stayed off.)"""
    return Path(__file__).resolve().parents[4]


def hcu_candidates(home: Path) -> tuple[Path, ...]:
    return (
        home / "HCU" / "bin" / HCU_EXECUTABLE,
        home / "Temp" / "HCU-Lab" / "bundle" / "bin" / HCU_EXECUTABLE,
    )


def apply_daily_defaults(
    environ: MutableMapping[str, str] | None = None,
    *,
    machine: dict[str, str] | None = None,
    home: Path | None = None,
) -> dict[str, str]:
    """Fill unset daily settings; returns what was applied."""

    env = os.environ if environ is None else environ
    if machine is None:
        try:
            machine = load_machine_settings()
        except (OSError, RuntimeError, TypeError, ValueError):
            machine = {}
    if environ is None:
        export_process_settings(machine)

    def unset(name: str) -> bool:
        return (
            not str(env.get(name, "")).strip()
            and not str(machine.get(name, "")).strip()
        )

    applied: dict[str, str] = {}
    if unset("JARVIS_OWNER_VERIFICATION"):
        applied["JARVIS_OWNER_VERIFICATION"] = "session"
    if unset("JARVIS_HANDS_DESKTOP_ENGINE"):
        binary = str(env.get("JARVIS_HCU_BIN", "") or machine.get("JARVIS_HCU_BIN", ""))
        found = (
            Path(binary)
            if binary.strip()
            else next(
                (p for p in hcu_candidates(home or jarvis_home()) if p.is_file()), None
            )
        )
        if found is not None and found.is_file():
            applied["JARVIS_HANDS_DESKTOP_ENGINE"] = "hcu"
            applied["JARVIS_HCU_BIN"] = str(found)
            if unset("JARVIS_HANDS_SILENT_INTERACTIVE"):
                applied["JARVIS_HANDS_SILENT_INTERACTIVE"] = "1"
        else:
            LOGGER.info(
                "Desktop engine stays off: no %s under %s",
                HCU_EXECUTABLE,
                home or jarvis_home(),
            )
    engine_on = (
        applied.get("JARVIS_HANDS_DESKTOP_ENGINE")
        or str(env.get("JARVIS_HANDS_DESKTOP_ENGINE", "") or "").strip()
        or str(machine.get("JARVIS_HANDS_DESKTOP_ENGINE", "") or "").strip()
    ) == "hcu"
    if (
        unset("JARVIS_OPERATOR")
        and engine_on
        and str(env.get("JARVIS_GEMINI_PAID_API_KEY", "") or "").strip()
    ):
        # Owner decision 24 Dec 2026: PC goals go to the background operator
        # (paid Gemini, daily rupee limit). JARVIS_OPERATOR=off restores Live
        # clicking step by step.
        applied["JARVIS_OPERATOR"] = "on"
    for name, value in applied.items():
        env[name] = value
    if applied:
        LOGGER.info(
            "Daily defaults applied | %s",
            " | ".join(f"{k}={v}" for k, v in applied.items()),
        )
    return applied
