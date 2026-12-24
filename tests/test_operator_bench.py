"""Operator bench: loops, safety gate, cost and parsing, with a fake desktop."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jarvis.computer.desktop_engine import (
    EngineActResult,
    EngineElement,
    EngineObservation,
    EngineSearch,
    EngineWindow,
)

_PATH = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "operator_bench"
    / "operator_bench.py"
)
_SPEC = importlib.util.spec_from_file_location("operator_bench", _PATH)
bench = importlib.util.module_from_spec(_SPEC)
sys.modules["operator_bench"] = bench
_SPEC.loader.exec_module(bench)


class FakeEngine:
    def __init__(self, elements=()):
        self.window = EngineWindow("w1", "Notes - Editor", "Editor", "a1", 10, True)
        self.elements = tuple(elements)
        self.acts: list[dict] = []

    def windows(self):
        return (self.window, EngineWindow("w2", "Inbox", "Mail", "a2", 11, False))

    def observe(self, ref):
        return EngineObservation(self.window, self.elements, "s1", True)

    def find(self, ref, query, *, limit):
        name = (
            query.get("name_contains") or query.get("text_contains") or ""
        ).casefold()
        role = query.get("role")
        hits = tuple(
            e
            for e in self.elements
            if name in e.name.casefold() and (not role or e.role == role)
        )
        return EngineSearch(hits, len(hits), True)

    def act(self, window_ref, action, *, request_id):
        self.acts.append(dict(action))
        return EngineActResult(True, {})

    def screenshot(self):  # pragma: no cover - not used without --screenshot
        raise AssertionError


class FakeCatalog:
    def __init__(self):
        self.launched = []

    def resolve(self, name):
        class App:
            display_name = name

        return App()

    def launch(self, app):
        self.launched.append(app.display_name)


class ScriptedBrain:
    name, model, free = "fake", "claude-sonnet-5-5", False

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def ask(self, system, text, image):
        self.prompts.append((system, text))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return bench.BrainReply(json.dumps(reply), 1000, 100, 0.01)


ELEMENTS = (
    EngineElement("r1", "textbox", "Search"),
    EngineElement("r2", "button", "Send"),
    EngineElement("r3", "button", "Settings"),
    EngineElement("r4", "listitem", "First note"),
)


def _desktop(answers=()):
    engine = FakeEngine(ELEMENTS)
    asked = []
    queue = list(answers)

    def confirm(question):
        asked.append(question)
        return queue.pop(0) if queue else False

    desktop = bench.Desktop(engine, FakeCatalog(), confirm, settle=0)
    return desktop, engine, asked


def test_step_mode_runs_actions_until_done_and_counts_cost():
    desktop, engine, _ = _desktop()
    brain = ScriptedBrain(
        [
            {"thought": "open", "actions": [{"action": "open_app", "app": "Editor"}]},
            {
                "actions": [
                    {"action": "click", "ref": "r1"},
                    {"action": "type", "text": "hello"},
                    {"action": "done", "summary": "typed"},
                ]
            },
        ]
    )
    result = bench.Operator(brain, desktop, log=lambda *_: None).run(
        "t", "type hello", "step"
    )
    assert result.finished and not result.gave_up
    assert result.brain_calls == 2 and result.steps == 4
    assert desktop.catalog.launched == ["Editor"]
    assert engine.acts == [
        {"type": "click", "ref": "r1"},
        {"type": "type", "text": "hello"},
    ]
    # 2000 input and 200 output tokens at Sonnet 5.5 prices.
    assert result.cost_usd == pytest.approx((2000 * 2 + 200 * 10) / 1_000_000)
    # The brain saw the controls and the open windows, never more than asked.
    assert '"ref": "r1"' in brain.prompts[1][1] and "Inbox" in brain.prompts[1][1]


def test_enter_and_send_need_the_owner_and_no_stops_the_task():
    desktop, engine, asked = _desktop(answers=[False])
    brain = ScriptedBrain([{"actions": [{"action": "press_keys", "keys": "ENTER"}]}])
    result = bench.Operator(brain, desktop, log=lambda *_: None).run(
        "t", "send", "step"
    )
    assert asked and "ENTER" in asked[0]
    assert result.gave_up and engine.acts == []

    desktop, engine, asked = _desktop(answers=[True])
    brain = ScriptedBrain(
        [
            {
                "actions": [
                    {"action": "click", "ref": "r2"},
                    {"action": "done", "summary": "sent"},
                ]
            }
        ]
    )
    result = bench.Operator(brain, desktop, log=lambda *_: None).run(
        "t", "send", "step"
    )
    assert "Send" in asked[0] and result.finished
    assert engine.acts == [{"type": "click", "ref": "r2"}]


def test_blocked_controls_are_refused_without_asking():
    desktop, engine, asked = _desktop(answers=[True])
    brain = ScriptedBrain([{"actions": [{"action": "click", "ref": "r3"}]}])
    result = bench.Operator(brain, desktop, log=lambda *_: None).run("t", "x", "step")
    assert result.gave_up and "refused" in result.final
    assert asked == [] and engine.acts == []


def test_plan_mode_grounds_named_controls_locally_with_one_call():
    desktop, engine, _ = _desktop()
    brain = ScriptedBrain(
        [
            {
                "actions": [
                    {
                        "action": "click",
                        "target": {"name": "search", "role": "textbox"},
                    },
                    {"action": "type", "text": "notes"},
                    {"action": "click", "target": {"name": "first note"}},
                    {"action": "done", "summary": "opened"},
                ]
            }
        ]
    )
    result = bench.Operator(brain, desktop, log=lambda *_: None).run(
        "t", "open note", "plan"
    )
    assert result.finished and result.brain_calls == 1
    assert engine.acts[0] == {"type": "click", "ref": "r1"}
    assert engine.acts[2] == {"type": "click", "ref": "r4"}
    # The plan prompt carries windows only, not the controls.
    assert "CONTROLS" not in brain.prompts[0][1]


def test_plan_mode_replans_with_the_screen_when_a_control_is_missing():
    desktop, _, _ = _desktop()
    brain = ScriptedBrain(
        [
            {"actions": [{"action": "click", "target": {"name": "Compose"}}]},
            {
                "actions": [
                    {"action": "click", "ref": "r4"},
                    {"action": "done", "summary": "ok"},
                ]
            },
        ]
    )
    result = bench.Operator(brain, desktop, log=lambda *_: None).run("t", "x", "plan")
    assert result.finished and result.brain_calls == 2
    assert (
        "could not be done" in brain.prompts[1][1]
        and '"ref": "r4"' in brain.prompts[1][1]
    )


def test_brain_outage_gives_up_after_three_errors():
    desktop, _, _ = _desktop()
    brain = ScriptedBrain([bench.BrainError("503 high demand")] * 3)
    result = bench.Operator(brain, desktop, log=lambda *_: None).run("t", "x", "step")
    assert result.gave_up and result.final == "brain unavailable"
    assert len(result.errors) == 3 and result.brain_calls == 0


def test_parse_reply_tolerates_fences_and_rejects_unknown_actions():
    assert bench.parse_reply('```json\n{"action":"done"}\n```') == {"action": "done"}
    assert bench.parse_reply('Sure: {"actions":[]} ok') == {"actions": []}
    assert bench.reply_actions({"action": "wait", "seconds": 1}) == [
        {"action": "wait", "seconds": 1}
    ]
    with pytest.raises(ValueError):
        bench.reply_actions({"actions": [{"action": "format_disk"}]})
    with pytest.raises(ValueError):
        bench.parse_reply("no json here")


def test_cost_rules():
    before = datetime(2026, 12, 24, tzinfo=UTC)
    after = datetime(2027, 1, 2, tzinfo=UTC)
    m = 1_000_000
    assert bench.cost_usd(
        "gemini-3.8-flash", m, m, free=False, now=before
    ) == pytest.approx(4.5)
    assert bench.cost_usd(
        "gemini-3.8-flash", m, m, free=False, now=after
    ) == pytest.approx(9.0)
    assert bench.cost_usd("gemini-3.8-flash", m, m, free=True) == 0.0
    assert bench.cost_usd(
        "claude-haiku-5-5", m, m, free=False, calls=100
    ) == pytest.approx(0.6)
    assert bench.cost_usd(
        "claude-haiku-5-5", 200_000, 0, free=False, calls=1
    ) == pytest.approx(0.1)


def test_tasks_with_placeholders_need_vars_and_hold_no_real_names():
    tasks = bench.load_tasks(bench.DEFAULT_TASKS, {})
    by_id = {t["id"]: t for t in tasks}
    assert "skip" in by_id["whatsapp_send"] and "skip" not in by_id["chrome_new_tab"]
    filled = bench.load_tasks(
        bench.DEFAULT_TASKS, {"contact": "Test Person", "message": "hi", "song": "x"}
    )
    assert all("skip" not in t for t in filled)
    assert "Test Person" in {t["id"]: t for t in filled}["whatsapp_send"]["goal"]


def test_summary_reports_success_time_and_monthly_cost():
    rows = [
        {
            "brain": "claude-haiku",
            "mode": "step",
            "success": True,
            "seconds": 10.0,
            "brain_calls": 4,
            "cost_usd": 0.01,
        },
        {
            "brain": "claude-haiku",
            "mode": "step",
            "success": False,
            "seconds": 20.0,
            "brain_calls": 6,
            "cost_usd": 0.03,
        },
    ]
    text = bench.summarize(rows)
    assert "1/2" in text and "15.0" in text and "$0.0200" in text and "$12.00" in text


def test_claude_brain_sends_the_documented_request(monkeypatch):
    sent = {}

    class Response:
        status_code = 200

        def json(self):
            return {
                "content": [{"type": "text", "text": '{"action":"done"}'}],
                "usage": {"input_tokens": 50, "output_tokens": 5},
            }

    class Client:
        def post(self, url, json, headers):
            sent.update(url=url, body=json, headers=headers)
            return Response()

    brain = bench.ClaudeBrain("claude-haiku", "claude-haiku-5-5", "k", client=Client())
    reply = brain.ask("sys", "hello", ("image/png", b"\x89PNG"))
    assert reply.input_tokens == 50 and reply.output_tokens == 5
    assert (
        sent["body"]["model"] == "claude-haiku-5-5" and sent["body"]["system"] == "sys"
    )
    assert sent["headers"]["x-api-key"] == "k"
    assert (
        sent["body"]["messages"][0]["content"][1]["source"]["media_type"] == "image/png"
    )


def test_build_brain_names_the_missing_key():
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        bench.build_brain("claude-haiku", env={})
    with pytest.raises(SystemExit, match="paid Gemini key"):
        bench.build_brain("gemini-flash", env={})


def test_model_override_replaces_the_default_model():
    brain = bench.build_brain(
        "claude-haiku", env={"ANTHROPIC_API_KEY": "k"}, model="claude-sonnet-5-5"
    )
    assert brain.model == "claude-sonnet-5-5"
    assert bench.build_brain("claude-haiku", env={"ANTHROPIC_API_KEY": "k"}).model == (
        "claude-haiku-5-5"
    )


def test_tab_chords_are_allowed_and_dangerous_ones_still_refused():
    desktop, engine, asked = _desktop()
    for keys in ("CTRL+T", "Control+Tab"):
        assert desktop.act({"action": "press_keys", "keys": keys}).ok
    assert [a["keys"] for a in engine.acts] == [["CTRL", "T"], ["CTRL", "TAB"]]
    assert asked == []
    # CTRL+W can close unsaved work: the owner is asked first.
    assert not desktop.act({"action": "press_keys", "keys": "ctrl+w"}).ok
    assert asked and "CTRL+W" in asked[0]
    assert not desktop.act({"action": "press_keys", "keys": "ALT+F4"}).ok


def test_screen_check_decides_success_without_asking_the_owner():
    desktop, _, _ = _desktop()
    asked = []
    task = {"check": {"app": "editor", "title": ["notes"], "text": ["first note"]}}
    result = bench.RunResult("t", "b", "m", "step", finished=True)
    bench.judge(result, task, desktop, ask=lambda q: asked.append(q) or "y")
    assert result.success and result.checked_by == "screen" and asked == []

    result = bench.RunResult("t", "b", "m", "plan", finished=True)
    bench.judge(
        result, {"check": {"text": ["Operator line"]}}, desktop, ask=lambda q: "y"
    )
    assert result.success is False and "lacks" in result.check_note
    # A brain that said done when the screen disagrees counts as "false done".
    row = {
        "brain": "b",
        "mode": "plan",
        "success": False,
        "finished": True,
        "seconds": 1.0,
        "brain_calls": 1,
        "cost_usd": 0.0,
    }
    assert bench.summarize([row]).splitlines()[1].split()[4] == "1"


def test_tasks_without_a_check_ask_the_owner_and_text_none_works():
    desktop, _, _ = _desktop()
    result = bench.RunResult("t", "b", "m", "step")
    bench.judge(result, {}, desktop, ask=lambda q: "n")
    assert result.success is False and result.checked_by == "owner"
    ok, note = bench.verify(desktop, {"text_none": ["first note"]})
    assert not ok and "still shows" in note
    ok, _ = bench.verify(desktop, {"text_any": ["nothing", "search"]})
    assert ok


def test_tasks_without_a_reliable_screen_check_are_owner_judged():
    tasks = bench.load_tasks(
        bench.DEFAULT_TASKS, {"contact": "Test Person", "message": "hi", "song": "x"}
    )
    unchecked = {t["id"] for t in tasks if not t.get("check")}
    # WhatsApp shows no text to the accessibility tree: the owner judges it.
    assert unchecked == {"whatsapp_send", "whatsapp_type", "chrome_close_tab"}
    by_id = {t["id"]: t for t in tasks}
    assert by_id["youtube_search"]["check"]["text"] == ["x"]


def test_keys_never_go_into_the_terminal_running_the_test():
    desktop, engine, _ = _desktop()
    engine.window = EngineWindow(
        "w9", "Windows PowerShell", "WindowsTerminal", "a9", 3, True
    )
    out = desktop.act({"action": "type", "text": "weather"})
    assert not out.ok and "WindowsTerminal" in out.note
    assert not desktop.act({"action": "press_keys", "keys": "CTRL+L"}).ok
    assert engine.acts == []


def test_enter_runs_by_itself_where_nothing_can_be_sent():
    engine = FakeEngine(
        (
            EngineElement("r1", "textbox", "Address and search bar"),
            EngineElement("r2", "button", "Back"),
            EngineElement("r3", "button", "Forward"),
            EngineElement("r4", "button", "Reload"),
            EngineElement("r5", "button", "New Tab"),
        )
    )
    asked = []
    desktop = bench.Desktop(engine, FakeCatalog(), lambda q: asked.append(q), settle=0)
    assert desktop.act({"action": "press_keys", "keys": "ENTER"}).ok
    assert asked == [] and engine.acts == [{"type": "keypress", "keys": ["ENTER"]}]


def test_focus_fails_honestly_when_windows_keeps_another_window_in_front():
    engine = FakeEngine(ELEMENTS)
    desktop = bench.Desktop(
        engine, FakeCatalog(), lambda q: True, settle=0, foreground=lambda pid, t: False
    )
    out = desktop.act({"action": "focus_window", "window": "w1"})
    assert not out.ok and "did not come to the front" in out.note
    desktop.foreground = lambda pid, title: (pid, title) == (10, "Notes - Editor")
    assert desktop.act({"action": "focus_window", "window": "w1"}).ok


def test_click_at_maps_the_0_1000_scale_to_screen_pixels():
    clicks = []

    class Engine(FakeEngine):
        def screenshot(self):
            from jarvis.computer.desktop_engine import EngineScreen

            return EngineScreen(2000, 1000, "data:image/png;base64,iVBORw0KGgo=")

        def click_point(self, x, y, *, request_id, mouse="click"):
            clicks.append((x, y))
            return EngineActResult(True, {})

    desktop = bench.Desktop(Engine(ELEMENTS), FakeCatalog(), lambda q: True, settle=0)
    assert not desktop.act(
        {"action": "click_at", "x": 500, "y": 500}
    ).ok  # no picture yet
    _, image = desktop.look(screenshot=True)
    assert image is not None and image[0] == "image/png"
    assert desktop.act({"action": "click_at", "x": 250, "y": 500, "what": "chat"}).ok
    assert clicks == [(500.0, 500.0)]
    assert not desktop.act({"action": "click_at", "x": 1500, "y": 10}).ok


def test_a_crash_inside_a_run_is_recorded_not_raised():
    desktop, engine, _ = _desktop()

    def broken(ref):
        raise RuntimeError("layout changed")

    engine.observe = broken
    brain = ScriptedBrain([])
    result = bench.Operator(brain, desktop, log=lambda *_: None).run("t", "x", "step")
    assert result.gave_up and result.final == "the run crashed"


def test_enter_asks_in_an_app_that_hides_its_controls():
    # WhatsApp shows the accessibility tree almost nothing: a Send button may
    # be on screen unseen, so Enter asks.
    engine = FakeEngine((EngineElement("r1", "button", "Minimize"),))
    asked = []
    desktop = bench.Desktop(engine, FakeCatalog(), lambda q: asked.append(q), settle=0)
    out = desktop.act({"action": "press_keys", "keys": "ENTER"})
    assert asked and not out.ok and engine.acts == []
