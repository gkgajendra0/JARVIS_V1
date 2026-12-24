"""Persistent non-secret machine configuration for JARVIS.

The machine configuration stores stable hardware selectors, model paths, and
feature switches that belong to one installed PC. Secrets never belong here;
provider API keys remain in the process/Windows user environment.

For normal operation, persisted machine settings are authoritative. Runtime
environment overrides for persisted settings are deliberately opt-in through
``JARVIS_RUNTIME_ENV_OVERRIDES`` so stale inherited shell variables cannot
silently replace the accepted machine profile.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

MACHINE_CONFIG_PATH_ENV = "JARVIS_MACHINE_CONFIG"
RUNTIME_ENV_OVERRIDES_ENV = "JARVIS_RUNTIME_ENV_OVERRIDES"
MACHINE_CONFIG_SCHEMA_VERSION = 1
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})

# Explicit allow-list prevents an API key or other secret from being persisted by
# a future caller merely because it starts with JARVIS_.
PERSISTABLE_SETTINGS = frozenset(
    {
        "JARVIS_LOG_LEVEL",
        "JARVIS_VOICE_ENGINEERING_TOOLS",
        "JARVIS_AI_PROVIDER",
        "JARVIS_CHATGPT_PLAN_ENABLED",
        "JARVIS_CHATGPT_PLAN_MODEL",
        "JARVIS_DEFAULT_MEDIA_TARGET",
        "JARVIS_TTS_PROVIDER",
        "JARVIS_GEMINI_TTS_MODEL",
        "JARVIS_TTS_PROJECT_BILLING_ISOLATION_VERIFIED",
        # Legacy migration alias accepted so existing machine profiles keep working.
        "JARVIS_REALTIME_PROVIDER",
        "JARVIS_REALTIME_MODEL",
        "JARVIS_REALTIME_VOICE",
        "JARVIS_GEMINI_REALTIME_MODEL",
        "JARVIS_GEMINI_REALTIME_VOICE",
        "JARVIS_SHOW_TRANSCRIPT",
        "JARVIS_STARTUP_GREETING",
        "JARVIS_WAKE_MODEL_PATH",
        "JARVIS_WAKE_THRESHOLD",
        "JARVIS_WAKE_DEBOUNCE_SECONDS",
        "JARVIS_AUDIO_INPUT_DEVICE",
        "JARVIS_AUDIO_OUTPUT_DEVICE",
        "JARVIS_AUDIO_RING_BUFFER_SECONDS",
        "JARVIS_AUDIO_PRE_ROLL_SECONDS",
        "JARVIS_WAKE_COOLDOWN_SECONDS",
        "JARVIS_INITIAL_REQUEST_TIMEOUT_SECONDS",
        "JARVIS_FOLLOW_UP_TIMEOUT_SECONDS",
        "JARVIS_MAX_UTTERANCE_SECONDS",
        "JARVIS_MEMORY_ENABLED",
        "JARVIS_PERSONAL_CONTEXT_MODE",
        "JARVIS_PERSONAL_LEARNING_MODE",
        "JARVIS_PROJECT_MEMORY_MODE",
        "JARVIS_UI_ENABLED",
        "JARVIS_MEMORY_CANDIDATE_EXTRACTION_ENABLED",
        "JARVIS_MEMORY_CANDIDATE_EXTRACTION_MODEL",
        "JARVIS_MEMORY_SEMANTIC_RECALL_MODEL",
        "JARVIS_AUTONOMY_MODE",
        "JARVIS_WORK_ORCHESTRATION_ENABLED",
        "JARVIS_GLOBAL_BRAIN_ROUTER_MODE",
        "JARVIS_WORK_ORCHESTRATION_MODEL",
        "JARVIS_WORK_GLOBAL_CONCURRENCY",
        "JARVIS_DEV_TEST_DOCKER_IMAGE",
        # Preserve known non-secret settings written by newer unmerged branches.
        # They do not activate a feature in this older accepted runtime.
        "JARVIS_DEVELOPMENT_ENGINE_ENABLED",
        "JARVIS_DEVELOPMENT_TEST_DOCKER_IMAGE",
        "JARVIS_WORK_CONTEXT_MODE",
        "JARVIS_WORK_PAID_FALLBACK_ENABLED",
        "JARVIS_GEMINI_PAID_LIVE_POLICY",
        "JARVIS_GEMINI_PAID_FALLBACK_ENABLED",
        "JARVIS_GEMINI_PAID_BUDGET_ENABLED",
        "JARVIS_UV_EXECUTABLE_PATH",
        "JARVIS_UV_EXECUTABLE_SHA256",
        "JARVIS_GITHUB_PROMOTION_ENABLED",
        "JARVIS_GITHUB_APP_CLIENT_ID",
        "JARVIS_GITHUB_APP_INSTALLATION_ID",
        "JARVIS_GITHUB_REPOSITORY",
        "JARVIS_GITHUB_APP_SECRET_ID",
        "JARVIS_GITHUB_BASE_BRANCH",
        "JARVIS_GITHUB_WORKFLOW_FILE",
        "JARVIS_GITHUB_EXPECTED_CI_APP_ID",
        "JARVIS_VISUAL_COMPUTER_USE_ENABLED",
        "JARVIS_VISION_ENABLED",
        "JARVIS_BLAZEFACE_MODEL_PATH",
        "JARVIS_VISION_DEFAULT_CAMERA",
        "JARVIS_VISION_LENOVO_DEVICE_INDEX",
        "JARVIS_VISION_POCKET3_DEVICE_INDEX",
        "JARVIS_SPEAKER_SHADOW_ENABLED",
        "JARVIS_ACTIVE_SPEAKER_SHADOW_ENABLED",
        "JARVIS_LR_ASD_MODEL_PATH",
        "JARVIS_POCKET3_NATIVE_TRACKING_ENABLED",
        "JARVIS_POCKET3_BLE_NAME",
        "JARVIS_POCKET3_OWNER_EVIDENCE_MAX_AGE_SECONDS",
        "JARVIS_POCKET3_SUBJECT_PUSH_STALE_SECONDS",
        "JARVIS_POCKET3_LOCK_PENDING_TIMEOUT_SECONDS",
        "JARVIS_POCKET3_RESEND_COOLDOWN_SECONDS",
        "JARVIS_OPA_PATH",
        "JARVIS_WINDOWS_HELLO_HELPER",
        # hello (default) | spoken | session (no Windows Hello in daily use).
        "JARVIS_OWNER_VERIFICATION",
    }
)

# Settings that modules read from the process environment. A value saved in
# machine.json is exported at startup (export_process_settings) so that the
# owner's normal launcher gets the same configuration as the Hands lab
# (22 Dec 2026: the desktop engine was on only inside the lab).
PROCESS_SETTINGS = (
    "JARVIS_HANDS_DESKTOP_ENGINE",
    "JARVIS_HCU_BIN",
    "JARVIS_HCU_SOCKET",
    "JARVIS_HANDS_SILENT_INTERACTIVE",
    "JARVIS_HANDS_INTERACTIVE_UI",
    # The background operator (owner decision 24 Dec 2026).
    "JARVIS_OPERATOR",
    "JARVIS_OPERATOR_MODEL",
    "JARVIS_OPERATOR_DAILY_LIMIT_INR",
)
PERSISTABLE_SETTINGS = PERSISTABLE_SETTINGS | frozenset(PROCESS_SETTINGS)


def export_process_settings(machine_settings: Mapping[str, str]) -> list[str]:
    """Put saved PROCESS_SETTINGS into os.environ with the usual precedence
    (machine.json first unless JARVIS_RUNTIME_ENV_OVERRIDES). Returns the
    names exported."""

    exported = []
    for name in PROCESS_SETTINGS:
        value = configured_text(name, machine_settings)
        if value is not None and os.environ.get(name) != value:
            os.environ[name] = value
            exported.append(name)
    return exported


def default_machine_config_path() -> Path:
    override = os.getenv(MACHINE_CONFIG_PATH_ENV)
    if override and override.strip():
        return Path(override.strip()).expanduser()

    local_app_data = os.getenv("LOCALAPPDATA")
    if local_app_data and local_app_data.strip():
        return Path(local_app_data) / "JARVIS" / "machine.json"
    return Path.home() / ".jarvis" / "machine.json"


def runtime_environment_overrides_enabled() -> bool:
    """Return whether persisted settings may be shadowed by environment values."""

    value = os.getenv(RUNTIME_ENV_OVERRIDES_ENV)
    if value is None:
        return False
    return value.strip().casefold() in _TRUE_VALUES


def load_machine_settings(path: Path | None = None) -> dict[str, str]:
    target = path or default_machine_config_path()
    if not target.exists():
        return {}

    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Unable to read JARVIS machine configuration at {target}. "
            "Run jarvis-setup to repair it."
        ) from exc

    if not isinstance(payload, dict):
        raise TypeError(
            f"Invalid JARVIS machine configuration at {target}: root must be an object"
        )
    if payload.get("schema_version") != MACHINE_CONFIG_SCHEMA_VERSION:
        raise RuntimeError(
            f"Unsupported JARVIS machine configuration schema at {target}; "
            "run jarvis-setup to regenerate it"
        )

    raw_settings = payload.get("settings")
    if not isinstance(raw_settings, dict):
        raise TypeError(
            f"Invalid JARVIS machine configuration at {target}: settings must be an object"
        )

    settings: dict[str, str] = {}
    for key, value in raw_settings.items():
        if key not in PERSISTABLE_SETTINGS:
            raise RuntimeError(
                f"Unsupported persisted JARVIS setting {key!r} in {target}; "
                "run jarvis-setup to regenerate the machine configuration"
            )
        if not isinstance(value, str):
            raise TypeError(
                f"Invalid persisted JARVIS setting {key!r} in {target}: value must be text"
            )
        settings[key] = value
    return settings


def save_machine_settings(
    settings: Mapping[str, str],
    path: Path | None = None,
) -> Path:
    target = path or default_machine_config_path()
    normalized: dict[str, str] = {}
    for key, value in settings.items():
        if key not in PERSISTABLE_SETTINGS:
            raise ValueError(f"JARVIS setting may not be persisted: {key}")
        if not isinstance(value, str):
            raise TypeError(f"Persisted JARVIS setting must be text: {key}")
        normalized[key] = value.strip()

    payload = {
        "schema_version": MACHINE_CONFIG_SCHEMA_VERSION,
        "settings": dict(sorted(normalized.items())),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def configured_text(
    name: str,
    machine_settings: Mapping[str, str],
    default: str | None = None,
) -> str | None:
    """Return configured value using safe machine-first precedence.

    Normal precedence is persisted machine setting, then environment value, then
    default. Environment may override an existing persisted setting only when
    ``JARVIS_RUNTIME_ENV_OVERRIDES`` is explicitly enabled for diagnostics.
    """

    if name in machine_settings and not runtime_environment_overrides_enabled():
        return machine_settings[name]

    environment_value = os.getenv(name)
    if environment_value is not None:
        return environment_value
    if name in machine_settings:
        return machine_settings[name]
    return default
