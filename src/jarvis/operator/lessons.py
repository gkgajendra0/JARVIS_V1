"""What the operator worked out about the owner's words, kept for next time.

One lesson: a name the owner uses ("fifa") and the installed app it meant.
Only names and app identities are kept: no typed text, chats, window titles or
screenshots. The file stays on this PC; the operator's cloud brain is shown a
lesson only when its name is in the goal.

Two levels:
- noted: the operator opened that app for that name. A hint for the operator.
- confirmed: the owner said yes to that app for that name. Only this lets the
  quick commands act on the name.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

LOGGER = logging.getLogger(__name__)

MAX_LESSONS = 200
# Words that point at something instead of naming it; never a lesson.
_NOT_NAMES = frozenset(
    [
        "a",
        "an",
        "and",
        "all",
        "any",
        "app",
        "application",
        "back",
        "browser",
        "chat",
        "close",
        "down",
        "exit",
        "file",
        "game",
        "it",
        "maximise",
        "maximize",
        "me",
        "minimise",
        "minimize",
        "my",
        "now",
        "of",
        "on",
        "open",
        "play",
        "please",
        "program",
        "quit",
        "some",
        "something",
        "start",
        "stop",
        "that",
        "the",
        "them",
        "these",
        "thing",
        "this",
        "those",
        "to",
        "up",
        "video",
        "window",
        "with",
        "work",
        "yes",
        "no",
        "yeh",
        "ye",
        "woh",
        "wo",
        "isko",
        "usko",
        "band",
        "karo",
        "kholo",
        "chalu",
        "gaana",
        "music",
        "song",
    ]
)


def words_of(value: object) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(value).casefold()).split())


def name_in(name: str, text: str) -> bool:
    """The whole words of ``name``, side by side, in ``text``."""

    name = words_of(name)
    return bool(name) and f" {name} " in f" {words_of(text)} "


def usable_name(name: str) -> bool:
    words = words_of(name).split()
    return (
        1 <= len(words) <= 4
        and len("".join(words)) >= 3
        and any(word not in _NOT_NAMES and not word.isdigit() for word in words)
    )


@dataclass(slots=True)
class Lesson:
    name: str
    app_id: str
    display_name: str
    confirmed: bool = False
    learned: str = ""


class LessonStore:
    """A small, bounded JSON file; thread-safe; unreadable means empty."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._lessons: dict[str, Lesson] = {}
        self._load()

    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            rows = json.loads(self._path.read_text(encoding="utf-8"))["lessons"]
            for row in rows[-MAX_LESSONS:]:
                lesson = Lesson(
                    name=words_of(row["name"]),
                    app_id=str(row["app_id"]),
                    display_name=str(row["display_name"]),
                    confirmed=row.get("confirmed") is True,
                    learned=str(row.get("learned") or ""),
                )
                if usable_name(lesson.name) and lesson.app_id:
                    self._lessons[lesson.name] = lesson
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            LOGGER.warning("Operator lessons unreadable; starting without them")
            self._lessons = {}

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(
                    {"lessons": [asdict(item) for item in self._lessons.values()]},
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
            os.replace(temporary, self._path)
        except OSError:
            LOGGER.warning("Operator lessons could not be saved")

    def learn(
        self, name: str, *, app_id: str, display_name: str, confirmed: bool
    ) -> bool:
        """Keep a lesson; True if something new was learned."""

        name = words_of(name)
        if not usable_name(name) or not app_id or not display_name:
            return False
        with self._lock:
            old = self._lessons.get(name)
            if old is not None:
                if old.app_id == app_id and (old.confirmed or not confirmed):
                    return False
                if old.app_id != app_id and old.confirmed and not confirmed:
                    return False  # the owner's yes is not overruled by a guess
            self._lessons.pop(name, None)
            self._lessons[name] = Lesson(
                name,
                app_id,
                display_name,
                confirmed,
                datetime.now(UTC).date().isoformat(),
            )
            while len(self._lessons) > MAX_LESSONS:
                self._lessons.pop(next(iter(self._lessons)))
            self._save()
        LOGGER.info("Operator learned an app name | confirmed=%s", confirmed)
        return True

    def forget(self, name: str) -> bool:
        with self._lock:
            found = self._lessons.pop(words_of(name), None)
            if found is not None:
                self._save()
        return found is not None

    def matching(self, text: str, *, confirmed_only: bool = False) -> list[Lesson]:
        """Lessons whose name is said in ``text``, longest name first."""

        with self._lock:
            found = [
                item
                for item in self._lessons.values()
                if (item.confirmed or not confirmed_only) and name_in(item.name, text)
            ]
        return sorted(found, key=lambda item: -len(item.name))


_STORE: LessonStore | None = None


def configure_lessons(store: LessonStore | None) -> None:
    global _STORE
    _STORE = store


def lesson_store() -> LessonStore | None:
    return _STORE
