"""Desktop-engine settings saved in machine.json reach the process environment."""

from jarvis.machine_config import (
    PROCESS_SETTINGS,
    export_process_settings,
    load_machine_settings,
    save_machine_settings,
)


def test_saved_engine_settings_are_exported(monkeypatch, tmp_path):
    for name in PROCESS_SETTINGS:
        # setenv first so the teardown restores the original (absent) value
        # even though export_process_settings writes os.environ directly.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.delenv("JARVIS_RUNTIME_ENV_OVERRIDES", raising=False)
    path = tmp_path / "machine.json"
    save_machine_settings(
        {
            "JARVIS_HANDS_DESKTOP_ENGINE": "hcu",
            "JARVIS_HCU_BIN": r"E:\\Jarvis\\HCU\\bin\\computer-use.exe",
            "JARVIS_HANDS_SILENT_INTERACTIVE": "1",
            "JARVIS_HANDS_INTERACTIVE_UI": "0",
            "JARVIS_OWNER_VERIFICATION": "session",
        },
        path,
    )
    machine = load_machine_settings(path)
    exported = export_process_settings(machine)
    import os

    assert os.environ["JARVIS_HANDS_DESKTOP_ENGINE"] == "hcu"
    assert os.environ["JARVIS_HANDS_SILENT_INTERACTIVE"] == "1"
    assert "JARVIS_HCU_SOCKET" not in exported
    from jarvis.computer.hcu_engine import engine_selected

    assert engine_selected()


def test_machine_value_wins_over_a_stale_environment(monkeypatch):
    monkeypatch.delenv("JARVIS_RUNTIME_ENV_OVERRIDES", raising=False)
    monkeypatch.setenv("JARVIS_HANDS_DESKTOP_ENGINE", "")
    export_process_settings({"JARVIS_HANDS_DESKTOP_ENGINE": "hcu"})
    import os

    assert os.environ["JARVIS_HANDS_DESKTOP_ENGINE"] == "hcu"


def test_nothing_saved_changes_nothing(monkeypatch):
    for name in PROCESS_SETTINGS:
        # setenv first so the teardown restores the original (absent) value
        # even though export_process_settings writes os.environ directly.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    assert export_process_settings({}) == []
