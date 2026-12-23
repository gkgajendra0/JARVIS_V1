"""Engineering and capability-acquisition tools are opt-in for voice sessions.

Owner PC, 23 Dec 2026: no engineering change or acquisition had ever been
started, yet those 11 tools went with every voice turn.
"""

from jarvis.voice import work_tools
from jarvis.voice.work_tools import WorkAgentTools

ENGINEERING = {
    "start_capability_acquisition",
    "activate_acquired_capability",
    "disable_acquired_capability",
    "start_engineering_change",
    "propose_change_architecture",
    "revise_change_architecture",
    "prepare_change_acceptance",
    "prepare_change_promotion",
    "execute_change_promotion",
    "decide_change_gate",
    "get_engineering_change_status",
}


def _names(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(work_tools.ENGINEERING_VOICE_TOOLS_ENV, raising=False)
    else:
        monkeypatch.setenv(work_tools.ENGINEERING_VOICE_TOOLS_ENV, value)
    monkeypatch.setattr(
        "jarvis.machine_config.load_machine_settings", lambda *a, **k: {}
    )
    tools = object.__new__(WorkAgentTools)
    return {
        getattr(tool, "__name__", None) or tool.__func__.__name__
        for tool in WorkAgentTools.tools.fget(tools)
    }


def test_everyday_sessions_have_background_work_only(monkeypatch):
    names = _names(monkeypatch, None)
    assert "start_background_work" in names
    assert "continue_background_work" in names
    assert not names & ENGINEERING
    assert len(names) == 11


def test_owner_can_turn_engineering_tools_back_on(monkeypatch):
    names = _names(monkeypatch, "1")
    assert names >= ENGINEERING
    assert len(names) == 22
