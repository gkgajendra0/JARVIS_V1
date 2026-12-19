from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))

import practical_acceptance_report as report


def _log(tmp_path: Path, events: list[str]) -> Path:
    path = tmp_path / "run.jsonl"
    path.write_text(
        "\n".join(
            json.dumps({"event": e, "timestamp": "2026-12-15T10:26:32.452000Z"})
            for e in events
        ),
        encoding="utf-8",
    )
    return path


def test_realtime_section_counts_base_symptoms_and_new_evidence(tmp_path):
    path = _log(
        tmp_path,
        [
            "Exception in callback Queue.put_nowait(rtc.AudioFram...uration=0.010))",
            "VAD inference is slower than realtime",
            "Event loop stall | duration_ms=812 | stack=jarvis/x.py:1(f) > ... > a.py:2(g)",
            "Microphone delivery delayed; caught up | lag_ms=830 | dropped_since_last=0 | dropped_total=0",
            "Microphone capture closed | delivered=9000 | dropped=0 | portaudio_overflows=0 | max_delivery_lag_ms=830",
            "Hands admission held for an unfinished utterance | outcome=superseded | waited_ms=1400 | generation=1 | activity_epoch=3",
            "Hands continuation joined | fragments=2 | activity_epoch=3 | generation=2",
            "Model-initiated Gemini generation queued without a synthetic barge-in",
        ],
    )
    text = report.render_realtime(path)
    assert "legacy capture QueueFull (frames lost): 1" in text
    assert "VAD slower than realtime: 1" in text
    assert "Hands continuations joined: 1" in text
    assert "model generations queued without barge-in: 1" in text
    assert "delivered=9000 dropped=0" in text
    assert "admission held: outcome=superseded waited_ms=1400" in text
    assert "| 812 | jarvis/x.py:1(f)" in text
