"""Voice tool: let the owner drive the TV by speaking to JARVIS.

Follows the same shape as the other voice tool groups (a class with a ``tools``
property of ``@function_tool`` methods). The agent loop is blocking, so it runs
in a worker thread to keep the realtime voice session responsive.
"""

from __future__ import annotations

import asyncio
import logging

from livekit.agents import RunContext, function_tool

from jarvis.tv.config import TvConfig, load_tv_config
from jarvis.tv.models import AgentResult, TvAgentError

LOGGER = logging.getLogger(__name__)


class TvAgentTools:
    """Ground spoken TV requests to the vision-driven TV agent."""

    def __init__(self, config: TvConfig | None = None) -> None:
        self._config = config or load_tv_config()

    @property
    def tools(self) -> list:
        return [self.control_tv]

    @function_tool()
    async def control_tv(
        self,
        context: RunContext,
        request: str = "",
    ) -> dict[str, object]:
        """Watch and control the television to carry out a spoken request.

        Use for anything about the TV: opening an app, finding and playing a
        show or film, navigating menus, volume, mute, or play/pause. Pass the
        owner's request in their own words, for example "play Dragon Ball Z on
        Crunchyroll" or "turn the TV volume down". JARVIS watches the TV screen
        through the camera and presses the remote keys itself, step by step. It
        stops and hands back to the owner if it reaches a sign-in, payment or
        PIN screen, and asks first before anything that would spend money.
        """

        del context
        goal = str(request or "").strip()
        if not goal:
            return {
                "ok": False,
                "status": "no_request",
                "message": "What would you like me to do on the TV?",
            }
        if not self._config.enabled:
            return {
                "ok": False,
                "status": "disabled",
                "message": "TV control is currently turned off.",
            }
        try:
            result = await asyncio.to_thread(self._run, goal)
        except TvAgentError as exc:
            return {"ok": False, "status": "error", "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never crash the voice session
            LOGGER.warning("TV control failed: %s", exc)
            return {
                "ok": False,
                "status": "error",
                "message": "Something went wrong controlling the TV.",
            }
        return {
            "ok": result.ok,
            "status": result.status.value,
            "message": result.message,
            "steps": len(result.steps),
        }

    def _run(self, goal: str) -> AgentResult:
        from jarvis.tv.session import open_session

        session = open_session(self._config)
        try:
            return session.agent.run(goal)
        finally:
            session.close()
