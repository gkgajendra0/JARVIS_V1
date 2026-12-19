"""Qualification of silent success without weakening the real result contract."""

from types import SimpleNamespace

import pytest
from google.genai import types
from livekit.agents.llm import FunctionCall, ToolResult
from livekit.agents.llm.utils import make_function_call_output
from livekit.plugins.google.realtime import realtime_api

from jarvis.config import DEFAULT_GEMINI_REALTIME_MODEL
from jarvis.voice.silent_hands import SILENT_INTERACTIVE_ENV, interactive_tool_result


def _context(*, behavior=types.Behavior.NON_BLOCKING):
    model = realtime_api.RealtimeModel(
        api_key="offline-test-key", model=DEFAULT_GEMINI_REALTIME_MODEL
    )
    model.update_options(tool_behavior=behavior)
    return SimpleNamespace(session=SimpleNamespace(llm=SimpleNamespace(inner=model)))


def _success(operation="open_app"):
    return {
        "ok": True,
        "status": "succeeded",
        "completion_mode": "canonical_transcript",
        "completed_steps": 1,
        "results": [
            {
                "operation": operation,
                "ok": True,
                "status": "succeeded",
                "data": {"verification_passed": True},
            }
        ],
        "observations": [
            {
                "operation": operation,
                "ok": True,
                "status": "succeeded",
                "verified": True,
            }
        ],
    }


def test_silence_is_opt_in(monkeypatch):
    monkeypatch.delenv(SILENT_INTERACTIVE_ENV, raising=False)
    compact = {"ok": True, "status": "succeeded"}
    assert interactive_tool_result(_context(), _success(), compact) is compact


def test_real_sdk_serializes_verified_success_without_reply(monkeypatch):
    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    compact = {"ok": True, "status": "succeeded", "guidance": "Speak the result."}
    output = interactive_tool_result(_context(), _success(), compact)
    assert isinstance(output, ToolResult)
    assert output.reply_required is False
    assert output.output["ok"] is True
    assert "Remain silent" in output.output["guidance"]
    assert compact["guidance"] == "Speak the result."
    serialized = make_function_call_output(
        fnc_call=FunctionCall(call_id="call-1", name="use_computer", arguments="{}"),
        output=output,
        exception=None,
    ).fnc_call_out
    assert serialized.is_error is False
    assert serialized.reply_required is False


@pytest.mark.parametrize(
    "updates",
    [
        {"status": "failed", "ok": False},
        {"status": "unverified"},
        {"status": "clarification_required"},
        {"status": "incomplete"},
        {"status": "outcome_unknown"},
        {"superseded_by_newer_request": True},
        {"execution_outcome": "not_started"},
        {"execution_outcome": "outcome_unknown"},
        {"completed_steps": 2},
        {"unsatisfied_parts": ["remaining step"]},
        {"unverified_parts": ["unverified step"]},
        {"completion_mode": "planner"},
    ],
)
def test_nonterminal_or_ineligible_outcomes_still_reply(monkeypatch, updates):
    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    compact = {"status": "original"}
    assert (
        interactive_tool_result(_context(), {**_success(), **updates}, compact)
        is compact
    )


@pytest.mark.parametrize("operation", ["get_master_volume", "execute_windows_plan"])
def test_read_and_unqualified_ui_plan_still_reply(monkeypatch, operation):
    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    compact = {"ok": True}
    assert interactive_tool_result(_context(), _success(operation), compact) is compact


def test_missing_explicit_verification_still_replies(monkeypatch):
    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    result = _success()
    result["results"][0]["data"] = {}
    compact = {"ok": True}
    assert interactive_tool_result(_context(), result, compact) is compact


def test_blocking_and_unknown_providers_still_reply(monkeypatch):
    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    compact = {"ok": True}
    assert (
        interactive_tool_result(
            _context(behavior=types.Behavior.BLOCKING), _success(), compact
        )
        is compact
    )
    assert interactive_tool_result(object(), _success(), compact) is compact


@pytest.mark.parametrize("action", ["inspect", "search", "get_value", "focus"])
def test_only_verified_direct_focus_can_be_silent(monkeypatch, action):
    monkeypatch.setenv(SILENT_INTERACTIVE_ENV, "1")
    result = _success("execute_windows_plan")
    result["completion_mode"] = "interactive_ui"
    result["results"][0]["data"]["interactive_ui"] = {"action": action}
    compact = {"ok": True}
    reply = interactive_tool_result(_context(), result, compact)
    if action == "focus":
        assert isinstance(reply, ToolResult)
        assert reply.reply_required is False
    else:
        assert reply is compact
