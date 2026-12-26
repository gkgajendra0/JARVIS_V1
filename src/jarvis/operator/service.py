"""The process-wide operator: one goal at a time, owned by the voice runtime.

A voice session (one wake) can end or restart while a goal is still running;
the goal belongs to this service, not to the session. Whatever the operator
has to say (a question, the result) is spoken through the session that is
active at that moment; with none active it is kept and spoken at the next one.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

from jarvis.operator.handoff import Handoff
from jarvis.operator.task import OperatorReport, OperatorTask

LOGGER = logging.getLogger(__name__)

ENABLE_ENV = "JARVIS_OPERATOR"
_TRUE = {"1", "true", "on", "yes"}

Speaker = Callable[[str], Awaitable[None]]


def operator_enabled(env: dict[str, str] | None = None) -> bool:
    if env is not None:
        return str(env.get(ENABLE_ENV, "")).strip().casefold() in _TRUE
    return str(os.environ.get(ENABLE_ENV, "")).strip().casefold() in _TRUE


class OperatorService:
    def __init__(
        self,
        *,
        runtime: Any,
        brain_factory: Callable[[], Any],
        steps_factory: Callable[[Any, str], Any] | None = None,
    ) -> None:
        self._runtime = runtime
        self._brain_factory = brain_factory
        if steps_factory is None:
            from jarvis.operator.steps import GovernedSteps

            steps_factory = GovernedSteps
        self._steps_factory = steps_factory
        self._task: OperatorTask | None = None
        self._runner: asyncio.Task | None = None
        self._speaker: Speaker | None = None
        self._unspoken: list[str] = []
        self._expect: Callable[[list[str]], None] | None = None
        self.last: OperatorReport | None = None

    # -- speaking ----------------------------------------------------------------

    def attach_speaker(self, speaker: Speaker) -> None:
        self._speaker = speaker
        if self._unspoken:
            pending, self._unspoken = self._unspoken[-2:], []
            for text in pending:
                asyncio.get_running_loop().create_task(self._say(text))

    def expect_sentences(self, expect: Callable[[list[str]], None]) -> None:
        """Where to announce sentences that will probably be spoken soon."""

        self._expect = expect

    def detach_speaker(self, speaker: Speaker) -> None:
        if self._speaker is speaker:
            self._speaker = None

    async def _say(self, text: str) -> bool:
        """Whether the owner heard it."""

        if not text:
            return True
        speaker = self._speaker
        if speaker is None:
            self._unspoken.append(text)
            LOGGER.info("Operator message kept until the next conversation")
            return False
        question = self.pending_question() == text
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(1.0)
                if question and self.pending_question() != text:
                    return False
            try:
                if await speaker(text) is not False:
                    if question and self._task is not None:
                        self._task.question_heard()
                    return True
            except Exception:
                LOGGER.warning("Operator message could not be spoken", exc_info=True)
        if not question:
            # A result is still news in the next conversation.
            self._unspoken.append(text)
        return False

    # -- the goal ----------------------------------------------------------------

    def busy(self) -> bool:
        """Working on a goal; a finished task that is still speaking is not."""

        return (
            self._runner is not None
            and not self._runner.done()
            and not (self._task is not None and self._task.report.finished())
        )

    def start(self, goal: str, *, handoff: Handoff | None = None) -> dict[str, Any]:
        goal = " ".join(str(goal).split())[:1500]
        if not goal:
            return {"ok": False, "status": "invalid", "reason": "no goal"}
        if self.busy() and self._task is not None:
            # A new request while a task runs joins it instead of asking the
            # owner whether to stop the old one (owner PC test 24 Dec: "Open
            # Teju chat" during the Teju search made JARVIS ask that).
            self._task.steer(goal)
            return {
                "ok": True,
                "status": "added_to_current_task",
                "guidance": (
                    "The operator is already working; this was added to its current "
                    "task. Say in a few words that you will do that too. Only if the "
                    "user asks to stop or cancel, call operator_stop."
                ),
            }
        try:
            brain = self._brain_factory()
        except Exception as exc:  # noqa: BLE001 - missing key, bad settings
            LOGGER.warning("Operator brain unavailable: %s", exc)
            return {"ok": False, "status": "unavailable", "reason": str(exc)[:200]}
        steps = self._steps_factory(self._runtime, goal)
        task = OperatorTask(
            goal,
            brain,
            steps,
            announce=self._say,
            handoff=handoff,
            expect=self._expect,
        )
        self._task = task
        self._runner = asyncio.get_running_loop().create_task(
            self._run(task), name="jarvis-operator"
        )
        LOGGER.info("Operator started a goal")
        return {"ok": True, "status": "started"}

    async def _run(self, task: OperatorTask) -> None:
        report = await task.run()
        self.last = report

    def steer(self, words: str) -> dict[str, Any]:
        task = self._task
        if not self.busy() or task is None:
            return {
                "ok": False,
                "status": "idle",
                "guidance": (
                    "The operator already finished; nothing was passed on. If the "
                    "user asked for something new, start it now."
                ),
            }
        if task.waiting_for_answer():
            task.answer(words)
            return {"ok": True, "status": "answered"}
        task.steer(words)
        return {"ok": True, "status": "steered"}

    def answer(self, words: str) -> dict[str, Any]:
        task = self._task
        if not self.busy() or task is None or not task.waiting_for_answer():
            return {"ok": False, "status": "no_question"}
        task.answer(words)
        return {"ok": True, "status": "answered"}

    def observe_turn(self, turn: Any) -> None:
        """An accepted turn: a USER turn after the operator's question answers it.

        Passed on by JARVIS itself, so the answer arrives even when the model
        does not call a tool (or the conversation is contested).
        """

        task = self._task
        role = getattr(
            getattr(turn, "role", None), "value", getattr(turn, "role", None)
        )
        if role != "user" or task is None or not self.busy():
            return
        text = str(getattr(turn, "text", "") or "").strip()
        if not text:
            return
        if not task.waiting_for_answer():
            # Everything the owner says during the task reaches its next
            # decision (owner PC test 24 Dec: "Now close WhatsApp" was handled
            # by the voice side while the operator, unaware, reopened it).
            task.heard(text)
            return
        accepted = getattr(turn, "accepted_at", None)
        when = accepted.timestamp() if hasattr(accepted, "timestamp") else 0.0
        if when and when < task.asked_at:
            task.heard(text)
            return  # said before the question was asked
        if task.answer(text):
            LOGGER.info("Operator question answered by the owner's words")

    def stop(self) -> dict[str, Any]:
        task = self._task
        if not self.busy() or task is None:
            return {"ok": True, "status": "idle"}
        task.stop()
        return {"ok": True, "status": "stopping"}

    def status(self) -> dict[str, Any]:
        task = self._task
        report = task.report if task is not None else self.last
        if report is None:
            return {"ok": True, "status": "idle"}
        return {
            "ok": True,
            "status": report.state if self.busy() or report.finished() else "idle",
            "goal": report.goal,
            "summary": report.summary,
            "question": report.question,
            "steps": report.steps,
        }

    def pending_question(self) -> str:
        task = self._task
        if self.busy() and task is not None:
            return task.report.question
        return ""

    async def aclose(self) -> None:
        if self.busy() and self._task is not None:
            self._task.stop()
            await asyncio.wait({self._runner}, timeout=5.0)


_SERVICE: OperatorService | None = None


def configure_operator(service: OperatorService | None) -> None:
    global _SERVICE
    _SERVICE = service


def operator_service() -> OperatorService | None:
    return _SERVICE
