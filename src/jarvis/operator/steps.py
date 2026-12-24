"""Governed hands for the operator: every step runs as ``desktop_interact``.

The operator reuses JARVIS's own desktop step layer (``DesktopSession``), the
one ``operate_app`` uses, so each click, key and text goes through the
capability runtime: Authority, permits, the process-identity binding of the
window, audit, and the spoken yes for consequential steps. What differs is the
lease: a voice step is bound to the latest utterance and stops when the owner
speaks; an operator step is bound to the operator's goal and stops only when
the operator is stopped. Each step gets a fresh generation so repeating an
action (CTRL+F twice) is a new request, never a ledger duplicate.

Apps open through the governed ``open_app`` lifecycle capability; the opened
app is then the app the next steps work in.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from jarvis.authority.spoken_confirmation import BROKER
from jarvis.authority.types import ActionOrigin
from jarvis.voice.atomic_worker import run_atomic_worker
from jarvis.voice.hands_transaction import LeaseAwareCapabilityRuntime

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class OperatorTurn:
    """The words a step is bound to: the goal, or the owner's spoken yes."""

    text: str
    user_utterance_generation: int
    user_activity_epoch: int
    turn_id: str = ""


class OperatorConversation:
    """The lease of one operator goal, shaped like a voice conversation."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.status = "active"
        self.user_utterance_generation = 0
        self.user_activity_epoch = 0
        self.user_speaking = False
        self.user_activity_ended_at: float | None = None
        self.turns: tuple = ()

    def close(self) -> None:
        self.status = "closed"

    def active(self) -> bool:
        return self.status == "active"


class GovernedSteps:
    def __init__(
        self,
        runtime: Any,
        goal: str,
        *,
        session_id: str | None = None,
        resolver_factory=None,
        desktop_factory=None,
    ) -> None:
        self._runtime = runtime
        self._goal = goal
        self.conversation = OperatorConversation(
            session_id or f"operator-{uuid.uuid4().hex[:16]}"
        )
        self._counter = itertools.count(1)
        self._turn = OperatorTurn(goal, 0, 0)
        if resolver_factory is None:

            def resolver_factory():
                from jarvis.hands.app_catalog import WindowsAppsFolderCatalog
                from jarvis.hands.entities import AppEntityResolver

                return AppEntityResolver(WindowsAppsFolderCatalog())

        if desktop_factory is None:
            from jarvis.voice.desktop_tool import DesktopSession

            desktop_factory = DesktopSession
        self.desktop = desktop_factory(
            runtime=runtime,
            conversation=self.conversation,
            execution_lock=asyncio.Lock(),
            turn_for_activity=lambda _epoch: self._turn,
            app_resolver_factory=resolver_factory,
            transcript_wait_seconds=1.0,
        )

    @property
    def session_id(self) -> str:
        return self.conversation.session_id

    def _advance(self, text: str | None = None) -> None:
        generation = next(self._counter)
        self.conversation.user_utterance_generation = generation
        self.conversation.user_activity_epoch = generation
        self._turn = OperatorTurn(
            text if text is not None else self._goal, generation, generation
        )

    def stop(self) -> None:
        self.conversation.close()
        BROKER.clear(self.session_id)

    async def step(self, args: dict[str, Any]) -> dict[str, Any]:
        """One governed desktop step (the operate_app vocabulary)."""

        if not self.conversation.active():
            return {
                "ok": False,
                "status": "stopped",
                "execution_outcome": "not_started",
            }
        self._advance()
        return await self.desktop.run(invocation=None, **args)

    async def confirmed(self, args: dict[str, Any], owner_words: str) -> dict[str, Any]:
        """Repeat the step the owner was asked about, bound to their own yes."""

        if not self.conversation.active():
            return {
                "ok": False,
                "status": "stopped",
                "execution_outcome": "not_started",
            }
        self._advance(owner_words)
        return await self.desktop.run(invocation=None, **args, confirmed=True)

    def declined(self) -> None:
        BROKER.clear(self.session_id)

    async def open_app(self, name: str) -> dict[str, Any]:
        """Open (or bring forward) an installed app through the governed lifecycle."""

        if not self.conversation.active():
            return {
                "ok": False,
                "status": "stopped",
                "execution_outcome": "not_started",
            }
        runtime = LeaseAwareCapabilityRuntime(self._runtime, self.conversation.active)
        result = await run_atomic_worker(
            runtime.execute_operation,
            session_id=self.session_id,
            operation="open_app",
            parameters={"app": str(name)[:160]},
            origin=ActionOrigin.DIRECT_USER,
        )
        app = (result.data or {}).get("app") if isinstance(result.data, dict) else None
        if result.ok and isinstance(app, dict):
            display = str(app.get("display_name") or name)
            self.desktop.context.note_opened(display, str(app.get("app_id") or ""))
            # A launched or already running app may sit behind another window
            # (owner bench 24 Dec 2026): bring it forward through the governed
            # activate step, bound to that app's verified process.
            front = await self.step({"action": "activate", "app": display})
            out = {"ok": True, "status": "succeeded", "app": display}
            if not front.get("ok"):
                out["note"] = str(front.get("reason") or front.get("status"))[:200]
            return out
        return {
            "ok": False,
            "status": getattr(result.status, "value", str(result.status)),
            "reason": str(result.reason or "the app could not be opened")[:300],
        }
