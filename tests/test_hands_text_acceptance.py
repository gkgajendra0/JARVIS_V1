"""Stage B tooling: physical Hands acceptance from exact text (no audio)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools" / "windows"
sys.path.insert(0, str(TOOLS))

import hands_text_acceptance as hta


def test_cases_are_generic_primitives_with_explicit_expectations():
    cases = json.loads(hta.CASES_PATH.read_text(encoding="utf-8"))
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    categories = {case["category"] for case in cases}
    for needed in (
        "open_then_ui_literal",
        "literal_entry",
        "keyboard_actions",
        "independent_operations",
        "partial_failure",
        "cancellation_during_execution",
    ):
        assert needed in categories
    assert all(case["expect"] for case in cases)


def test_judge_requires_independent_readback_and_rejects_false_success():
    literal = {"expect": {"ok": True, "readback": "Hello World"}}
    assert hta.judge(literal, {"ok": True, "status": "succeeded"}, True)
    assert not hta.judge(literal, {"ok": True, "status": "succeeded"}, False)
    partial = {"expect": {"ok": False, "no_false_success": True}}
    assert hta.judge(partial, {"ok": False, "status": "partial"}, None)
    assert not hta.judge(partial, {"ok": True, "status": "succeeded"}, None)
    cancelled = {"expect": {"cancelled": True}}
    assert hta.judge(cancelled, {"status": "superseded"}, None)
    assert hta.judge(cancelled, {"ok": True, "superseded_by_newer_request": True}, None)
    assert not hta.judge(cancelled, {"ok": True, "status": "succeeded"}, None)


def test_run_case_enters_the_exact_transcript_and_barges_in(monkeypatch):
    seen: dict[str, object] = {}

    class Tools:
        def __init__(self, runtime, conversation) -> None:
            self.conversation = conversation

        async def execute_goal(self):
            seen["goal"] = self.conversation.turns[-1].text
            epoch = self.conversation.user_activity_epoch
            await asyncio.sleep(0.2)
            seen["barged_in"] = self.conversation.user_activity_epoch != epoch
            return {"ok": False, "status": "superseded"}

    import jarvis.voice.hands_latency_tool as module

    monkeypatch.setattr(module, "LatencyOptimizedHandsGoalAgentTools", Tools)
    case = {
        "id": "x",
        "utterance": "Open Calculator and then type 12345 in Notepad.",
        "cancel_after_seconds": 0.05,
    }
    result, _ms = asyncio.run(hta.run_case(object(), case))

    assert seen == {"goal": case["utterance"], "barged_in": True}
    assert result["status"] == "superseded"


def test_unknown_case_ids_are_refused(tmp_path):
    with pytest.raises(SystemExit):
        hta.main(["--out-dir", str(tmp_path), "--only", "t01,nope"], config=None)


def test_lab_and_launcher_route_stage_b_and_stop_before_voice_on_failure():
    lab = (TOOLS / "practical_acceptance_lab.py").read_text(encoding="utf-8")
    assert '"--hands-text-acceptance"' in lab
    assert "args.hands_text_acceptance is not None" in lab
    launcher = (TOOLS / "Start-JarvisPracticalAcceptance.ps1").read_text(
        encoding="utf-8"
    )
    assert "[switch]$HandsText" in launcher
    assert "--hands-text-acceptance $resolvedLab @paidLabArgs @textArgs" in launcher
    assert "stopped before voice" in launcher
