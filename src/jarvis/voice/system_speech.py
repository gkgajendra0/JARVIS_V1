"""JARVIS's own sentences (operator questions and results, recovery notices).

They are spoken in JARVIS's own voice from a checked recording made outside the
conversation (``own_voice``). Only if that cannot be made is the conversation's
realtime model asked, which sometimes never answers such a request. The request
then stayed pending and the owner's next command was bound to it: no authority,
"contested", and the command was dropped (owner PC, 26 Dec 2026: "close
Notepad" twice, then silence). So here:

* nothing is said or requested while the owner or JARVIS is speaking;
* owner speech, or no audio in time, releases a request that has not started;
* only if both fail (Google cannot be reached) the Windows voice says it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

LOGGER = logging.getLogger(__name__)

_POLL_SECONDS = 0.05


class SystemSpeaker:
    def __init__(
        self,
        *,
        request: Callable[[str], Any],
        played: Callable[[], int | None],
        busy: Callable[[], bool],
        user_turns: Callable[[], int],
        local: Callable[[str], Awaitable[None]] | None = None,
        own: Callable[[str], Awaitable[bytes | None]] | None = None,
        play: Callable[[bytes], Awaitable[None]] | None = None,
        start_seconds: float = 3.5,
        quiet_seconds: float = 10.0,
        playout_seconds: float = 20.0,
        attempts: int = 2,
    ) -> None:
        self._request = request
        self._played = played
        self._busy = busy
        self._user_turns = user_turns
        self._local = local
        self._own = own
        self._play = play
        self._start_seconds = start_seconds
        self._quiet_seconds = quiet_seconds
        self._playout_seconds = playout_seconds
        self._attempts = attempts
        self._lock = asyncio.Lock()
        self._handle: Any = None
        self._before: int | None = None

    @property
    def active(self) -> bool:
        """A sentence is being made or spoken."""

        return self._lock.locked()

    def owner_spoke(self) -> None:
        """The owner started speaking: a request with no audio yet is released."""

        if self._handle is not None and not self._started():
            self._release()

    async def settled(self) -> None:
        """Wait (bounded) until nobody is speaking."""

        deadline = time.monotonic() + self._quiet_seconds
        while self._busy() and time.monotonic() < deadline:
            await asyncio.sleep(_POLL_SECONDS)

    async def __call__(self, text: str) -> bool:
        """Say it; False if the owner spoke first or it could not be said."""

        async with self._lock:
            turns = self._user_turns()
            said = await self._say_own(text, turns)
            if said is not None:
                return said
            for _ in range(self._attempts):
                await self.settled()
                if self._user_turns() != turns:
                    LOGGER.info("JARVIS sentence dropped: the owner moved on")
                    return False
                if await self._ask_model(text):
                    return True
            await self.settled()
            if self._user_turns() != turns:
                return False
            if self._local is None:
                LOGGER.warning("JARVIS sentence could not be spoken")
                return False
            try:
                await self._local(text)
            except Exception:
                LOGGER.warning("JARVIS sentence could not be spoken", exc_info=True)
                return False
            LOGGER.info("JARVIS sentence spoken with the Windows voice")
            return True

    async def _say_own(self, text: str, turns: int) -> bool | None:
        """JARVIS's own voice; None if this sentence has no recording."""

        if self._own is None or self._play is None:
            return None
        recording = await self._own(text)
        if recording is None:
            return None
        await self.settled()
        if text.rstrip().endswith("?") and self._user_turns() != turns:
            # A question may be answered already; a result is still news.
            LOGGER.info("JARVIS question dropped: the owner moved on")
            return False
        try:
            await self._play(recording)
        except Exception:
            LOGGER.warning("JARVIS sentence could not be played", exc_info=True)
            return None
        LOGGER.info("JARVIS sentence spoken | %s", text)
        return True

    async def _ask_model(self, text: str) -> bool:
        self._before = self._played()
        try:
            handle = self._handle = self._request(text)
            playout = asyncio.ensure_future(handle.wait_for_playout())
        except Exception as exc:  # noqa: BLE001 - closed session, provider error
            self._handle = None
            LOGGER.info("JARVIS sentence not requested | %s", type(exc).__name__)
            return False
        try:
            deadline = time.monotonic() + self._start_seconds
            while not playout.done() and not self._started():
                if time.monotonic() >= deadline:
                    LOGGER.info("The model did not speak JARVIS's sentence in time")
                    self._release()
                    return False
                await asyncio.sleep(_POLL_SECONDS)
            await asyncio.wait({playout}, timeout=self._playout_seconds)
            if self._before is None:
                # Playback cannot be observed: trust the finished handle.
                return (
                    playout.done()
                    and not playout.cancelled()
                    and (
                        playout.exception() is None
                        and getattr(handle, "interrupted", False) is not True
                    )
                )
            return self._started()
        finally:
            self._handle = None
            if not playout.done():
                playout.cancel()
            else:
                playout.cancelled() or playout.exception()  # retrieved

    def _started(self) -> bool:
        now = self._played()
        return now is not None and self._before is not None and now > self._before

    def _release(self) -> None:
        try:
            self._handle.interrupt()
        except Exception:  # noqa: BLE001 - already finished
            LOGGER.debug("JARVIS sentence handle not interruptible")
