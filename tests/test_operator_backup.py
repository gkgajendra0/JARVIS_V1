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
        if answer is not None and task.report.state == "waiting":
            asyncio.get_running_loop().call_soon(task.answer, answer)

    task = OperatorTask(
        goal,
        brain,
        steps,
        announce=announce,
        handoff=handoff,
        answer_wait_seconds=0.05,
        window_wait_seconds=0.02,
    )
    runtime.task = task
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
    assert hand("failed", planning_failure="timeout").name == "fifa"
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


# --- owner PC run, 26 Dec 2026 --------------------------------------------------


def started_then_shown(title="FC26"):
    runtime = Runtime(
        open_app=SimpleNamespace(
            ok=False,
            status=CapabilityStatus.UNAVAILABLE,
            reason=f"Rocket League {STARTED} appeared yet; wait for it",
            data={},
        )
    )
    looks = iter([[], [{"title": title, "pid": 7}]])
    execute = runtime.execute_operation

    def run_operation(*, operation, parameters, **kwargs):
        if operation == "list_windows":
            return SimpleNamespace(
                ok=True, data={"windows": next(looks, [{"title": title, "pid": 7}])}
            )
        return execute(operation=operation, parameters=parameters, **kwargs)

    runtime.execute_operation = run_operation
    return runtime


@pytest.mark.asyncio
async def test_a_slow_game_is_watched_without_asking_the_brain_again(
    store, monkeypatch
):
    monkeypatch.setattr(
        "jarvis.capabilities.windows_native._owned_by",
        lambda app_id, pid, _title: (app_id, pid) == (GAME.app_id, 7),
    )
    brain = Brain(
        {"action": "open_app", "app": "Rocket League"},
        {"action": "done", "summary": "Playing.", "evidence": "Rocket League"},
    )
    report, said = await run(started_then_shown(), brain, "let's play car football")
    assert report.state == "done"
    assert said == ["Rocket League is open."]
    assert report.brain_calls == 2


@pytest.mark.asyncio
async def test_an_open_app_is_no_proof_of_anything_else(store):
    opened = SimpleNamespace(
        ok=True,
        status=CapabilityStatus.SUCCEEDED,
        reason=None,
        data={"app": {"display_name": "Steam", "app_id": "steam"}},
    )
    claim = {"action": "done", "summary": "Sent.", "evidence": "message delivered"}
    brain = Brain({"action": "open_app", "app": "Steam"}, claim, claim, claim)
    report, _ = await run(Runtime(open_app=opened), brain, "message Ravi on Steam")
    assert report.state == "unconfirmed"


@pytest.mark.asyncio
async def test_close_said_while_finishing_is_not_lost_and_not_asked_twice(store):
    opened = SimpleNamespace(
        ok=True,
        status=CapabilityStatus.SUCCEEDED,
        reason=None,
        data={"app": {"display_name": "Rocket League", "app_id": GAME.app_id}},
    )
    runtime = Runtime(open_app=opened)
    done = {"action": "done", "summary": "Open.", "evidence": "Rocket League"}
    brain = Brain(
        {"action": "open_app", "app": "Rocket League"},
        done,
        {"action": "close_app", "app": "Rocket League"},
        done,
    )
    ask = brain.ask

    def speak_during_done(system, text, image):
        reply = ask(system, text, image)
        if len(brain.prompts) == 2:
            runtime.task.steer("Okay, then close Rocket League.")
        return reply

    brain.ask = speak_during_done
    _, said = await run(runtime, brain, "play Rocket League")
    assert runtime.ran == [
        ("open_app", "Rocket League"),
        ("close_app", "Rocket League"),
    ]
    assert said == ["Rocket League is closed."]


@pytest.mark.asyncio
async def test_a_plain_close_given_to_the_operator_is_not_asked_again(store):
    runtime = Runtime()
    close = {"action": "close_app", "app": "Steam"}
    _, said = await run(
        runtime, Brain(close, {"action": "done"}), "Jarvis, close Steam"
    )
    assert runtime.ran == [("close_app", "Steam")]
    assert said == ["Steam is closed."]
    runtime = Runtime()
    _, said = await run(runtime, Brain(close), "don't close Steam", answer="no")
    assert said[0] == "Should I close Steam?"
    assert runtime.ran == []


