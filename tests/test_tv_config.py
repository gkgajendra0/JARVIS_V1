from __future__ import annotations

import pytest

from jarvis.tv.config import DEFAULT_PROTOCOL_VERSION, TV_PORT, load_tv_config

_KEYS = (
    "JARVIS_TV_CONTROL_ENABLED",
    "JARVIS_TV_HOST",
    "JARVIS_TV_MAC",
    "JARVIS_TV_PORT",
    "JARVIS_TV_CAMERA_DEVICE_INDEX",
    "JARVIS_VISION_LENOVO_DEVICE_INDEX",
    "JARVIS_TV_PROTOCOL_VERSION",
    "JARVIS_TV_MAX_STEPS",
    "JARVIS_TV_CALIBRATION",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults_on_but_not_configured():
    cfg = load_tv_config(machine={})
    assert cfg.enabled is True
    assert cfg.configured is False
    assert cfg.port == TV_PORT
    assert cfg.protocol_version == DEFAULT_PROTOCOL_VERSION


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("JARVIS_TV_HOST", "192.168.1.6")
    monkeypatch.setenv("JARVIS_TV_MAC", "50:ba:02:ae:0d:18")
    monkeypatch.setenv("JARVIS_TV_CONTROL_ENABLED", "0")
    monkeypatch.setenv("JARVIS_TV_MAX_STEPS", "7")
    cfg = load_tv_config(machine={})
    assert cfg.host == "192.168.1.6"
    assert cfg.configured is True
    assert cfg.enabled is False
    assert cfg.max_steps == 7


def test_camera_index_defaults_to_lenovo(monkeypatch):
    monkeypatch.setenv("JARVIS_VISION_LENOVO_DEVICE_INDEX", "2")
    cfg = load_tv_config(machine={})
    assert cfg.camera_device_index == 2


def test_machine_json_fallback_when_env_absent():
    cfg = load_tv_config(
        machine={"JARVIS_TV_HOST": "10.0.0.5", "JARVIS_TV_MAC": "aa:bb:cc:dd:ee:ff"}
    )
    assert cfg.host == "10.0.0.5"
    assert cfg.configured is True
