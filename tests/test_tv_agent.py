from __future__ import annotations

from jarvis.tv.agent import STUCK_LIMIT, TvAgent
from jarvis.tv.models import (
    ActionType,
    AgentStatus,
    ScreenClass,
    ScreenReading,
    TvAction,
)
from jarvis.tv.remote import resolve_key
from jarvis.vidaa.manual import VidaaManualError


class ListReader:
    def __init__(self, readings, *, repeat=False):
        self._readings = list(readings)
        self._repeat = repeat
        self._last = None
        self.reads = 0

    def read(self, goal, history):
        self.reads += 1
        if self._readings:
            self._last = self._readings.pop(0)
        return self._last


class FuncReader:
    def __init__(self, fn):
        self._fn = fn
        self.reads = 0

    def read(self, goal, history):
        self.reads += 1
        return self._fn(self.reads)


class FakeRemote:
    def __init__(self, *, send_result=True, apps=("Crunchyroll",), send_raises=None):
        self.sent = []
        self.launched = []
        self._send_result = send_result
        self._apps = list(apps)
        self._send_raises = send_raises

    def send_key(self, name):
        if self._send_raises is not None:
            raise self._send_raises
        self.sent.append(resolve_key(name))
        return self._send_result

    def launch_app(self, name):
        if name.casefold() not in {a.casefold() for a in self._apps}:
            raise VidaaManualError(f"not installed: {name}")
        self.launched.append(name)
        return True

    def close(self):
        pass


def reading(
    *,
    screen="Home",
    app="home",
    highlighted="Crunchyroll",
    screen_class=ScreenClass.HOME,
    goal_satisfied=False,
    action=None,
    reason="",
):
    return ScreenReading(
        screen=screen,
        app=app,
        highlighted=highlighted,
        visible=(),
        screen_class=screen_class,
        goal_satisfied=goal_satisfied,
        action=action or TvAction(ActionType.KEY, "down"),
        reason=reason,
    )


def _agent(reader, remote, **kw):
    kw.setdefault("sleep", lambda _s: None)
    return TvAgent(reader, remote, **kw)


def test_reaches_goal_launch_then_select_then_playing():
    readings = [
        reading(action=TvAction(ActionType.LAUNCH_APP, "Crunchyroll")),
        reading(
            app="crunchyroll",
            highlighted="Dragon Ball Z",
            screen_class=ScreenClass.APP_MENU,
            action=TvAction(ActionType.KEY, "ok"),
        ),
        reading(
            app="crunchyroll",
            screen="Playing Dragon Ball Z",
            screen_class=ScreenClass.PLAYBACK,
            goal_satisfied=True,
            action=TvAction(ActionType.DONE),
        ),
    ]
    remote = FakeRemote()
    result = _agent(ListReader(readings), remote).run(
        "play Dragon Ball Z on Crunchyroll"
    )
    assert result.status is AgentStatus.COMPLETED
    assert remote.launched == ["Crunchyroll"]
    assert remote.sent == ["KEY_OK"]


def test_halts_on_signin_without_touching_remote():
    remote = FakeRemote()
    readings = [reading(screen_class=ScreenClass.SIGNIN, screen="Sign in")]
    result = _agent(ListReader(readings, repeat=True), remote).run("play X")
    assert result.status is AgentStatus.HALTED_SENSITIVE
    assert remote.sent == [] and remote.launched == []


def test_halts_on_payment():
    remote = FakeRemote()
    readings = [reading(screen_class=ScreenClass.PAYMENT, screen="Rent Rs 149")]
    result = _agent(ListReader(readings, repeat=True), remote).run("play X")
    assert result.status is AgentStatus.HALTED_SENSITIVE


def test_needs_confirmation_when_no_confirm_callback():
    action = TvAction(
        ActionType.KEY,
        "ok",
        requires_confirmation=True,
        confirmation_reason="rent Rs 149",
    )
    readings = [reading(action=action)]
    remote = FakeRemote()
    result = _agent(ListReader(readings, repeat=True), remote).run("play X")
    assert result.status is AgentStatus.NEEDS_CONFIRMATION
    assert remote.sent == []


def test_confirm_callback_allows_the_action():
    confirm_action = TvAction(
        ActionType.KEY, "ok", requires_confirmation=True, confirmation_reason="rent"
    )
    readings = [
        reading(action=confirm_action),
        reading(goal_satisfied=True, action=TvAction(ActionType.DONE)),
    ]
    remote = FakeRemote()
    result = _agent(ListReader(readings), remote, confirm=lambda _r: True).run("play X")
    assert result.status is AgentStatus.COMPLETED
    assert remote.sent == ["KEY_OK"]


def test_stuck_when_screen_never_changes():
    remote = FakeRemote()
    reader = ListReader([reading()], repeat=True)
    result = _agent(reader, remote, max_steps=20).run("play X")
    assert result.status is AgentStatus.STUCK
    # Stops shortly after the repeat limit, not after all 20 steps.
    assert reader.reads <= STUCK_LIMIT + 2


def test_max_steps_when_always_progressing_but_never_done():
    remote = FakeRemote()
    reader = FuncReader(lambda n: reading(highlighted=f"item-{n}"))
    result = _agent(reader, remote, max_steps=5).run("play X")
    assert result.status is AgentStatus.MAX_STEPS
    assert len(result.steps) == 5


def test_disallowed_key_is_rejected_but_run_survives():
    readings = [
        reading(action=TvAction(ActionType.KEY, "power")),
        reading(goal_satisfied=True, action=TvAction(ActionType.DONE)),
    ]
    remote = FakeRemote()
    result = _agent(ListReader(readings), remote).run("play X")
    assert result.status is AgentStatus.COMPLETED
    assert remote.sent == []
    assert result.steps[0].outcome == "error:rejected"


def test_remote_oserror_ends_run():
    remote = FakeRemote(send_raises=OSError("socket closed"))
    readings = [reading(action=TvAction(ActionType.KEY, "down"))]
    result = _agent(ListReader(readings, repeat=True), remote).run("play X")
    assert result.status is AgentStatus.ERROR


def test_on_step_callback_receives_records():
    seen = []
    readings = [reading(goal_satisfied=True, action=TvAction(ActionType.DONE))]
    _agent(ListReader(readings), FakeRemote(), on_step=seen.append).run("play X")
    assert len(seen) == 1


def test_empty_goal_errors():
    result = _agent(ListReader([]), FakeRemote()).run("   ")
    assert result.status is AgentStatus.ERROR
