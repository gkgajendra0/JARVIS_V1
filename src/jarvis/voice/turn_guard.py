"""No request of the owner's may end in silence, whatever part handled it.

Measured on the owner's logs, 17-26 Dec 2026: of 230 requests, 21 got no
spoken answer and 51 waited more than ten seconds without a word. The causes
were many (a silent model, a slow planner, a tool without a reply, a paused
conversation); what they had in common is that nothing watched the request.

This guard watches only from the outside: was the owner's request followed by
sound from JARVIS? It never reads, answers or repeats a request and calls no
tool. It says one of a few fixed sentences, recorded earlier in JARVIS's own
voice (``own_voice``), so they play while the realtime model is busy or silent:

* work is still running: "I am working on it.", then "Still working on it.";
* nothing is running and nothing was said: it says so and asks again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)

MOMENT = "I am working on it."
WORKING = "Still working on it."
LONGER = "This is taking longer than usual. I am still on it."
NO_ANSWER = "Sorry, I have no answer for that. Please say it again."
NOT_HEARD = "Sorry, I didn't catch that."
PHRASES = (MOMENT, WORKING, LONGER, NO_ANSWER, NOT_HEARD)

_PROGRESS = ((6.0, MOMENT), (18.0, WORKING), (40.0, LONGER), (70.0, WORKING))
_IDLE_SECONDS = 6.0  # nothing running and nothing said for this long
# A reply normally starts within about 2.5 s, but took 7.7 s on the owner's PC
# with a game running; an apology before it was wrong (26 Dec 2026).
_LEAST_WAIT = 10.0
_BACKGROUND_SECONDS = 25.0  # quiet operator work after the first answer
_UNHEARD_SECONDS = 5.0  # speech that never became words
_LEAST_SPEECH = 1.0
_POLL_SECONDS = 0.1


@dataclass(slots=True)
class _Request:
    since: float
    played: int
    words: int
    progress: int = 0
    idle_since: float | None = None


class TurnGuard:
    def __init__(
        self,
        *,
        say: Callable[[str], Awaitable[None]],
        played: Callable[[], int | None],
        thinking: Callable[[], bool],
        speaking: Callable[[], bool],
        background: Callable[[], bool] = lambda: False,
        paused: Callable[[], bool] = lambda: False,
        no_answer: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._say = say
        self._played = played
        self._thinking = thinking
        self._speaking = speaking
        self._background = background
        self._paused = paused
        self._no_answer = no_answer
        self._clock = clock
        self._request: _Request | None = None
        self._own = 0  # playback segments that were this guard's own
        self._owner_speaking = False
        self._speech_started = 0.0
        self._speech_ended: float | None = None
        self._unheard_since: float | None = None
        self._heard_any = False
        self._apologised = False
        self._last_sound = clock()
        self._last_count = self._sounds()
        self._background_said = 0

    # -- what happened -----------------------------------------------------------

    def owner_started(self) -> None:
        self._owner_speaking = True
        self._speech_started = self._clock()
        self._unheard_since = None

    def owner_stopped(self) -> None:
        now = self._clock()
        if self._owner_speaking and now - self._speech_started >= _LEAST_SPEECH:
            self._unheard_since = now
        self._owner_speaking = False
        self._speech_ended = now

    def owner_said(self, text: str, *, reply_expected: bool = True) -> None:
        """The owner's words arrived; a reply may already have started."""

        now = self._clock()
        self._unheard_since = None
        self._heard_any = True
        self._background_said = 0
        if not reply_expected:
            self._request = None
            return
        ended = self._speech_ended
        since = ended if ended is not None and now - ended < 6.0 else now
        if self._last_count > 0 and self._last_sound >= since:
            self._request = None  # answered before the transcript arrived
            return
        self._request = _Request(since, self._sounds(), len(str(text).split()))

    @property
    def unanswered(self) -> bool:
        return self._request is not None and not self._answered()

    # -- watching ----------------------------------------------------------------

    def _sounds(self) -> int:
        return (self._played() or 0) - self._own

    def _answered(self) -> bool:
        return self._request is not None and self._sounds() > self._request.played

    def due(self) -> str | None:
        """The sentence that is due now, if any (called about ten times a second)."""

        now = self._clock()
        sounds = self._sounds()
        if sounds != self._last_count or self._speaking():
            self._last_count, self._last_sound = sounds, now
        if self._owner_speaking or self._speaking() or self._paused():
            return None
        request = self._request
        if request is None:
            return self._quiet(now)
        if self._answered():
            self._request = None
            return None
        waited = now - request.since
        if self._thinking() or self._background():
            request.idle_since = None
            if request.progress < len(_PROGRESS):
                after, sentence = _PROGRESS[request.progress]
                if waited >= after:
                    request.progress += 1
                    return sentence
            return None
        if request.idle_since is None:
            request.idle_since = now
        if waited < _LEAST_WAIT or now - request.idle_since < _IDLE_SECONDS:
            return None
        self._request = None
        # The model rightly ignores stray words (television); after one apology
        # in a conversation, or for a single word, stay quiet.
        if self._apologised or request.words < 2:
            LOGGER.info("Owner words had no reply; not mentioned")
            return None
        self._apologised = True
        return NO_ANSWER

    def _quiet(self, now: float) -> str | None:
        unheard = self._unheard_since
        if unheard is not None and now - unheard >= _UNHEARD_SECONDS:
            self._unheard_since = None
            if (
                not self._heard_any
                and not self._apologised
                and not self._thinking()
                and self._last_sound < unheard
            ):
                self._apologised = True
                return NOT_HEARD
        if (
            self._background()
            and self._background_said < 3
            and now - self._last_sound >= _BACKGROUND_SECONDS
        ):
            self._background_said += 1
            self._last_sound = now
            return WORKING
        return None

    async def run(self) -> None:
        """Until cancelled at the end of the voice session."""

        while True:
            await asyncio.sleep(_POLL_SECONDS)
            sentence = self.due()
            if sentence is None:
                continue
            LOGGER.info("Turn guard speaks | %s", sentence)
            before, answers = self._played(), self._sounds()
            try:
                await self._say(sentence)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.warning("Turn guard could not speak", exc_info=True)
            after = self._played()
            if before is not None and after is not None and after > before:
                self._own += 1  # any further segment is a real answer
            if (
                sentence == NO_ANSWER
                and self._sounds() == answers
                and not self._owner_speaking
                and not self._thinking()
            ):
                self._no_answer()
