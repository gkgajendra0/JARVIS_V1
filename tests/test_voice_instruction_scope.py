"""Base instructions carry tool guidance only for tools the session exposes."""

from jarvis.voice.agent import (
    INSTRUCTIONS,
    TOOL_SCOPED_PARAGRAPHS,
    without_absent_tool_guidance,
)
from jarvis.voice.desktop_tool import DESKTOP_INSTRUCTIONS
from jarvis.voice.interactive_ui import INTERACTIVE_UI_INSTRUCTIONS
from jarvis.voice.operator_tools import OPERATOR_INSTRUCTIONS

FULL = (
    f"{INSTRUCTIONS}\n\n{DESKTOP_INSTRUCTIONS}\n\n{INTERACTIVE_UI_INSTRUCTIONS}"
    f"\n\n{OPERATOR_INSTRUCTIONS}"
)
EVERY_TOOL = set().union(*(tools for _, tools in TOOL_SCOPED_PARAGRAPHS))
# The 22 Dec voice-lab session.
LAB = {
    "enter_standby",
    "forget_saved_history",
    "personal_context_catalog",
    "prepare_project_turn",
    "read_personal_context",
    "recall",
}
ALWAYS = (
    "Language matching is mandatory",
    "Use only capabilities and tools actually provided",
    "Owner input is not an execution fallback",
    "Implicit memory handling must remain invisible",
    "A successful memory-tool result is the only basis",
    "Let canonical Authority decide",
    "For diagnosis, distinguish evidence from inference",
)


def _openings(text):
    return [paragraph.lstrip() for paragraph in text.split("\n\n")]


def test_every_scoped_prefix_names_exactly_one_paragraph():
    openings = _openings(FULL)
    for prefix, tools in TOOL_SCOPED_PARAGRAPHS:
        assert tools
        assert sum(opening.startswith(prefix) for opening in openings) == 1, prefix


def test_session_with_every_tool_keeps_the_full_text():
    assert without_absent_tool_guidance(FULL, EVERY_TOOL) == FULL


def test_lab_session_drops_absent_tool_guidance_and_keeps_general_rules():
    text = without_absent_tool_guidance(FULL, LAB)
    assert len(text) < len(FULL) / 2
    assert "When `enter_standby` is available" in text
    # Two kept rules name other tools only to forbid misuse: the standby rule
    # (PC power is not standby) and the owner-input rule (not an execution
    # fallback).
    kept_rules = ("Never use `enter_standby`", "Owner input is not an execution")
    others = "\n\n".join(p for p in _openings(text) if not p.startswith(kept_rules))
    for absent in (
        "`search_web`",
        "use_computer",
        "operate_app",
        "vision",
        "acquisition",
    ):
        assert absent not in others, absent
    for rule in ALWAYS:
        assert rule in text


def test_general_rules_survive_an_empty_tool_list():
    text = without_absent_tool_guidance(FULL, set())
    for rule in ALWAYS:
        assert rule in text
    assert "enter_standby" not in text


def test_agent_prunes_only_when_tools_are_given():
    from jarvis.voice.agent import JarvisVoiceAgent

    assert "`search_web`" in JarvisVoiceAgent().instructions
    assert "`search_web`" not in JarvisVoiceAgent(tools=[]).instructions
