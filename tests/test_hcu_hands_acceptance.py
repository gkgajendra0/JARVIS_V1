"""The owner-machine HCU acceptance harness, run end to end on the fake daemon.

This checks the harness logic (case sequencing, pass/fail judgement, report)
before the owner runs it; it is not physical evidence.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from tests.hcu_fake_daemon import FakeHcuDaemon, calculator, notepad
from tests.test_desktop_engine_integration import (  # noqa: F401 - fixture
    Catalog,
    _world,
    spoken,
)
from tests.test_windows_practical_commands import RecordingAuthority

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
import hcu_hands_acceptance as acceptance


@pytest.mark.asyncio
async def test_stage1_passes_every_case_against_a_correct_engine(
    monkeypatch,
    tmp_path,
    spoken,  # noqa: F811 - pytest fixture
):
    # Real Authority + OPA in hands-free (spoken) mode, as the launcher runs it.
    world = spoken
    daemon = world.daemon
    daemon.windows["w1"].elements[0]["value"] = acceptance.FIXTURE_TEXT
    daemon.windows["w2"].elements[0]["name"] = "Display is 0"
    monkeypatch.setattr("jarvis.hands.app_catalog.WindowsAppsFolderCatalog", Catalog)

    def launch(argv):
        if argv[0] == "calc.exe":
            daemon.active = "w2"

    async def no_sleep(_seconds):
        return None

    def stop_daemon(*_args, **_kwargs):
        daemon.restart_engine()

    from jarvis.computer import hcu_engine

    monkeypatch.setattr(acceptance, "_launch", launch)
    monkeypatch.setattr(acceptance.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(acceptance.subprocess, "run", stop_daemon)
    real_engine = hcu_engine.HcuDesktopEngine
    monkeypatch.setattr(
        hcu_engine,
        "HcuDesktopEngine",
        lambda **_kw: real_engine(transport_factory=lambda: daemon),
    )
    monkeypatch.setenv("JARVIS_HCU_BIN", "computer-use.exe")
    monkeypatch.setenv("JARVIS_HCU_SOCKET", "d.sock")

    # P1: Notepad's File menu sits at native (400,150)+(40x20) on a 3440x1440
    # screen; the engine frame is 1366x572 and the window is mapped from the
    # same native layout the harness uses.
    from jarvis.computer import window_geometry
    from jarvis.computer.window_geometry import NativeLayout, Rect, frame_rect

    screen = Rect(0, 0, 3440, 1440)
    layout = NativeLayout(Rect(250, 100, 1720, 900), screen, screen)
    monkeypatch.setattr(window_geometry, "_native_layout", lambda pid, title: layout)
    world.geometry.value = frame_rect(layout, *daemon.screen_size)
    daemon.windows["w1"].elements[1]["bounds"] = [400, 150, 40, 20]
    picture = tmp_path / "frame.png"
    picture.write_bytes(b"\x89PNG" + b"0" * 32)
    daemon.picture_path = str(picture)

    # T1: the text reader sees Notepad's menu (the fake OCR returns it).
    from jarvis.computer.screen_ocr import OcrLine, OcrWord

    world.ocr.lines = [OcrLine("File Edit View", (OcrWord("File", 5, 5, 20, 10),))]

    # I1: one installer-based app whose shortcut names its program.
    from jarvis.computer import window_identity
    from jarvis.hands.app_catalog import InstalledApp

    monkeypatch.setattr(
        acceptance,
        "_catalog_entries",
        lambda: (
            InstalledApp("Notepad", "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"),
            InstalledApp("Fictional Browser", "FictionalBrowser"),
        ),
    )
    monkeypatch.setattr(
        window_identity,
        "shortcut_target",
        lambda app_id: (
            r"C:\Fictional\browser.exe" if app_id == "FictionalBrowser" else ""
        ),
    )

    runtime = world.tools._runtime
    summary = await acceptance.run_stage1(runtime, tmp_path)
    failed = [row for row in summary["cases"] if not row["pass"]]
    assert failed == [], json.dumps(failed, indent=2)
    assert [row["id"] for row in summary["cases"]] == [
        "E0",
        "N1",
        "N2",
        "N3",
        "N4",
        "N5",
        "N6",
        "N7",
        "N8",
        "K1",
        "F1",
        "C1",
        "R1",
        "S1",
        "P1",
        "T1",
        "I1",
    ]
    assert daemon.windows["w1"].elements[0]["value"] == "done"
    report = acceptance.report({**summary, "resources": {"available": False}})
    assert "17/17 cases passed" in report


@pytest.mark.asyncio
async def test_stage1_reports_a_failure_truthfully(monkeypatch, tmp_path):
    daemon = FakeHcuDaemon(notepad(), calculator(), active="w1")
    daemon.windows["w1"].elements[0]["value"] = "something else"
    world = _world(monkeypatch, daemon, RecordingAuthority())
    monkeypatch.setattr(acceptance, "_launch", lambda argv: None)

    async def no_sleep(_seconds):
        return None

    from jarvis.computer import hcu_engine

    real_engine = hcu_engine.HcuDesktopEngine
    monkeypatch.setattr(acceptance.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(acceptance.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(
        hcu_engine,
        "HcuDesktopEngine",
        lambda **_kw: real_engine(transport_factory=lambda: daemon),
    )
    monkeypatch.setenv("JARVIS_HCU_BIN", "computer-use.exe")
    monkeypatch.setenv("JARVIS_HCU_SOCKET", "d.sock")
    summary = await acceptance.run_stage1(world.tools._runtime, tmp_path)
    by_id = {row["id"]: row for row in summary["cases"]}
    assert by_id["N2"]["pass"] is False  # fixture text not found
    assert by_id["F1"]["pass"] is False  # nothing changed the foreground


def test_voice_report_counts_desktop_steps(tmp_path):
    log = tmp_path / "acceptance-hcu-voice-1.jsonl"
    lines = [
        {
            "message": "Desktop step | action=observe | status=succeeded | outcome=succeeded"
        },
        {"message": "Desktop step | action=type | status=succeeded | outcome=applied"},
        {"message": "Desktop step | action=click | status=failed | outcome=no_effect"},
        {"message": "unrelated"},
    ]
    log.write_text("\n".join(json.dumps(item) for item in lines), encoding="utf-8")
    text = acceptance.voice_report(tmp_path)
    assert '"succeeded": 2' in text and '"failed": 1' in text
    assert "unrelated" not in text
