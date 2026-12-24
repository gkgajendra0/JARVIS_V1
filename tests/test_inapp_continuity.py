"""In-app requests keep working across a conversation restart and a slow planner.

Owner PC, 24 Dec 2026: "Chrome खोलो" took 10.6 s in the planner; the owner
spoke meanwhile, the conversation restarted, and JARVIS forgot that Chrome
had just been opened. "Select the first profile" and "add a new tab" then
waited 11 s each for a slow planner (Gemini 503) and ended with "Nothing was
changed". Fictional apps.
"""

from types import SimpleNamespace

from test_hands_goal_tools import runtime

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.voice.desktop_tool import DesktopContext, DesktopSession
from jarvis.voice.hands_goal_tools import HandsGoalAgentTools


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _session(rt, clock):
    import asyncio

    return DesktopSession(
        runtime=rt,
        conversation=None,
        execution_lock=asyncio.Lock(),
        turn_for_activity=lambda *_: None,
        app_resolver_factory=lambda: None,
        clock=clock,
    )


def test_an_opened_app_survives_a_conversation_restart():
    rt = runtime()
    clock = Clock()
    first = _session(rt, clock)
    first.context.note_opened("Google Chrome", "app.chrome")
    restarted = _session(rt, clock)  # new conversation, same JARVIS runtime
    assert restarted.context.recently_opened() == ("Google Chrome", "app.chrome")
    clock.now += 500  # the hint still expires
    assert _session(rt, clock).context.recently_opened() is None


def test_a_closed_app_is_forgotten_everywhere():
    rt = runtime()
    clock = Clock()
    first = _session(rt, clock)
    first.context.note_opened("Google Chrome", "app.chrome")
    first.context.note_closed("app.chrome")
    assert _session(rt, clock).context.recently_opened() is None


def test_another_runtime_shares_nothing():
    clock = Clock()
    _session(runtime(), clock).context.note_opened("Google Chrome", "app.chrome")
    assert _session(runtime(), clock).context.recently_opened() is None


def _tools(context):
    conversation = ConversationSession(session_id="inapp")
    conversation.start()
    turn = conversation.accept_turn(ConversationRole.USER, "Naya tab add karo.")
    tools = HandsGoalAgentTools(runtime(), conversation)
    tools._desktop = SimpleNamespace(context=context)
    return tools, turn


def test_planner_failure_with_an_app_in_use_continues_with_desktop_control():
    context = DesktopContext(clock=Clock())
    context.note_opened("Google Chrome", "app.chrome")
    tools, turn = _tools(context)
    result = tools._operate_app_after_planner_failure(turn, "timeout")
    assert result["status"] == "use_operate_app"
    assert result["execution_outcome"] == "not_started"
    assert result["completion_mode"] == "planner_fallback_to_operate_app"


def test_planner_failure_with_no_app_in_use_still_reports_the_failure():
    tools, turn = _tools(DesktopContext(clock=Clock()))
    assert tools._operate_app_after_planner_failure(turn, "timeout") is None


def test_without_a_desktop_engine_nothing_changes():
    tools, turn = _tools(DesktopContext(clock=Clock()))
    tools._desktop = None
    assert tools._operate_app_after_planner_failure(turn, "timeout") is None


def test_the_fallback_is_still_counted_as_a_planner_problem(tmp_path):
    from jarvis.improvement.signals import ImprovementSignals
    from jarvis.incidents import IncidentService, SqliteIncidentStore

    store = SqliteIncidentStore(tmp_path / "i.sqlite3")
    ImprovementSignals(IncidentService(store)).observe_hands_result(
        {
            "status": "use_operate_app",
            "completion_mode": "planner_fallback_to_operate_app",
        }
    )
    (incident,) = store.list_recent(limit=5)
    store.close()
    assert incident.title == "hands: planner failed, desktop fallback"
