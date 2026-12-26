"""The closed loop: observe the screen, decide, act, confirm, repeat.

The agent is deliberately dependency-light (no camera, no OpenCV, no network
imported here) so the control logic can be tested in full with fakes. All the
safety rules live in code, not in the prompt:

* a sign-in / payment / PIN screen is never acted on — the loop stops and hands
  back to the owner;
* an action that spends money needs explicit confirmation;
* only allowlisted remote keys reach the TV (enforced in :class:`TvRemote`);
* a screen that stops changing ends the run instead of guessing forever.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from jarvis.tv.models import (
    ActionType,
    AgentResult,
    AgentStatus,
    ScreenReading,
    StepRecord,
    TvAgentError,
)
from jarvis.tv.remote import TvRemote
from jarvis.tv.screen_reader import ScreenReader
from jarvis.vidaa.manual import VidaaManualError

LOGGER = logging.getLogger(__name__)

#: Identical screen readings in a row before the loop decides it is stuck.
STUCK_LIMIT = 3

ConfirmFn = Callable[[str], bool]
StepFn = Callable[[StepRecord], None]


class TvAgent:
    def __init__(
        self,
        reader: ScreenReader,
        remote: TvRemote,
        *,
        max_steps: int = 25,
        settle_seconds: float = 1.2,
        sleep: Callable[[float], None] = time.sleep,
        confirm: ConfirmFn | None = None,
        on_step: StepFn | None = None,
    ) -> None:
        self._reader = reader
        self._remote = remote
        self._max_steps = max(1, int(max_steps))
        self._settle = max(0.0, float(settle_seconds))
        self._sleep = sleep
        self._confirm = confirm
        self._on_step = on_step

    def run(self, goal: str) -> AgentResult:
        goal = str(goal or "").strip()
        if not goal:
            return AgentResult(goal, AgentStatus.ERROR, "No goal was given.")

        history: list[StepRecord] = []
        last_signature: tuple[str, str, str] | None = None
        repeated = 0

        for index in range(self._max_steps):
            try:
                reading = self._reader.read(goal, history)
            except TvAgentError as exc:
                return AgentResult(goal, AgentStatus.ERROR, str(exc), history)

            # 1) Never act on a sign-in, payment or PIN screen.
            if reading.is_sensitive:
                self._record(history, index, reading, "halt", "sensitive_screen")
                return AgentResult(
                    goal,
                    AgentStatus.HALTED_SENSITIVE,
                    f"Reached a {reading.screen_class.value} screen "
                    f"({reading.screen or 'unknown'}). I stopped and left that "
                    "for you to handle.",
                    history,
                )

            # 2) Goal reached?
            if reading.goal_satisfied or reading.action.type is ActionType.DONE:
                self._record(history, index, reading, "done", "goal_satisfied")
                return AgentResult(
                    goal,
                    AgentStatus.COMPLETED,
                    reading.reason or "Done.",
                    history,
                )

            action = reading.action

            # 3) Confirm anything that would spend money.
            if action.requires_confirmation:
                reason = action.confirmation_reason or "this looks like a paid action"
                if self._confirm is None or not self._confirm(reason):
                    self._record(history, index, reading, "halt", "needs_confirmation")
                    return AgentResult(
                        goal,
                        AgentStatus.NEEDS_CONFIRMATION,
                        f"This step needs your OK first: {reason}",
                        history,
                    )

            # 4) Stop if the screen is making no progress.
            signature = reading.signature
            repeated = repeated + 1 if signature == last_signature else 0
            last_signature = signature
            if repeated >= STUCK_LIMIT:
                self._record(history, index, reading, "halt", "no_progress")
                return AgentResult(
                    goal,
                    AgentStatus.STUCK,
                    "The screen stopped changing, so I stopped instead of guessing.",
                    history,
                )

            # 5) Act.
            outcome = self._act(action)
            self._record(
                history, index, reading, action.type.value, outcome, value=action.value
            )
            if outcome == "error:remote":
                return AgentResult(
                    goal,
                    AgentStatus.ERROR,
                    "The TV remote stopped responding.",
                    history,
                )
            self._sleep(self._settle)

        return AgentResult(
            goal,
            AgentStatus.MAX_STEPS,
            f"Reached the {self._max_steps}-step limit without finishing.",
            history,
        )

    def _act(self, action) -> str:
        try:
            if action.type is ActionType.KEY:
                if not action.value:
                    return "skip:no_key"
                return "ok" if self._remote.send_key(action.value) else "no_effect"
            if action.type is ActionType.LAUNCH_APP:
                if not action.value:
                    return "skip:no_app"
                return "ok" if self._remote.launch_app(action.value) else "no_effect"
            if action.type is ActionType.WAIT:
                return "wait"
            return "skip"
        except VidaaManualError as exc:
            LOGGER.warning("TV action rejected: %s", exc)
            return "error:rejected"
        except OSError as exc:
            LOGGER.warning("TV remote error: %s", exc)
            return "error:remote"

    def _record(
        self,
        history: list[StepRecord],
        index: int,
        reading: ScreenReading,
        action_type: str,
        outcome: str,
        *,
        value: str | None = None,
    ) -> None:
        record = StepRecord(
            index=index,
            screen=reading.screen,
            app=reading.app,
            highlighted=reading.highlighted,
            screen_class=reading.screen_class.value,
            action_type=action_type,
            action_value=value,
            outcome=outcome,
        )
        history.append(record)
        if self._on_step is not None:
            try:
                self._on_step(record)
            except Exception:
                LOGGER.debug("on_step callback raised", exc_info=True)
