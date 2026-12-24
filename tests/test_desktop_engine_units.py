"""Unit contracts of the desktop engine integration (no Windows required)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
from tests.hcu_fake_daemon import FakeHcuDaemon, notepad

from jarvis.capabilities.desktop_interact import (
    control_consequence,
    key_consequence,
    normalize_keys,
)
from jarvis.computer.desktop_engine import DesktopEngineError
from jarvis.computer.hcu_engine import HcuDesktopEngine, _translate
from jarvis.computer.window_identity import ProcessIdentity, identity_matches_app
from jarvis.third_party import hcu_sdk as hcu

SDK_DIR = Path(__file__).resolve().parents[1] / "src/jarvis/third_party/hcu_sdk"


def test_vendored_sdk_is_byte_identical_to_its_pinned_upstream_files():
    provenance = json.loads((SDK_DIR / "PROVENANCE.json").read_text())
    assert provenance["commit"] == "3dce91a97018837ea4bf5522924e6851ec2cb4a0"
    assert provenance["modified"] is False
    for name, digest in provenance["files"].items():
        assert hashlib.sha256((SDK_DIR / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("ctrl+a", ("CTRL", "A")),
        ("BACKSPACE", ("BACKSPACE",)),
        ("shift+down", ("SHIFT", "DOWN")),
        ("ctrl+z", ("CTRL", "Z")),
        ("7", ("7",)),
    ],
)
def test_editing_chords_are_allowed(keys, expected):
    assert normalize_keys(keys) == expected


@pytest.mark.parametrize(
    "keys",
    [
        "RETURN",
        "ALT+F4",
        "ALT+TAB",
        "WIN+R",
        "CTRL+ALT+DELETE",
        "F5",
        "",
        "CTRL+SHIFT+ESC",
        "A+B",
    ],
)
def test_submitting_saving_closing_and_system_chords_are_refused(keys):
    with pytest.raises(ValueError):
        normalize_keys(keys)


def test_tab_chords_are_allowed_and_closing_a_tab_is_confirmed_first():
    from jarvis.capabilities.desktop_interact import key_consequence

    for chord in ("CTRL+T", "CTRL+N", "CTRL+TAB", "CTRL+SHIFT+TAB", "CTRL+SHIFT+T"):
        assert key_consequence(normalize_keys(chord)) == ""
    # CTRL+W may close a document with unsaved work: the owner confirms it.
    assert key_consequence(normalize_keys("CTRL+W")) == "destructive"


@pytest.mark.parametrize(
    ("name", "consequence"),
    [
        ("Send", "external_side_effect"),
        ("Delete message", "destructive"),
        ("Save as", "persistent_write"),
        ("Save and delete", "destructive"),  # the most serious wins
        ("Sign in", "blocked"),
        ("Settings", "blocked"),
        ("Pay now", "blocked"),
        ("Equals", ""),
        ("Sender name", ""),  # whole words only
    ],
)
def test_control_consequences(name, consequence):
    assert control_consequence(name) == consequence


@pytest.mark.parametrize(
    ("keys", "consequence"),
    [
        ("ENTER", "external_side_effect"),
        ("CTRL+S", "persistent_write"),
        ("CTRL+P", "persistent_write"),
        ("CTRL+A", ""),
        ("DOWN", ""),
    ],
)
def test_key_consequences(keys, consequence):
    assert key_consequence(normalize_keys(keys)) == consequence


@pytest.mark.parametrize(
    ("text", "yes"),
    [
        ("Yes.", True),
        ("Yes, do it.", True),
        ("Haan kar do", True),
        ("Okay, send it", True),
        ("Ji", True),
        ("No", False),
        ("Yes, no wait", False),
        ("nós", False),
        ("Don't send it", False),
        ("Nahi", False),
        ("Yes and also open Calculator after that please", False),
        ("", False),
    ],
)
def test_spoken_yes_is_short_plain_assent(text, yes):
    from jarvis.authority.spoken_confirmation import is_spoken_yes

    assert is_spoken_yes(text) is yes


def test_packaged_app_identity_is_an_exact_aumid_match():
    identity = ProcessIdentity(
        1, r"C:\x\Notepad.exe", 5, "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
    )
    assert identity_matches_app("Microsoft.WindowsNotepad_8wekyb3d8bbwe!App", identity)
    assert not identity_matches_app(
        "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", identity
    )
    no_aumid = ProcessIdentity(1, r"C:\x\notepad.exe", 5, "")
    assert (
        identity_matches_app("Microsoft.WindowsNotepad_8wekyb3d8bbwe!App", no_aumid)
        is False
    )


def test_desktop_app_identity_is_the_full_image_path_via_known_folder():
    identity = ProcessIdentity(1, r"C:\Program Files\Notepad++\notepad++.exe", 5)
    app_id = r"{905E63B6-C1BF-494E-B29C-65B732D3D21A}\Notepad++\notepad++.exe"
    folders = {"905E63B6-C1BF-494E-B29C-65B732D3D21A": r"C:\Program Files"}
    assert identity_matches_app(app_id, identity, known_folder=folders.get)
    other = ProcessIdentity(1, r"C:\Temp\notepad++.exe", 5)
    assert identity_matches_app(app_id, other, known_folder=folders.get) is False


def test_unverifiable_catalogue_ids_are_reported_as_unknown():
    identity = ProcessIdentity(1, r"C:\x\app.exe", 5)
    assert identity_matches_app("Vendor.SomeShortcut", identity) is None
    assert identity_matches_app("", identity) is None


def test_partial_batch_error_reports_input_as_emitted():
    record = hcu.Record.wrap(
        {
            "ok": False,
            "code": "stale_ref",
            "message": 'actions[2].ref: short AX ref "r61" is superseded',
            "input_emitted": True,
            "completed": 2,
            "requested": 5,
            "evidence": {"mutation_unknown": True, "partial_sequence": True},
        }
    )
    error = _translate(hcu.error_class("stale_ref")(record), mutation=True)
    assert error.input_emitted is True and error.effect == "unknown"
    assert (error.completed, error.requested) == (2, 5)


def test_pre_input_refusal_reports_no_effect():
    record = hcu.Record.wrap(
        {"ok": False, "code": "stale_ref", "message": "gone", "input_emitted": False}
    )
    error = _translate(hcu.error_class("stale_ref")(record), mutation=True)
    assert error.input_emitted is False and error.effect == "none"


def test_transport_loss_after_input_is_unknown_and_reconnects():
    daemon = FakeHcuDaemon(notepad())
    engine = HcuDesktopEngine(transport_factory=lambda: daemon)
    daemon.transport_drop_after_input = True
    with pytest.raises(DesktopEngineError) as caught:
        engine.act("w1", {"type": "type", "ref": "r2", "text": "x"}, request_id="id-1")
    assert caught.value.code == "effect_unknown" and caught.value.input_emitted is None
    assert engine.windows()  # a new connection serves the next call


def test_repeated_request_id_replays_without_new_input():
    daemon = FakeHcuDaemon(notepad())
    engine = HcuDesktopEngine(transport_factory=lambda: daemon)
    first = engine.act(
        "w1", {"type": "type", "ref": "r2", "text": "x"}, request_id="id-2"
    )
    second = engine.act(
        "w1", {"type": "type", "ref": "r2", "text": "x"}, request_id="id-2"
    )
    assert not first.replayed and second.replayed
    assert daemon.input_count() == 1


def test_engine_requires_a_configured_binary(monkeypatch, tmp_path):
    monkeypatch.delenv("JARVIS_HCU_BIN", raising=False)
    engine = HcuDesktopEngine(socket_path=str(tmp_path / "s" / "d.sock"))
    with pytest.raises(DesktopEngineError) as caught:
        engine.windows()
    assert caught.value.code == "engine_unavailable"
    assert caught.value.input_emitted is False


def test_executor_is_registered_only_when_the_engine_is_selected(monkeypatch):
    from jarvis.capabilities import runtime as runtime_module

    monkeypatch.delenv("JARVIS_HANDS_DESKTOP_ENGINE", raising=False)
    assert runtime_module._desktop_engine_executor() is None
    monkeypatch.setenv("JARVIS_HANDS_DESKTOP_ENGINE", "hcu")
    executor = runtime_module._desktop_engine_executor()
    assert executor is not None and executor.operations == ("desktop_interact",)


def test_live_instructions_switch_to_typed_desktop_steps(monkeypatch):
    from jarvis.voice.agent import build_instructions
    from jarvis.voice.desktop_tool import DESKTOP_INSTRUCTIONS
    from jarvis.voice.interactive_ui import (
        INTERACTIVE_UI_ENV,
        INTERACTIVE_UI_INSTRUCTIONS,
    )

    monkeypatch.setenv(INTERACTIVE_UI_ENV, "1")
    monkeypatch.delenv("JARVIS_HANDS_DESKTOP_ENGINE", raising=False)
    assert INTERACTIVE_UI_INSTRUCTIONS in build_instructions()
    monkeypatch.setenv("JARVIS_HANDS_DESKTOP_ENGINE", "hcu")
    text = build_instructions()
    assert DESKTOP_INSTRUCTIONS in text and INTERACTIVE_UI_INSTRUCTIONS not in text


def test_nothing_executed_keeps_interactive_desktop_context():
    from jarvis.voice.interactive_ui import DesktopState, InteractiveDesktopContext

    context = InteractiveDesktopContext()
    context._state = DesktopState("Notepad", "Notepad!App", "open notepad", 1, 0.0)
    context.remember_open(2, "type hello", [])  # e.g. a planner timeout
    assert context._state is not None


def test_frame_host_owner_resolves_to_the_single_hosted_app(monkeypatch):
    from jarvis.computer import window_identity as wi

    host = ProcessIdentity(900, r"C:\Windows\System32\ApplicationFrameHost.exe", 1)
    calc = ProcessIdentity(
        5151,
        r"C:\Program Files\WindowsApps\Calc\CalculatorApp.exe",
        2,
        "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App",
    )
    other = ProcessIdentity(5252, r"C:\Program Files\WindowsApps\X\Other.exe", 3)
    table = {900: host, 5151: calc, 5252: other}
    monkeypatch.setattr(wi, "_raw_process_identity", table.get)
    monkeypatch.setattr(wi, "_hosted_process_ids", lambda pid, title: [5151, 5252])
    assert wi.process_identity(900, title="Calculator", app="CalculatorApp") == calc
    # Ambiguous or unmatched hosting falls back to the host, which never
    # matches an application identity (callers refuse instead of guessing).
    assert wi.process_identity(900, title="Calculator", app="Nope") == host
    assert wi.process_identity(5151) == calc


def test_daemon_unavailable_restarts_the_engine_and_retries_once():
    daemon = FakeHcuDaemon(notepad())
    connects = []

    def factory():
        connects.append(1)
        return daemon

    engine = HcuDesktopEngine(transport_factory=factory)
    engine.windows()
    original = daemon.__call__
    calls = {"n": 0}

    class Flaky:
        hello = daemon.hello

        def __call__(self, method, params):
            calls["n"] += 1
            if calls["n"] == 1:
                raise hcu.DaemonUnavailable("cannot connect")
            return original(method, params)

        def close(self):
            pass

    flaky = Flaky()
    engine._transport_factory = lambda: (connects.append(1), flaky)[1]
    engine._desktop = None
    assert engine.windows()
    assert calls["n"] == 2 and len(connects) == 3


def test_useful_controls_come_first_in_screen_order():
    from jarvis.capabilities.desktop_interact import _control_tier
    from jarvis.computer.desktop_engine import EngineElement

    elements = [
        EngineElement(ref=f"t{i}", role="text", name=f"label {i}") for i in range(90)
    ]
    elements += [
        EngineElement(ref="c1", role="listitem", name="Fictional Contact"),
        EngineElement(ref="s1", role="textbox", name="Search"),
        EngineElement(ref="c2", role="listitem", name="Another Contact"),
    ]
    ranked = sorted(elements, key=_control_tier)
    assert [e.ref for e in ranked[:3]] == ["s1", "c1", "c2"]
    assert ranked[3].ref == "t0"  # the rest keeps screen order


def test_bare_aumid_desktop_apps_verify_by_their_shortcut_target():
    chrome = ProcessIdentity(
        1, r"C:\Program Files\Google\Chrome\Application\chrome.exe", 5
    )
    targets = {"Chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe"}
    assert identity_matches_app("Chrome", chrome, link_target=targets.get) is True
    # A different program (or a launcher stub) proves nothing: unverifiable.
    other = ProcessIdentity(1, r"C:\Users\x\AppData\Local\Discord\app\Discord.exe", 5)
    targets["Discord"] = r"C:\Users\x\AppData\Local\Discord\Update.exe"
    assert identity_matches_app("Discord", other, link_target=targets.get) is None
    assert identity_matches_app("Chrome", other, link_target=targets.get) is None
    assert identity_matches_app("Unknown", chrome, link_target=targets.get) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Shell AppsFolder")
def test_real_start_menu_shortcuts_report_their_target_program():
    import os

    from win32com.client import Dispatch

    from jarvis.computer.window_identity import shortcut_target

    folder = Dispatch("Shell.Application").NameSpace(
        "shell:::{4234d49b-0245-4df3-b780-3893943456e1}"
    )
    items = folder.Items()
    bare = [
        str(items.Item(i).Path)
        for i in range(int(items.Count))
        if "!" not in str(items.Item(i).Path) and "\\" not in str(items.Item(i).Path)
    ]
    if not bare:
        pytest.skip("no bare-AUMID Start menu items on this machine")
    resolved = {app_id: shortcut_target(app_id) for app_id in bare[:40]}
    found = {k: v for k, v in resolved.items() if v}
    assert found, f"no bare-AUMID item reported a target program: {sorted(bare)[:10]}"
    assert all(os.path.isfile(v) for v in found.values())


@pytest.mark.parametrize(
    ("keys", "parts"),
    [
        ("CTRL+F", ("CTRL", "F")),
        ("Control+K", ("CTRL", "K")),
        ("ctrl + l", ("CTRL", "L")),
        ("Esc", ("ESCAPE",)),
        ("ArrowDown", ("DOWN",)),
    ],
)
def test_search_chords_and_common_key_spellings_are_accepted(keys, parts):
    from jarvis.capabilities.desktop_interact import normalize_keys

    assert normalize_keys(keys) == parts


def test_controls_carry_their_screen_centre_for_ordinal_requests():
    from jarvis.computer.hcu_engine import _element

    first = _element(
        {"ref": "r1", "role": "button", "name": "A", "bounds": [10, 20, 100, 40]}
    )
    assert first.summary()["at"] == "60,40"
    assert (
        "at"
        not in _element(
            {"ref": "r2", "role": "button", "bounds": [0, 0, 0, 0]}
        ).summary()
    )
    assert "at" not in _element({"ref": "r3", "role": "button"}).summary()
