"""The operator takes over a failed quick app command, and remembers the name."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from tests import test_windows_practical_commands as practical

from jarvis.capabilities.models import CapabilityStatus
from jarvis.hands.app_catalog import InstalledApp, WindowsAppsFolderCatalog
from jarvis.hands.entities import AppEntityResolver, EntityResolutionError
from jarvis.operator import lessons as lessons_module
from jarvis.operator.brain import BrainReply
from jarvis.operator.handoff import STARTED, UNGROUNDED, Handoff, handoff_for
from jarvis.operator.lessons import LessonStore
from jarvis.operator.steps import GovernedSteps
from jarvis.operator.task import OperatorTask

GAME = InstalledApp("Rocket League", "epic.rocket")
STEAM = InstalledApp("Steam", "steam")


class Catalog:
    def entries(self):
        return (GAME, STEAM)

    def resolve(self, query):
        return WindowsAppsFolderCatalog._resolve_in(self.entries(), query)


class Runtime:
    """The governed runtime: records what ran, answers from ``replies``."""

    def __init__(self, **replies):
        self.ran: list[tuple[str, str]] = []
        self.replies = replies

    def execute_operation(self, *, operation, parameters, **_):
        self.ran.append((operation, parameters["app"]))
        return self.replies.get(
            operation,
            SimpleNamespace(
                ok=True,
                status=CapabilityStatus.SUCCEEDED,
                reason=None,
                data={"verification_passed": True},
            ),
        )


class Desktop:
    def __init__(self, **_):
        self.context = SimpleNamespace(
            current=lambda: None,
            recently_opened=lambda: None,
            note_opened=lambda *_: None,
        )

    async def run(self, **_):
        return {"ok": True, "windows": [{"app": "RL", "title": "Rocket League"}]}


class Brain:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def ask(self, _system, text, _image):
        self.prompts.append(text)
        action = self.replies.pop(0) if self.replies else {"action": "fail"}
        return BrainReply(json.dumps({"actions": [action]}), 1, 1, 0.0, 0.001)


@pytest.fixture
def store(tmp_path):
    kept = LessonStore(tmp_path / "lessons.json")
    lessons_module.configure_lessons(kept)
    yield kept
    lessons_module.configure_lessons(None)


@pytest.fixture(autouse=True)
def leased(monkeypatch):
    monkeypatch.setattr(
        "jarvis.operator.steps.LeaseAwareCapabilityRuntime",
        lambda runtime, _active: runtime,
    )


async def run(runtime, brain, goal, handoff=None, answer=None):
    said = []
    steps = GovernedSteps(
        runtime,
        goal,
        resolver_factory=lambda: AppEntityResolver(Catalog()),
        desktop_factory=Desktop,
    )

    async def announce(text):
        said.append(text)
        if answer is not None and task.waiting_for_answer():
            task.answer(answer)

    task = OperatorTask(
        goal,
        brain,
        steps,
        announce=announce,
        handoff=handoff,
        answer_wait_seconds=0.05,
    )
    report = await asyncio.wait_for(task.run(), 5)
    return report, said


CLOSE = Handoff("close_app", "close car football", "car football")
CLOSE_GAME = {"action": "close_app", "app": "Rocket League", "called": "car football"}


@pytest.mark.asyncio
async def test_a_nickname_is_closed_after_a_yes_then_works_without_the_operator(store):
    runtime, brain = Runtime(), Brain(CLOSE_GAME)
    report, said = await run(runtime, brain, CLOSE.said, CLOSE, answer="yes")

    assert report.state == "done"
    assert said == ["Should I close Rocket League?", "Rocket League is closed."]
    assert runtime.ran == [("close_app", "Rocket League")]
    assert "INSTALLED APPS: Rocket League; Steam" in brain.prompts[0]

    # Next time the quick command knows it, also after a restart.
    lessons_module.configure_lessons(LessonStore(store._path))
    found = AppEntityResolver(Catalog()).resolve(
        "car football", latest_user_text="close car football"
    )
    assert found.app_id == GAME.app_id


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["no", None])
async def test_without_a_yes_nothing_is_closed_or_learned(store, answer):
    runtime = Runtime()
    report, _ = await run(runtime, Brain(CLOSE_GAME), CLOSE.said, CLOSE, answer=answer)
    assert report.state == "stopped"
    assert runtime.ran == []
    assert store.matching(CLOSE.said) == []


@pytest.mark.asyncio
async def test_a_clearly_named_app_is_closed_without_asking(store):
    runtime = Runtime()
    handoff = Handoff("close_app", "close Rocket League", "Rocket League")
    _, said = await run(
        runtime,
        Brain({"action": "close_app", "app": "Rocket League"}),
        handoff.said,
        handoff,
    )
    assert said == ["Rocket League is closed."]
    assert store.matching(handoff.said) == []  # nothing new to learn


@pytest.mark.asyncio
async def test_closing_never_opens_and_other_goals_always_ask(store):
    runtime = Runtime()
    await run(
        runtime,
        Brain({"action": "open_app", "app": "Steam"}),
        CLOSE.said,
        CLOSE,
    )
    assert runtime.ran == []
    _, said = await run(
        runtime,
        Brain({"action": "close_app", "app": "Steam"}),
        "play something on Steam",
        answer="no",
    )
    assert said[0] == "Should I close Steam?"
    assert runtime.ran == []


@pytest.mark.asyncio
async def test_opening_teaches_a_hint_but_closing_still_asks(store):
    opened = SimpleNamespace(
        ok=True,
        status=CapabilityStatus.SUCCEEDED,
        reason=None,
        data={"app": {"display_name": "Rocket League", "app_id": GAME.app_id}},
    )
    goal = "let's play car football\n(JARVIS understood this as: open pool game)"
    report, _ = await run(
        Runtime(open_app=opened),
        Brain(
            {"action": "open_app", "app": "Rocket League", "called": "car football"},
            {"action": "done", "summary": "Open.", "evidence": "Rocket League"},
        ),
        goal,
    )
    assert report.state == "done"
    assert [x.confirmed for x in store.matching(goal)] == [False]
    with pytest.raises(EntityResolutionError):
        AppEntityResolver(Catalog()).resolve(
            "car football", latest_user_text="close car football"
        )
    brain = Brain(CLOSE_GAME)
    _, said = await run(Runtime(), brain, CLOSE.said, CLOSE, answer="yes")
    assert "LEARNED EARLIER" in brain.prompts[0]
    assert said[0] == "Should I close Rocket League?"


@pytest.mark.asyncio
async def test_a_name_the_owner_did_not_say_is_not_learned(store):
    action = {"action": "maximize", "app": "Steam", "called": "game shop"}
    await run(Runtime(), Brain(action), "make it big", Handoff("maximize_window", "x"))
    assert store.matching("game shop") == []


@pytest.mark.asyncio
async def test_still_open_is_reported_and_not_called_done(store):
    stuck = SimpleNamespace(
        ok=False,
        status=CapabilityStatus.FAILED,
        reason="x",
        data={"closed": False, "verification_passed": False},
    )
    handoff = Handoff("close_app", "close Steam", "Steam")
    brain = Brain(
        {"action": "close_app", "app": "Steam"},
        {"action": "fail", "reason": "Steam is still open."},
    )
    report, said = await run(Runtime(close_app=stuck), brain, handoff.said, handoff)
    assert report.state == "failed"
    assert said == ["Steam is still open."]
    assert "may be asking to save" in brain.prompts[1]


# --- what may be handed over ---------------------------------------------------


MISSING = {
    "status": "unavailable",
    "reason": "no visible window matched application: X",
}


def hand(status, *tried, ran=(), operation="close_app", **extra):
    return handoff_for(
        {"ok": False, "status": status, "results": list(tried), **extra},
        ran,
        operation=operation,
        app="fifa",
        said="close FIFA",
    )


def test_only_not_found_is_handed_over():
    assert hand("failed", MISSING).name == "fifa"
    assert hand("clarification_required", reason=UNGROUNDED)
    for status in CapabilityStatus:
        if status is not CapabilityStatus.UNAVAILABLE:
            assert hand("failed", MISSING, {"status": status.value}) is None
    started = {"status": "unavailable", "reason": f"X {STARTED} appeared yet"}
    assert hand("failed", started, operation="open_app") is None
    assert hand("failed", MISSING, ran=[object()]) is None
    assert hand("failed") is None
    assert hand("denied", MISSING) is None
    assert hand("failed", MISSING, planning_failure="timeout") is None
    assert hand("clarification_required", reason="other") is None
    assert hand("failed", MISSING, operation="send_message") is None


def test_the_started_text_is_the_one_the_executor_uses():
    import inspect

    from jarvis.capabilities.windows_native import CatalogAppLifecycleBackend

    source = inspect.getsource(CatalogAppLifecycleBackend._wait_running)
    assert STARTED in source


# --- the lessons file ----------------------------------------------------------


def test_a_guess_never_replaces_a_yes_and_a_lesson_can_be_forgotten(tmp_path):
    path = tmp_path / "lessons.json"
    store = LessonStore(path)
    assert store.learn("Fifa", app_id="a", display_name="A", confirmed=True)
    assert not store.learn("fifa", app_id="b", display_name="B", confirmed=False)
    assert LessonStore(path).matching("close fifa")[0].app_id == "a"
    assert LessonStore(path).matching("fifaworld") == []
    assert store.forget("FIFA")
    assert LessonStore(path).matching("close fifa") == []


@pytest.mark.parametrize("name", ["it", "the game", "my app", "26", "a b c d e", "x"])
def test_words_that_name_nothing_are_never_learned(tmp_path, name):
    store = LessonStore(tmp_path / "x.json")
    assert not store.learn(name, app_id="a", display_name="A", confirmed=True)


def test_a_broken_file_means_no_lessons(tmp_path):
    path = tmp_path / "x.json"
    path.write_text('{"lessons": [3]}', encoding="utf-8")
    assert LessonStore(path).matching("fifa") == []


def test_a_lesson_never_redirects_another_app(store):
    store.learn(
        "car football", app_id=GAME.app_id, display_name="Rocket League", confirmed=True
    )
    with pytest.raises(EntityResolutionError):
        AppEntityResolver(Catalog()).resolve(
            "Steam", latest_user_text="close car football"
        )
    store.learn("shop", app_id="gone", display_name="Gone", confirmed=True)
    with pytest.raises(EntityResolutionError):
        AppEntityResolver(Catalog()).resolve("shop", latest_user_text="close shop")


# --- the whole voice path -------------------------------------------------------


world = practical.world


class Service:
    def __init__(self, busy=False):
        self.goals = []
        self._busy = busy

    def busy(self):
        return self._busy

    def start(self, goal, *, handoff=None):
        self.goals.append((goal, handoff))
        return {"ok": True, "status": "started"}


@pytest.fixture
def service():
    from jarvis.operator.service import configure_operator

    fake = Service()
    configure_operator(fake)
    yield fake
    configure_operator(None)


@pytest.mark.asyncio
async def test_a_spoken_close_that_finds_no_window_goes_to_the_operator(world, service):
    from jarvis.capabilities.windows_native import NativeWindowsError

    def missing(app):
        raise NativeWindowsError(
            f"no visible window matched application: {app.display_name}"
        )

    world.lifecycle.close = missing
    result = await world.say("close notepad")

    assert result["status"] == "handed_to_operator"
    assert result["ok"] is False
    assert "NOT done yet" in result["guidance"]
    assert service.goals == [
        ("close notepad", Handoff("close_app", "close notepad", "notepad"))
    ]


@pytest.mark.asyncio
async def test_an_unknown_nickname_goes_to_the_operator(world, service, monkeypatch):
    # The real planner path is the one that asks back; here it is its result.
    async def asks(**_):
        return {
            "ok": False,
            "status": "clarification_required",
            "clarification_question": "Which app or item do you mean?",
            "reason": UNGROUNDED + " to one installed app identity",
        }

    monkeypatch.setattr(
        "jarvis.voice.hands_goal_tools.GenericGroundedVoiceHandsOrchestrator"
        ".execute_goal",
        lambda self, **kwargs: asks(**kwargs),
    )
    assert (await world.say("close doodle pad"))["status"] == "handed_to_operator"
    assert service.goals[0][1].name == "doodle pad"


@pytest.mark.asyncio
async def test_success_and_a_refusal_are_not_handed_over(world, service):
    assert (await world.say("close notepad"))["status"] == "succeeded"

    from jarvis.capabilities.authority_bridge import CapabilityAuthorizationError

    def refused(_prepared):
        raise CapabilityAuthorizationError("the owner said no")

    world.authority.authorize = refused
    assert (await world.say("close paint"))["status"] != "handed_to_operator"
    assert service.goals == []


@pytest.mark.asyncio
async def test_a_busy_operator_is_not_given_a_second_job(world, service):
    from jarvis.capabilities.windows_native import NativeWindowsError

    def missing(app):
        raise NativeWindowsError("no visible window")

    world.lifecycle.close = missing
    service._busy = True
    assert (await world.say("close notepad"))["status"] == "failed"
    assert service.goals == []
