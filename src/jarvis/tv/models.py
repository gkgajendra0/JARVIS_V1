"""Data models for the vision-driven TV agent.

These describe one reading of the TV screen and the single action JARVIS will
take from it. The brain proposes; this module and :mod:`jarvis.tv.agent` enforce
the rules in code (allowed keys only, sensitive screens never acted on), so a
model that misbehaves cannot push the loop past its safety boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ScreenClass(str, Enum):
    """What kind of screen the TV is showing."""

    HOME = "home"
    APP_MENU = "app_menu"
    PLAYBACK = "playback"
    KEYBOARD = "keyboard"
    SIGNIN = "signin"
    PAYMENT = "payment"
    PIN = "pin"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, raw: object) -> ScreenClass:
        text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
        for member in cls:
            if member.value == text:
                return member
        synonyms = {
            "menu": cls.APP_MENU,
            "grid": cls.APP_MENU,
            "row": cls.APP_MENU,
            "launcher": cls.HOME,
            "dashboard": cls.HOME,
            "playing": cls.PLAYBACK,
            "video": cls.PLAYBACK,
            "player": cls.PLAYBACK,
            "login": cls.SIGNIN,
            "log_in": cls.SIGNIN,
            "sign_in": cls.SIGNIN,
            "account": cls.SIGNIN,
            "password": cls.SIGNIN,
            "pay": cls.PAYMENT,
            "payment": cls.PAYMENT,
            "checkout": cls.PAYMENT,
            "billing": cls.PAYMENT,
            "subscribe": cls.PAYMENT,
            "subscription": cls.PAYMENT,
            "purchase": cls.PAYMENT,
            "rent": cls.PAYMENT,
            "buy": cls.PAYMENT,
            "passcode": cls.PIN,
            "parental": cls.PIN,
            "parental_control": cls.PIN,
            "otp": cls.PIN,
            "search": cls.KEYBOARD,
            "text_entry": cls.KEYBOARD,
            "keyboard_screen": cls.KEYBOARD,
        }
        return synonyms.get(text, cls.UNKNOWN)


#: Screens JARVIS must never act on by itself. It stops and hands back to the
#: owner the moment it sees one of these, whatever action the brain proposed.
SENSITIVE_SCREENS = frozenset(
    {ScreenClass.SIGNIN, ScreenClass.PAYMENT, ScreenClass.PIN}
)


class ActionType(str, Enum):
    KEY = "key"
    LAUNCH_APP = "launch_app"
    WAIT = "wait"
    DONE = "done"

    @classmethod
    def parse(cls, raw: object) -> ActionType:
        text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
        for member in cls:
            if member.value == text:
                return member
        synonyms = {
            "press": cls.KEY,
            "key_press": cls.KEY,
            "button": cls.KEY,
            "open": cls.LAUNCH_APP,
            "launch": cls.LAUNCH_APP,
            "open_app": cls.LAUNCH_APP,
            "app": cls.LAUNCH_APP,
            "pause_and_wait": cls.WAIT,
            "none": cls.WAIT,
            "noop": cls.WAIT,
            "finished": cls.DONE,
            "complete": cls.DONE,
            "completed": cls.DONE,
            "stop": cls.DONE,
        }
        return synonyms.get(text, cls.WAIT)


@dataclass(slots=True)
class TvAction:
    """A single action the agent may take from one screen reading."""

    type: ActionType
    value: str | None = None
    requires_confirmation: bool = False
    confirmation_reason: str = ""


@dataclass(slots=True)
class ScreenReading:
    """One interpretation of the TV screen plus the next proposed action."""

    screen: str
    app: str
    highlighted: str | None
    visible: tuple[str, ...]
    screen_class: ScreenClass
    goal_satisfied: bool
    action: TvAction
    reason: str
    raw: str = ""

    @property
    def is_sensitive(self) -> bool:
        return self.screen_class in SENSITIVE_SCREENS

    @property
    def signature(self) -> tuple[str, str, str]:
        """A cheap fingerprint used to detect a loop making no progress."""

        return (
            self.app.strip().lower(),
            (self.highlighted or "").strip().lower(),
            self.screen.strip().lower(),
        )


@dataclass(slots=True)
class StepRecord:
    index: int
    screen: str
    app: str
    highlighted: str | None
    screen_class: str
    action_type: str
    action_value: str | None
    outcome: str


class AgentStatus(str, Enum):
    COMPLETED = "completed"
    HALTED_SENSITIVE = "halted_sensitive"
    NEEDS_CONFIRMATION = "needs_confirmation"
    STUCK = "stuck"
    MAX_STEPS = "max_steps"
    ERROR = "error"


@dataclass(slots=True)
class AgentResult:
    goal: str
    status: AgentStatus
    message: str
    steps: list[StepRecord] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status is AgentStatus.COMPLETED

    def as_dict(self) -> dict[str, object]:
        return {
            "goal": self.goal,
            "status": self.status.value,
            "ok": self.ok,
            "message": self.message,
            "step_count": len(self.steps),
            "steps": [
                {
                    "index": s.index,
                    "app": s.app,
                    "screen": s.screen,
                    "screen_class": s.screen_class,
                    "highlighted": s.highlighted,
                    "action": s.action_type,
                    "value": s.action_value,
                    "outcome": s.outcome,
                }
                for s in self.steps
            ],
        }


class TvAgentError(RuntimeError):
    """A problem that stops the TV loop (no frame, brain unavailable, etc.)."""
