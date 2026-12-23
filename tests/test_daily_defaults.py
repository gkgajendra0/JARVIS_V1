"""Normal launcher defaults (owner decision 22 Dec 2026)."""

from pathlib import Path

from jarvis.voice.daily_defaults import apply_daily_defaults, hcu_candidates


def _install_hcu(home: Path) -> Path:
    exe = hcu_candidates(home)[1]
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return exe


def test_fresh_start_gets_session_mode_and_the_installed_engine(tmp_path):
    exe = _install_hcu(tmp_path)
    env: dict[str, str] = {}
    applied = apply_daily_defaults(env, machine={}, home=tmp_path)
    assert env == {
        "JARVIS_OWNER_VERIFICATION": "session",
        "JARVIS_HANDS_DESKTOP_ENGINE": "hcu",
        "JARVIS_HCU_BIN": str(exe),
        "JARVIS_HANDS_SILENT_INTERACTIVE": "1",
    }
    assert applied == env


def test_engine_stays_off_without_the_executable(tmp_path):
    env: dict[str, str] = {}
    apply_daily_defaults(env, machine={}, home=tmp_path)
    assert env == {"JARVIS_OWNER_VERIFICATION": "session"}


def test_explicit_owner_choices_win(tmp_path):
    _install_hcu(tmp_path)
    env = {"JARVIS_OWNER_VERIFICATION": "hello"}
    apply_daily_defaults(
        env, machine={"JARVIS_HANDS_DESKTOP_ENGINE": "off"}, home=tmp_path
    )
    assert env == {"JARVIS_OWNER_VERIFICATION": "hello"}


def test_saved_binary_path_is_used(tmp_path):
    exe = tmp_path / "elsewhere" / "computer-use.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    env: dict[str, str] = {}
    apply_daily_defaults(env, machine={"JARVIS_HCU_BIN": str(exe)}, home=tmp_path)
    assert env["JARVIS_HANDS_DESKTOP_ENGINE"] == "hcu"
    assert env["JARVIS_HCU_BIN"] == str(exe)


def test_home_is_the_folder_that_holds_the_app_checkout():
    import jarvis.voice.daily_defaults as module
    from jarvis.voice.daily_defaults import jarvis_home

    here = Path(module.__file__).resolve()
    checkout = here.parents[3]
    assert checkout.parent == jarvis_home()
    assert (jarvis_home() / checkout.name / "src" / "jarvis" / "voice").is_dir()
