"""No silent dead end when the conversation's tool authority is paused.

When the owner speaks while a tool result is still on its way to the model,
the conversation becomes *contested*: a later model response might belong to
the older request, so no response may act until a provider-session boundary.
That rule stays. What changes is what the owner experiences:

* a confirmation the model was about to ask, but whose result was delivered
  silently, is asked aloud by JARVIS itself;
* the owner's answer to that confirmation ("yes", "send it", "bhej do", "no")
  is carried out by JARVIS directly, through Authority, without the model;
* a plain command in the owner's own words ("close Notepad") is carried out by
  JARVIS directly, through Authority, without the model;
* if the request that met the contest got no further words, the session just
  restarts, so the next words are heard normally;
* anything else gets one short spoken apology, and the session restarts
  (a provider-session boundary) so the owner can simply say it again,
  without the wake word.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

LOGGER = logging.getLogger(__name__)

_QUESTION_SETTLE_SECONDS = 1.5
_RESTART_SETTLE_SECONDS = 2.5
_POLL_SECONDS = 0.25
_SAY_AGAIN = "Sorry, I lost track for a moment. Please say that again."
_DECLINED = "Okay, I won't do that."
_DONE = "Done."
FIXED_SENTENCES = (_SAY_AGAIN, _DECLINED, _DONE)


class ContestedRecovery:
    def __init__(
        self,
        *,
        conversation: Any,
        speak: Callable[[str], Awaitable[None]],
        restart: Callable[[], None],
        answerer: Callable[[str], Any],
        command: Callable[[str], Any] | None = None,
        settled: Callable[[], Awaitable[None]] | None = None,
        unanswered: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._conversation = conversation
        self._speak = speak
        self._restart = restart
        self._answerer = answerer
        self._command = command
        self._settled = settled
        self._unanswered = unanswered
        self._clock = clock
        self._handled = False
        self._asked: str | None = None
        self._tasks: set[asyncio.Task] = set()

    # -- events ------------------------------------------------------------

    def observe_turn(self, turn: Any) -> None:
        """An accepted turn; a USER turn while contested is handled here."""

        role = getattr(
            getattr(turn, "role", None), "value", getattr(turn, "role", None)
        )
        if role != "user" or self._handled or not self._conversation.contested:
            return
        self._handled = True
        self._spawn(self._recover(turn))

    async def watch(self) -> None:
        """Ask a swallowed confirmation aloud (runs for the session's life)."""

        try:
            while not self._handled:
                await asyncio.sleep(_POLL_SECONDS)
                if not self._conversation.contested:
                    continue
                session = self._answerer(self._conversation.session_id)
                question = session.pending_question() if session is not None else None
                ended = self._conversation.user_activity_ended_at
                if question is None and self._settled is not None:
                    if (
                        self._conversation.user_speaking
                        or ended is None
                        or self._clock() - ended < _RESTART_SETTLE_SECONDS
                    ):
                        continue
                    self._handled = True
                    LOGGER.info("Contested conversation with no new words")
                    await self._settled()
                    if self._unanswered():
                        await self._speak(_SAY_AGAIN)
                    self._restart()
                    return
                if (
                    question is None
                    or question == self._asked
                    or self._conversation.user_speaking
                    or ended is None
                    or self._clock() - ended < _QUESTION_SETTLE_SECONDS
                ):
                    continue
                self._asked = question
                LOGGER.info("Pending confirmation asked aloud while the model waited")
                await self._speak(f"Should I {question}? Please say yes or no.")
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("Contested-session watcher failed")

    def close(self) -> None:
        for task in tuple(self._tasks):
            task.cancel()

    # -- recovery ------------------------------------------------------------

    def _spawn(self, work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _recover(self, turn: Any) -> None:
        reply = _SAY_AGAIN
        try:
            session = self._answerer(self._conversation.session_id)
            outcome = (
                await session.answer_pending(turn) if session is not None else None
            )
            if outcome is not None:
                reply = _spoken_outcome(outcome)
            else:
                run = (
                    self._command(self._conversation.session_id)
                    if self._command is not None
                    else None
                )
                done = await run(turn) if run is not None else None
                if done is not None:
                    LOGGER.info("Plain command carried out while contested")
                    reply = done
            LOGGER.info(
                "Contested conversation recovered | answered_pending=%s",
                outcome is not None,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("Contested conversation recovery failed")
        try:
            await self._speak(reply)
        finally:
            # A provider-session boundary: the next session listens at once.
            self._restart()


def _spoken_outcome(outcome: dict[str, Any]) -> str:
    if outcome.get("declined"):
        return _DECLINED
    result = outcome.get("result") or {}
    if result.get("ok") is True:
        return _DONE
    reason = str(result.get("reason") or "it did not work").rstrip(".")
    return f"I couldn't do that: {reason}."
