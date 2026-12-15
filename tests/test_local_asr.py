"""Local ASR: conversion, segmentation, metrics, observation-only shadow, benchmark."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
import types
import wave
from pathlib import Path

import numpy as np
import pytest

from jarvis.asr.engines import FakeEngine, build_engine
from jarvis.asr.metrics import cer, intent_agrees, wer
from jarvis.asr.segmenter import EnergySegmenter, to_16k_mono

ROOT = Path(__file__).resolve().parents[1]


def _tone(seconds: float, amplitude: int = 8000, rate: int = 16_000) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amplitude * np.sin(2 * np.pi * 220 * t)).astype(np.int16)


def test_48k_frames_become_16k_mono():
    stereo = np.repeat(_tone(0.03, rate=48_000), 2)
    out = to_16k_mono(stereo.tobytes(), 48_000, 2)
    assert len(out) == 480 and out.dtype == np.int16


def test_energy_segmenter_cuts_after_silence_and_drops_clicks():
    segmenter = EnergySegmenter(silence_ms=300, min_speech_ms=200)
    audio = np.concatenate(
        [_tone(0.06), np.zeros(8000, np.int16), _tone(0.8), np.zeros(8000, np.int16)]
    )
    pieces = segmenter.push(audio)
    assert len(pieces) == 1  # the 60 ms click is below min speech
    assert 0.8 <= len(pieces[0]) / 16_000 <= 1.2


@pytest.mark.parametrize(
    ("reference", "hypothesis", "agree"),
    [
        ("Notepad band kar do.", "notepad band kar do", True),
        ("Set the volume to thirty percent.", "set the volume to 30 percent", True),
        ("Set the volume to thirty percent.", "set the volume to 13 percent", False),
        ("Jarvis, stop.", "jarvis stop", True),
        ("What is the capital of Japan?", "what's the capital of japan", True),
    ],
)
def test_intent_agreement_is_the_practical_metric(reference, hypothesis, agree):
    assert intent_agrees(reference, hypothesis) is agree


def test_cer_is_script_agnostic_for_hinglish():
    # Same speech transcribed in Devanagari vs Latin script should be close.
    assert cer("नोटपैड खोलो", "notepad kholo") < 0.5
    assert wer("open notepad", "open notepad") == 0.0


def test_engine_specs():
    assert isinstance(build_engine("fake:hello"), FakeEngine)
    with pytest.raises(ValueError):
        build_engine("unknown:x")


class _Frame:
    def __init__(self, pcm: np.ndarray) -> None:
        self.data = pcm.tobytes()
        self.sample_rate = 48_000
        self.num_channels = 1


def test_shadow_runs_out_of_process_and_only_logs(caplog):
    from jarvis.asr.shadow import AsrShadowObserver

    caplog.set_level(logging.INFO)
    observer = AsrShadowObserver("fake:open notepad")
    turns = []
    conversation = types.SimpleNamespace(turns=turns)
    tap = observer.tap_factory(types.SimpleNamespace(conversation=conversation))
    for _ in range(50):
        tap(_Frame(_tone(0.01, rate=48_000)), time.monotonic())
    from jarvis.conversation import ConversationRole, ConversationTurn

    turns.append(ConversationTurn(role=ConversationRole.USER, text="Open Notepad."))
    observer.close()  # flush -> final hypothesis
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and observer.compared == 0:
        observer._poll_conversation()
        observer._compare()
        time.sleep(0.05)
    assert observer._process.pid != __import__("os").getpid()
    messages = [r.getMessage() for r in caplog.records]
    assert any("ASR shadow ready" in m for m in messages)
    comparison = [m for m in messages if "ASR shadow comparison" in m]
    assert comparison and "intent_agrees=True" in comparison[0]


def test_shadow_tap_never_blocks_when_the_worker_falls_behind():
    from jarvis.asr.shadow import AsrShadowObserver

    observer = AsrShadowObserver("fake:x")
    try:
        observer._frames = types.SimpleNamespace(
            put_nowait=lambda item: (_ for _ in ()).throw(__import__("queue").Full())
        )
        started = time.perf_counter()
        for _ in range(200):
            observer.tap(_Frame(_tone(0.01, rate=48_000)), time.monotonic())
        assert time.perf_counter() - started < 0.5
        assert observer.dropped == 200
    finally:
        observer._frames = types.SimpleNamespace(put=lambda *a, **k: None)
        observer._process.terminate()
        observer._closed.set()


def test_shadow_module_cannot_reach_tools_or_authority():
    source = (ROOT / "src/jarvis/asr/shadow.py").read_text(encoding="utf-8")
    for forbidden in ("execute_goal", "use_computer", "authorize", "execute_operation"):
        assert forbidden not in source


def test_benchmark_tool_end_to_end_with_fake_engine(tmp_path):
    recordings = tmp_path / "rec"
    recordings.mkdir()
    manifest = []
    for item_id, text in (("a", "open notepad"), ("b", "mute")):
        path = recordings / f"{item_id}.wav"
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16_000)
            handle.writeframes(_tone(0.5).tobytes())
        manifest.append({"id": item_id, "lang": "en", "text": text, "audio": path.name})
    (recordings / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    out = tmp_path / "report.md"
    env = {**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")}
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/asr_benchmark/benchmark.py"),
            "--recordings",
            str(recordings),
            "--engine",
            "fake:open notepad",
            "--out",
            str(out),
        ],
        check=True,
        env=env,
        timeout=120,
    )
    report = out.read_text(encoding="utf-8")
    assert "### fake:open notepad" in report
    assert "| all | 2 |" in report and "1/2" in report
    data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert data[0]["peak_rss_mb"] > 0 and "load_ms" in data[0]