@pytest.mark.asyncio
async def test_unknown_name_skips_the_slow_planner(world, service):
    # world.planner fails the test if the cloud planner is called.
    result = await world.say("close my number machine")
    assert result["status"] == "handed_to_operator"
    assert service.goals[0][1].name == "number machine"
    assert world.planner.calls == 0


@pytest.mark.parametrize(
    ("text", "operation"),
    [
        ("Maximize Notepad.", "maximize_window"),
        ("Jarvis, minimise notepad please", "minimize_window"),
        ("notepad maximize kar do", "maximize_window"),
        ("restore Notepad", "restore_window"),
    ],
)
def test_window_commands_need_no_planner(text, operation):
    from jarvis.voice.hands_canonical_commands import parse_canonical_command

    command = parse_canonical_command(text)
    assert (command.operation, command.parameters) == (operation, {"app": "notepad"})


def test_not_a_window_command():
    from jarvis.voice.hands_canonical_commands import parse_canonical_command

    for text in ("don't maximize notepad", "maximize it", "maximize"):
        command = parse_canonical_command(text)
        assert command is None or command.kind != "action"


def test_language_hint_is_off_by_default_and_checked(monkeypatch):
    from jarvis.voice.livekit_session import LANGUAGES_ENV, spoken_languages

    monkeypatch.delenv(LANGUAGES_ENV, raising=False)
    assert spoken_languages() == []
    monkeypatch.setenv(LANGUAGES_ENV, "en-IN, hi-IN")
    assert spoken_languages() == ["en-IN", "hi-IN"]
    monkeypatch.setenv(LANGUAGES_ENV, "English please")
    with pytest.raises(ValueError, match=LANGUAGES_ENV):
        spoken_languages()


@pytest.mark.asyncio
async def test_an_opened_app_is_given_time_to_show_its_window(store, monkeypatch):
    # Owner PC, 26 Dec: VODKA was starting, and JARVIS asked what "Vodka" is.
    order = []

    async def open_app(self, name):
        order.append("open")
        return {
            "ok": True,
            "status": "succeeded",
            "app": "Steam",
            "app_id": "steam",
            "note": "app_not_running",
            "opening": ("steam", "Steam"),
        }

    async def shown(self, app_id, display):
        order.append("look")
        return order.count("look") > 1

    async def step(self, args):
        if args["action"] == "activate":
            order.append("front")
        return {"ok": True, "status": "succeeded"}

    monkeypatch.setattr(GovernedSteps, "open_app", open_app)
    monkeypatch.setattr(GovernedSteps, "shown", shown)
    monkeypatch.setattr(GovernedSteps, "step", step)
    brain = Brain({"action": "open_app", "app": "Steam"})
    await run(Runtime(), brain, "start a game in steam")
    assert order[:4] == ["open", "look", "look", "front"]
    assert "app_not_running" not in brain.prompts[1]


UNINSTALL = "'Uninstall' is outside interactive desktop control"


@pytest.mark.asyncio
async def test_a_refused_button_is_named_honestly_and_not_worked_around(
    store, monkeypatch
):
    # Owner PC, 26 Dec: "Uninstall" was refused, then opened with DOWN + ENTER,
    # and the owner was told about "administrator permissions".
    keys = []

    async def step(self, args):
        if args["action"] == "click":
            return {"ok": False, "status": "invalid", "reason": UNINSTALL}
        if args["action"] == "press_keys":
            keys.append(args["keys"])
        return {"ok": True, "status": "succeeded"}

    monkeypatch.setattr(GovernedSteps, "step", step)
    click = {"action": "click", "element": "r1"}
    enter = {"action": "press_keys", "keys": "ENTER"}
    report, _ = await run(Runtime(), Brain(click, enter), "uninstall BlueStacks")
    assert report.state == "failed"
    assert report.summary == (
        "My own safety rule does not let me press Uninstall. Please press it yourself."
    )
    assert keys == []

    # Another goal goes on, but not through that button.
    down = {"action": "press_keys", "keys": "DOWN"}
    brain = Brain(click, down, enter)
    await run(Runtime(), brain, "find BlueStacks")
    assert keys == ["DOWN"]
    assert "not about administrator rights" in brain.prompts[1]
    assert "press_keys: NOT DONE" in brain.prompts[3]


