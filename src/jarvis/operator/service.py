"""The process-wide operator: one goal at a time, owned by the voice runtime.

A voice session (one wake) can end or restart while a goal is still running;
the goal belongs to this service, not to the session. Whatever the operator
has to say (a question, the result) is spoken through the session that is
active at that moment; with none active it is kept and spoken at the next one.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from jarvis.operator.task import OperatorReport, OperatorTask

LOGGER = logging.getLogger(__name__)

ENABLE_ENV = "JARVIS_OPERATOR"
_TRUE = {"1", "true", "on", "yes"}

Speaker = Callable[[str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class QuestionMark:
    """Where the owner's speech stood when a question finished being spoken.

    Only owner speech that began after this point answers the question: in the
    conversation it was spoken in, a later speech start (activity epoch); or
    any speech in a conversation opened after it. No clocks are compared, so
    speech begun before the owner could hear the question never answers it.
    """

    question: int
    session: int  # the conversation it was spoken in
    asked_epoch: int  # speech starts up to here began before it was spoken
    epoch: int  # answers must begin after this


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
        self._conversation: Any = None
        self._sessions: weakref.WeakKeyDictionary[Any, int] = (
            weakref.WeakKeyDictionary()
        )
        self._last_session = 0
        self._repeat_tasks: set[asyncio.Task] = set()
        self._question_numbers = itertools.count(1)
        self.last: OperatorReport | None = None

    # -- speaking ----------------------------------------------------------------

    def attach_speaker(self, speaker: Speaker, conversation: Any = None) -> None:
        self._speaker = speaker
        self._conversation = conversation
        if conversation is not None and conversation not in self._sessions:
            self._last_session += 1
            self._sessions[conversation] = self._last_session
        if self._unspoken:
            pending, self._unspoken = self._unspoken[-2:], []
            asyncio.get_running_loop().create_task(self._deliver_kept(pending))

    def detach_speaker(self, speaker: Speaker) -> None:
        if self._speaker is speaker:
            self._speaker = None
            self._conversation = None

    # -- binding answers to questions ------------------------------------------

    def _speech_position(self) -> tuple[int, int] | None:
        conversation = self._conversation
        session = self._sessions.get(conversation, 0) if conversation is not None else 0
        if not session:
            return None
        return session, int(getattr(conversation, "user_activity_epoch", 0) or 0)

    def _mark_question(self, asked: tuple[int, int] | None) -> QuestionMark | None:
        """Called by the task right after its question was spoken."""

        position = self._speech_position()
        if position is None:
            return None
        session, epoch = position
        asked_epoch = asked[1] if asked and asked[0] == session else epoch
        return QuestionMark(next(self._question_numbers), session, asked_epoch, epoch)

    def _answers_open_question(
        self, task: OperatorTask, conversation: Any, epoch: int | None
    ) -> bool:
        """True only if this speech began after the open question was spoken."""

        mark = getattr(task, "question_mark", None)
        if not isinstance(mark, QuestionMark) or conversation is None:
            return False
        # Every answer needs speech-origin evidence: a speech start recorded
        # by the conversation it came from (review 25 Dec, second round).
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch <= 0:
            return False
        session = self._sessions.get(conversation, 0)
        if session == mark.session:
            return epoch > mark.epoch
        return session > mark.session

    def _spoke_over_question(
        self, task: OperatorTask, conversation: Any, epoch: int | None
    ) -> bool:
        """Speech that began while the question was being spoken."""

        mark = getattr(task, "question_mark", None)
        if not isinstance(mark, QuestionMark) or not epoch or conversation is None:
            return False
        return (
            self._sessions.get(conversation, 0) == mark.session
            and mark.asked_epoch < int(epoch) <= mark.epoch
        )

    async def _deliver_kept(self, pending: list[str]) -> None:
        for text in pending:
            delivered = await self._say(text)
            task = self._task
            if (
                delivered
                and task is not None
                and task.waiting_for_answer()
                and task.question_mark is None
                and text == task.report.question
            ):
                task.question_mark = self._mark_question(None)

    async def _say(self, text: str) -> bool:
        """Speak through the active conversation; False if it was not spoken."""

        if not text:
            return False
        speaker = self._speaker
        if speaker is None:
            self._unspoken.append(text)
            LOGGER.info("Operator message kept until the next conversation")
            return False
        try:
            spoken = await speaker(text)
        except Exception:
            LOGGER.warning("Operator message could not be spoken", exc_info=True)
            return False
        return spoken is not False

    # -- the goal ----------------------------------------------------------------

    def busy(self) -> bool:
        return self._runner is not None and not self._runner.done()

    def start(self, goal: str) -> dict[str, Any]:
        goal = " ".join(str(goal).split())[:1500]
        if not goal:
            return {"ok": False, "status": "invalid", "reason": "no goal"}
        if self.busy() and self._task is not None:
            # A new request while a task runs joins it instead of asking the
            # owner whether to stop the old one (owner PC test 24 Dec: "Open
            # Meena chat" during the Meena search made JARVIS ask that).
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
            on_question=self._mark_question,
            speech_position=self._speech_position,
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
        from jarvis.improvement.signals import improvement_signals

        signals = improvement_signals()
        if signals is not None:
            signals.observe_operator_report(report.state, report.steps)

    def steer(
        self, words: str, *, conversation: Any = None, epoch: int | None = None
    ) -> dict[str, Any]:
        """The owner's words from a tool call; they answer the open question
        only if they were spoken after it (see QuestionMark)."""

        task = self._task
        if not self.busy() or task is None:
            return {"ok": False, "status": "idle"}
        if task.waiting_for_answer() and self._answers_open_question(
            task, conversation, epoch
        ):
            task.answer(words)
            return {"ok": True, "status": "answered"}
        task.steer(words)
        return {"ok": True, "status": "steered"}

    def answer(
        self, words: str, *, conversation: Any = None, epoch: int | None = None
    ) -> dict[str, Any]:
        task = self._task
        if not self.busy() or task is None or not task.waiting_for_answer():
            return {"ok": False, "status": "no_question"}
        if not self._answers_open_question(task, conversation, epoch):
            return {"ok": False, "status": "said_before_the_question"}
        task.answer(words)
        return {"ok": True, "status": "answered"}

    def observe_turn(self, turn: Any, conversation: Any = None) -> None:
        """An accepted turn: a USER turn begun after the operator's question
        answers it.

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
        epoch = getattr(turn, "user_activity_epoch", None)
        if not self._answers_open_question(task, conversation, epoch):
            # Begun before the question was heard (or of unknown origin):
            # context only, never an answer.
            task.heard(text)
            LOGGER.info("Owner speech from before the operator's question ignored")
            if self._spoke_over_question(task, conversation, epoch):
                repeat = asyncio.get_running_loop().create_task(task.repeat_question())
                self._repeat_tasks.add(repeat)
                repeat.add_done_callback(self._repeat_tasks.discard)
            return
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
        if self.busy() and task is not None and task.waiting_for_answer():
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
