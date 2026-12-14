"""Opt-in local barge-in fallback for missed Gemini Live interruptions (W4).

With Gemini automatic activity detection, LiveKit deliberately ignores local VAD for
interruption (``AgentActivity._interrupt_by_audio_activity`` returns early when the
realtime model owns turn detection). Interruption therefore depends entirely on the
server ``interrupted`` signal. On 2026-12-12 the server emitted it within ~0.1 s in
four of six barge-ins, but for two utterances during an 11.96 s Hindi reply it
returned the input transcription and never interrupted; a matching public report
exists for Gemini Live (server receives the audio, no ``interrupted``).

This observer only *stops local playback* of the current interruptible reply when
local VAD has heard sustained user speech while the agent is speaking and no
server interruption arrived in time. It never sends audio, never cancels a tool,
never touches non-interruptible speech (``AgentSession.interrupt(force=False)``),
and keeps AEC unchanged. It is disabled by default and is enabled only in the
acceptance lab (``JARVIS_LOCAL_BARGE_IN_FALLBACK=1``) until qualified on hardware,
because local VAD on the echo-cancelled microphone has not yet been proven free of
self-interruption on every speaker setup.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

LOGGER = logging.getLogger(__name__)

ENV_FLAG = "JARVIS_LOCAL_BARGE_IN_FALLBACK"
# Server interruptions observed 53-94 ms after local VAD onset; wait long enough that
# a normal server interruption always wins and a cough or click does not qualify.
DEFAULT_CONFIRM_SECONDS = 0.35


def local_barge_in_enabled() -> bool:
    return os.environ.get(ENV_FLAG, "0") == "1"


class LocalBargeInFallback:
    def __init__(
        self,
        session: Any,
        *,
        confirm_seconds: float = DEFAULT_CONFIRM_SECONDS,
    ) -> None:
        if not 0.1 <= confirm_seconds <= 1.5:
            raise ValueError("barge-in confirmation must be between 0.1 and 1.5 s")
        self._session = session
        self._confirm_seconds = confirm_seconds
        self._agent_state = "initializing"
        self._user_speaking = False
        self._speech_epoch = 0
        self._task: asyncio.Task | None = None
        self.fired = 0
        session.on("agent_state_changed", self.observe_agent_state)
        session.on("user_state_changed", self.observe_user_state)

    def observe_agent_state(self, event: Any) -> None:
        self._agent_state = str(getattr(event, "new_state", ""))
        if self._agent_state != "speaking":
            self._cancel()

    def observe_user_state(self, event: Any) -> None:
        new_state = str(getattr(event, "new_state", ""))
        if new_state != "speaking":
            self._user_speaking = False
            self._cancel()
            return
        self._user_speaking = True
        self._speech_epoch += 1
        if self._agent_state == "speaking":
            self._cancel()
            self._task = asyncio.get_running_loop().create_task(
                self._confirm(self._speech_epoch, time.monotonic())
            )

    def _cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    async def _confirm(self, epoch: int, onset: float) -> None:
        await asyncio.sleep(self._confirm_seconds)
        if (
            epoch != self._speech_epoch
            or not self._user_speaking
            or self._agent_state != "speaking"
        ):
            return
        current = getattr(self._session, "current_speech", None)
        if current is None or getattr(current, "interrupted", False):
            return
        if not getattr(current, "allow_interruptions", False):
            return
        self.fired += 1
        LOGGER.warning(
            "Local barge-in fallback | server interruption missing | "
            "user_speech_ms=%.1f | action=stop_local_playback",
            (time.monotonic() - onset) * 1000,
        )
        try:
            self._session.interrupt(force=False)
        except RuntimeError as exc:
            LOGGER.info("Local barge-in fallback not applied: %s", exc)