@pytest.mark.asyncio
async def test_a_named_close_is_not_asked_about_after_a_rewording(store):
    # Owner PC, 26 Dec: "close FIFA", reworded by Gemini, was asked about and
    # took 22 s. The service puts goal and rewording on one line.
    from jarvis.operator.service import OperatorService

    store.learn(
        "car football", app_id=GAME.app_id, display_name="Rocket League", confirmed=True
    )
    runtime, said = Runtime(), []
    service = OperatorService(
        runtime=runtime,
        brain_factory=lambda: Brain({"action": "close_app", "app": "Rocket League"}),
        steps_factory=lambda rt, goal: GovernedSteps(
            rt,
            goal,
            resolver_factory=lambda: AppEntityResolver(Catalog()),
            desktop_factory=Desktop,
        ),
    )

    async def speaker(text):
        said.append(text)
        return True

    service.attach_speaker(speaker)
    service.start(
        "close car football\n(JARVIS understood this as: Close Rocket League)"
    )
    await asyncio.sleep(0.3)
    assert runtime.ran == [("close_app", "Rocket League")]
    assert not any("Should I" in text for text in said)
    await service.aclose()


@pytest.mark.asyncio
async def test_what_comes_after_opening_is_recorded_meanwhile(store, monkeypatch):
    # Owner PC, 26 Dec: "... is closed" was spoken 14 s after it had closed.
    from jarvis.operator.service import OperatorService

    async def open_app(self, name):
        return {"ok": True, "status": "succeeded", "app": name, "app_id": GAME.app_id}

    monkeypatch.setattr(GovernedSteps, "open_app", open_app)
    expected = []
    service = OperatorService(
        runtime=Runtime(),
        brain_factory=lambda: Brain(
            {"action": "open_app", "app": "Rocket League"}, {"action": "done"}
        ),
        steps_factory=lambda rt, goal: GovernedSteps(
            rt,
            goal,
            resolver_factory=lambda: AppEntityResolver(Catalog()),
            desktop_factory=Desktop,
        ),
    )
    service.expect_sentences(expected.append)
    service.start("open Rocket League")
    await asyncio.sleep(0.3)
    assert expected == [
        [
            "Rocket League is open.",
            "Should I close Rocket League?",
            "Rocket League is closed.",
        ]
    ]
    await service.aclose()


@pytest.mark.parametrize(
    "name", ["javers", "Jorvesh", "javes", "Jeeves", "Javed", "Jarvis", "llaves"]
)
def test_a_misheard_name_does_not_hide_the_command(name):
    from jarvis.voice.hands_canonical_commands import parse_canonical_command

    for text in (
        f"{name} close FIFA",
        f"Okay {name}, close FIFA.",
        f"close FIFA {name}",
    ):
        command = parse_canonical_command(text)
        assert command is not None, text
        assert (command.operation, command.parameters) == ("close_app", {"app": "fifa"})


def test_other_words_are_not_the_name():
    from jarvis.voice.hands_canonical_commands import (
        incomplete_request_question,
        parse_canonical_command,
        sounds_like_wake_name,
    )

    for word in ("java", "job", "jobs", "javascript", "jab", "jawab", "jabra"):
        assert not sounds_like_wake_name(word)
    # A person's name stays: it can be the answer to "Who?" or something to open.
    assert incomplete_request_question("Javed") is None
    assert parse_canonical_command("open Javed").parameters == {"app": "javed"}
    # "Don't" is never lost behind the name.
    refused = parse_canonical_command("javers don't close FIFA")
    assert refused is None or refused.operation != "close_app"


@pytest.mark.asyncio
async def test_a_misheard_name_does_not_cause_a_question(store):
    store.learn(
        "car football", app_id=GAME.app_id, display_name="Rocket League", confirmed=True
    )
    runtime = Runtime()
    _, said = await run(runtime, Brain(CLOSE_GAME), "javers close car football")
    assert runtime.ran == [("close_app", "Rocket League")]
    assert not any("Should I" in text for text in said)
