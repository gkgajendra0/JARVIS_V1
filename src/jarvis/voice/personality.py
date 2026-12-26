"""How playful JARVIS is: the owner's humour setting and the wake replies.

Owner, 26 Dec 2026: JARVIS should be funny and interactive, more like a human
than a robotic assistant, but always respectful, and call the owner only "sir".
The character itself is in ``agent.INSTRUCTIONS``; this module holds only the
part the owner can turn up or down by voice. The setting survives a restart.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from random import SystemRandom

from livekit.agents import RunContext, function_tool

LOGGER = logging.getLogger(__name__)

DEFAULT_LEVEL = "normal"

HUMOUR_LEVELS = {
    "low": (
        "Humour setting: low. The owner asked for a serious JARVIS. Stay warm and "
        "natural, but make no jokes unless he jokes first."
    ),
    "normal": (
        "Humour setting: normal. Be playful in casual talk, and mostly "
        "straightforward while working."
    ),
    "high": (
        "Humour setting: high. The owner asked for more fun. Look for the funny "
        "side in most casual replies and banter freely, still respectfully, still "
        "briefly, and still serious whenever the subject is."
    ),
}

# Recorded once in JARVIS's own voice (``own_voice``), which accepts a recording
# only if the model reports exactly these words. Hindi in Latin letters comes
# back in Devanagari and would never be accepted, so these stay English.
_WAKE_PLAIN = (
    "Yes, sir?",
    "At your service, sir.",
    "I'm listening, sir.",
    "Go ahead, sir.",
)
_WAKE_PLAYFUL = (
    "You rang, sir?",
    "Never left, sir.",
    "Ready when you are, sir.",
    "What's the plan, sir?",
)
_WAKE_LATE = ("Still awake, sir?", "Burning the midnight oil, sir?")
WAKE_REPLIES = (*_WAKE_PLAIN, *_WAKE_PLAYFUL, *_WAKE_LATE)

_RANDOM = SystemRandom()


class Personality:
    """The humour setting, kept in a small file (in memory only without one)."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._level = self._load()
        self._last_wake: str | None = None

    @property
    def level(self) -> str:
        return self._level

    @property
    def instructions(self) -> str:
        return HUMOUR_LEVELS[self._level]

    def _load(self) -> str:
        if self._path is None:
            return DEFAULT_LEVEL
        try:
            level = self._path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return DEFAULT_LEVEL
        except (OSError, UnicodeDecodeError):
            LOGGER.warning("Humour setting unreadable; using %s", DEFAULT_LEVEL)
            return DEFAULT_LEVEL
        return level if level in HUMOUR_LEVELS else DEFAULT_LEVEL

    def set_level(self, level: str) -> bool:
        """Use this level from now on; False if it could not be stored."""

        if level not in HUMOUR_LEVELS:
            raise ValueError(f"unknown humour level: {level}")
        self._level = level
        LOGGER.info("Humour setting changed | level=%s", level)
        if self._path is None:
            return False
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial = self._path.with_suffix(".partial")
            partial.write_text(level, encoding="utf-8")
            partial.replace(self._path)
        except OSError:
            LOGGER.warning("Humour setting could not be stored", exc_info=True)
            return False
        return True

    def wake_reply(
        self,
        ready: Callable[[str], bytes | None],
        *,
        now: datetime | None = None,
        choose: Callable[[Sequence[str]], str] = _RANDOM.choice,
    ) -> bytes | None:
        """A recorded reply to the wake word, not the same one twice running."""

        hour = (now or datetime.now().astimezone()).hour
        wanted = _WAKE_PLAIN
        if self._level != "low":
            wanted += _WAKE_PLAYFUL
            if hour < 5:
                wanted += _WAKE_LATE
        recorded = {text: pcm for text in wanted if (pcm := ready(text))}
        if not recorded:
            return None
        fresh = [text for text in recorded if text != self._last_wake]
        self._last_wake = choose(fresh or list(recorded))
        return recorded[self._last_wake]

    @property
    def tools(self) -> list:
        return [self.set_humour]

    @function_tool()
    async def set_humour(self, context: RunContext, level: str) -> str:
        """Change how playful JARVIS is, only when the owner asks for that.

        Use it when the owner asks JARVIS itself to be funnier, more fun, more
        serious, to stop joking, or to go back to normal, in any language. Never
        use it merely because he laughs, jokes, or wants one joke told.

        Args:
            level: "low" for serious, "normal" for the usual, "high" for more fun.
        """
        del context
        wanted = level.strip().casefold()
        if wanted not in HUMOUR_LEVELS:
            return "Nothing was changed: level must be low, normal or high."
        stored = self.set_level(wanted)
        return (
            f"Changed. This replaces the earlier humour setting now: "
            f"{self.instructions} Confirm in one short sentence in that manner."
            + ("" if stored else " It could not be stored, so it lasts until restart.")
        )


def build_personality() -> Personality:
    from jarvis.machine_config import default_machine_config_path

    return Personality(default_machine_config_path().with_name("humour.txt"))
