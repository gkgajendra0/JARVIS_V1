"""One operator goal: look, let the brain decide, act through governed steps.

The loop keeps going in the background while the owner talks. The owner's
words arrive as steering notes (read before the next decision), as the answer
to a question the operator asked, or as stop. "Done" is accepted only when the
evidence the brain names is found on the screen by JARVIS itself (the bench
showed the brain's own word is not enough); otherwise it is reported as done
but unconfirmed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jarvis.authority.spoken_confirmation import is_spoken_no, is_spoken_yes
from jarvis.capabilities.desktop_interact import blocked_term, blocked_terms
from jarvis.operator.brain import BrainError, OperatorBrain, SpendLimitReached
from jarvis.operator.handoff import APP_OPERATIONS, Handoff
from jarvis.operator.lessons import lesson_store, name_in, usable_name

LOGGER = logging.getLogger(__name__)

_REFUSED_CONTROL = "is outside interactive desktop control"
_PRESSES_A_BUTTON = re.compile(r"\b(enter|return|space)\b", re.IGNORECASE)

MAX_STEPS = 30
MAX_SECONDS = 300.0
MAX_ACTIONS_PER_REPLY = 4
ANSWER_WAIT_SECONDS = 60.0
OPENING_WAIT_SECONDS = 20.0  # an opened app that shows no window yet
MAX_CONTROLS_SHOWN = 80
FEW_CONTROLS = 5  # fewer: the app hides itself, so JARVIS also looks
MAX_DONE_RETRIES = 2
MAX_BRAIN_ERRORS = 3

DESKTOP_ACTIONS = frozenset(
    {
        "observe",
        "find",
        "read",
        "click",
        "type",
        "replace_text",
        "select_text",
        "scroll",
        "press_keys",
        "activate",
        "look",
        "click_point",
    }
)
WINDOW_ACTIONS = {
    "close_app": "close",
    "maximize": "maximise",
    "minimize": "minimise",
    "restore": "restore",
}
OWN_ACTIONS = frozenset(
    {"open_app", "pause", "ask_owner", "done", "fail"} | set(WINDOW_ACTIONS)
)
_ARG_NAMES = (
    "app",
    "element",
    "query",
    "role",
    "text",
    "text_origin",
    "keys",
    "direction",
    "point",
    "label",
    "mouse",
)

SYSTEM = """You are the JARVIS operator. You carry out the owner's goal on their Windows PC.
You only decide; JARVIS carries out each action through its governed hands and tells you the result.
Reply with ONE JSON object: {"thought":"one short line","actions":[1 to 4 actions in order]}.
Use several actions only when you are sure of the screens in between (e.g. press_keys CTRL+L, type, press_keys ENTER).

Actions:
- {"action":"open_app","app":"Google Chrome"}  open an installed app, or bring it to the front if it is already open.
  Work in an app only after opening it this way. The next actions work in the app opened last.
  Add "called":"fifa" with the owner's own word for the app when it differs from the installed name.
- {"action":"close_app","app":"EA SPORTS FC 26","called":"fifa"}  close an app. Also "maximize", "minimize" and
  "restore" for its window. Use the INSTALLED name. Only when the goal asks for it.
- {"action":"observe"}  list the controls of the app's window (refs such as "r12"). JARVIS observes after every
  change and shows you the result, so you rarely need this.
- {"action":"find","query":"Search","role":"textbox"}  find controls by words.
- {"action":"click","element":"r12"}  click a control by its ref from the CURRENT screen. Never invent refs.
- {"action":"type","text":"hello","text_origin":"dictated"}  type at the cursor (or "element":"r3" to type into
  that field). text_origin "dictated" when the owner said the exact words, "generated" when you composed them.
- {"action":"replace_text","element":"r3","text":"..."}  replace a field's whole text.
- {"action":"press_keys","keys":"CTRL+T"}  one chord: CTRL+T new tab, CTRL+L address bar, CTRL+F search,
  CTRL+W close tab, CTRL+TAB next tab, ENTER, ESCAPE, TAB, arrows, BACKSPACE.
- {"action":"scroll","element":"r5","direction":"down"}
- {"action":"look"}  a picture of the window plus the text read from it; JARVIS also looks by itself when the
  app hides its controls.
- {"action":"click_point","point":"y,x","label":"exact words written on it"}  click a spot in the LATEST picture,
  point on a 0-1000 scale of the picture (y first). For an icon without words, label = what it is.
- {"action":"pause","seconds":2}  wait for something to load.
- {"action":"ask_owner","question":"..."}  only when the goal is truly ambiguous (two people with that name).
- {"action":"done","summary":"what was achieved","evidence":"exact words now visible on screen that prove it"}
- {"action":"fail","reason":"why it cannot be done"}

Rules:
- Prefer shortcuts and typing over hunting for buttons. To open a chat, contact or file: use the app's search,
  then CLICK the result (click, or click_point on the picture). In chat apps (WhatsApp) ENTER sends a
  message, so never press ENTER to pick a search result there; ENTER only to send the goal's message.
- Sending, saving, deleting and closing tabs need the owner's yes: JARVIS asks them itself when you do it.
  Never ask for that yourself, and never send or post anything the goal did not ask for.
- Never type passwords, never pay, sign in, install or change settings. If the goal is one of these, fail and
  say it is JARVIS's own safety rule. Never blame the PC, Windows or administrator rights unless the screen
  says so. Never try another way to a button JARVIS refused.
- If an action failed, read why and try another way; after 3 failed ways, fail with the reason.
- OWNER SAID lines are the owner speaking during the task: follow them; they change or narrow the goal.
  OWNER SAID TO JARVIS lines may be about something else that JARVIS handles itself (closing an app,
  a question): do not undo it. If the goal is already achieved, finish with done; never reopen an
  app the owner asked to close.
- The summary, reason and question are spoken aloud: one plain sentence of at most 15 words.
- Say done only when the screen shows the goal is achieved; "evidence" must be words JARVIS can find on screen
  (a window title, a chat name, the typed text), not your own description."""


@dataclass(slots=True)
class Screen:
    text: str
    image: tuple[str, bytes] | None = None
    seen: str = ""  # everything readable, for checking evidence


@dataclass(slots=True)
class OperatorReport:
    goal: str
    state: str = "running"  # running, waiting, done, unconfirmed, failed, stopped
    summary: str = ""
    question: str = ""
    steps: int = 0
    brain_calls: int = 0
    cost_usd: float = 0.0
    started: float = field(default_factory=time.monotonic)
    seconds: float = 0.0

    def finished(self) -> bool:
        return self.state in {"done", "unconfirmed", "failed", "stopped"}


# Says it to the owner; False: they did not hear it.
Announce = Callable[[str], Awaitable[bool | None]]


def parse_actions(text: str) -> tuple[str, list[dict[str, Any]]]:
    raw = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    else:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("no JSON object")
        raw = raw[start : end + 1]
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise TypeError("not a JSON object")
    actions = value.get("actions")
    if actions is None and "action" in value:
        actions = [value]
    if not isinstance(actions, list) or not actions:
        raise ValueError("no actions")
    out = []
    for item in actions[:MAX_ACTIONS_PER_REPLY]:
        name = item.get("action") if isinstance(item, dict) else None
        if name not in DESKTOP_ACTIONS | OWN_ACTIONS:
            raise ValueError(f"unknown action {name!r}")
        out.append(item)
    return str(value.get("thought") or "")[:160], out


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(text).casefold()).split())


def evidence_seen(evidence: str, seen: str) -> bool:
    """The evidence words are on screen: exactly, or (OCR misreads a word or
    two) at least 3 of every 4 words of a 3+ word evidence appear."""

    if not evidence:
        return False
    if f" {evidence} " in f" {seen} ":
        return True
    words = evidence.split()
    if len(words) < 3:
        return False
    present = set(seen.split())
    return sum(word in present for word in words) * 4 >= len(words) * 3


def _read_image(path: str) -> tuple[str, bytes] | None:
    if not path:
        return None
    try:
        file = Path(path)
        data = file.read_bytes()
    except OSError:
        return None
    mime = "image/jpeg" if file.suffix.casefold() in {".jpg", ".jpeg"} else "image/png"
    return mime, data


class OperatorTask:
    def __init__(
        self,
        goal: str,
        brain: OperatorBrain,
        steps,
        *,
        announce: Announce,
        max_steps: int = MAX_STEPS,
        max_seconds: float = MAX_SECONDS,
        answer_wait_seconds: float = ANSWER_WAIT_SECONDS,
        handoff: Handoff | None = None,
        window_wait_seconds: float = 75.0,
        expect: Callable[[list[str]], None] | None = None,
    ) -> None:
        self._expect = expect or (lambda _sentences: None)
        self.goal = goal
        self.report = OperatorReport(goal=goal)
        self._brain = brain
        self._steps = steps
        self._announce = announce
        self._max_steps = max_steps
        self._max_seconds = max_seconds
        self._answer_wait = answer_wait_seconds
        self._notes: list[str] = []
        self._owner_said: list[str] = []
        self._heard: list[str] = []
        self._thought = ""
        self._answer: asyncio.Future | None = None
        # Until the owner heard the question, nothing they say answers it (owner
        # PC, 26 Dec: "are you working on something?" was taken as the answer).
        self._question_heard = False
        self.asked_at = 0.0  # wall clock of the open question
        self._stopped = False
        self._done_misses = 0
        self._brain_errors = 0
        self._handoff = handoff
        self._names_shown = False
        self._names = ""
        self._opened: dict[str, tuple[str, str]] = {}  # name said -> app
        self._window_proof = ""  # the last step: a window change JARVIS verified
        self._window_wait = window_wait_seconds
        self._shown_app = ""  # the app opened last, its window verified
        self._steered: list[str] = []
        self._refused_control = ""  # the button JARVIS's rule last refused
        self._worked_in_app = False  # clicked or typed: needs its own evidence

    # -- owner input ---------------------------------------------------------

    def steer(self, words: str) -> None:
        words = " ".join(str(words).split())[:500]
        if words and words not in self._owner_said:
            self._owner_said.append(words)
            self._steered.append(words.split(" (meaning: ", 1)[0])
            for heard in list(self._heard):
                if heard in words:
                    self._heard.remove(heard)
            LOGGER.info("Operator steered by the owner")

    def heard(self, words: str) -> None:
        """Something the owner said to JARVIS while this task runs (context)."""

        words = " ".join(str(words).split())[:500]
        if words and words not in self._owner_said and words not in self._heard:
            self._heard.append(words)

    def stop(self) -> None:
        self._stopped = True
        self._steps.stop()
        if self._answer is not None and not self._answer.done():
            self._answer.set_result(None)

    def waiting_for_answer(self) -> bool:
        """A question the owner heard is open."""

        return (
            self._answer is not None
            and not self._answer.done()
            and self._question_heard
        )

    def question_heard(self) -> None:
        self._question_heard = True

    def answer(self, words: str) -> bool:
        """The owner's reply to the operator's question; False if none was asked."""

        if not self.waiting_for_answer():
            return False
        self._answer.set_result(" ".join(str(words).split())[:500])
        return True

    async def _ask_owner(self, question: str) -> str | None:
        loop = asyncio.get_running_loop()
        self._answer = loop.create_future()
        self.report.state, self.report.question = "waiting", question
        # Same clock and microsecond rounding as a turn's ``accepted_at``: with
        # time.time() an answer in the same clock tick could look older than the
        # question on Windows and be ignored.
        self.asked_at = datetime.now(UTC).timestamp()
        self._question_heard = False
        if await self._announce(question) is not False:
            self._question_heard = True
        try:
            return await asyncio.wait_for(self._answer, self._answer_wait)
        except TimeoutError:
            return None
        finally:
            self._answer = None
            self.report.question = ""
            if not self.report.finished():
                self.report.state = "running"

    # -- the loop ------------------------------------------------------------

    async def run(self) -> OperatorReport:
        try:
            await self._loop()
        except SpendLimitReached as exc:
            await self._finish("failed", f"I stopped: {exc}.")
        except Exception as exc:
            LOGGER.exception("Operator task crashed")
            await self._finish(
                "failed", f"I could not finish that: {type(exc).__name__}."
            )
        finally:
            self.report.seconds = time.monotonic() - self.report.started
            self._steps.stop()
        return self.report

    async def _finish(self, state: str, summary: str) -> None:
        if self.report.finished():
            return
        self.report.state, self.report.summary = state, summary
        if state == "done":
            for called, (app_id, display) in self._opened.items():
                self._learn(called, app_id, display, confirmed=False)
        LOGGER.info(
            "Operator finished | state=%s | steps=%s | brain_calls=%s | cost_usd=%.4f",
            state,
            self.report.steps,
            self.report.brain_calls,
            self.report.cost_usd,
        )
        if state != "stopped":
            await self._announce(summary)

    def _over_budget(self) -> bool:
        return (
            self.report.steps >= self._max_steps
            or time.monotonic() - self.report.started > self._max_seconds
        )

    # -- app names: what the owner said, and what was learned --------------------

    def _words(self) -> str:
        """The owner's own words, never JARVIS's reading of them."""

        if self._handoff is not None:
            return self._handoff.said
        # The service joins the goal into one line, so no line break is left.
        return self.goal.split("(JARVIS understood", 1)[0].strip()

    async def _prepare(self) -> None:
        store = lesson_store()
        for lesson in store.matching(self._words())[:3] if store else ():
            self._notes.append(
                f"LEARNED EARLIER: when the owner says {lesson.name!r} they mean the "
                f"installed app {lesson.display_name!r}"
            )
        if self._handoff is not None:
            self._notes.append(
                f"The quick command to {APP_OPERATIONS[self._handoff.operation]} the app "
                "could not find it. Work out which app the owner means, then do it."
            )
            await self._show_names()

    async def _show_names(self) -> None:
        if self._names_shown:
            return
        self._names_shown = True
        names = await self._steps.installed_names()
        if names:
            self._names = "INSTALLED APPS: " + "; ".join(names)

    def _called(self, action: dict[str, Any]) -> str:
        """The owner's word for the app, only if they really said it."""

        for name in (
            str(action.get("called") or ""),
            self._handoff.name if self._handoff is not None else "",
        ):
            if usable_name(name) and name_in(name, self._words()):
                return name
        return ""

    def _learn(
        self, called: str, app_id: str, display: str, *, confirmed: bool
    ) -> None:
        store = lesson_store()
        if store is not None and called and not name_in(called, display):
            store.learn(
                called, app_id=app_id, display_name=display, confirmed=confirmed
            )

    async def _asked_to_close(self, app_id: str) -> bool:
        """A plain close command in the owner's words that clearly names this app."""

        from jarvis.voice.hands_canonical_commands import parse_canonical_command

        for words in (self._words(), *self._steered):
            command = parse_canonical_command(words)
            if (
                command is not None
                and command.kind == "action"
                and command.operation == "close_app"
                and await self._steps.names_app(words, app_id)
            ):
                return True
        return False

    async def _wait_shown(
        self, app_id: str, display: str, longest: float = math.inf
    ) -> bool:
        """Watch for a started app's window without asking the brain each time."""

        limit = min(self._window_wait, longest)
        deadline = time.monotonic() + limit
        while not self._stopped and not self._owner_said:
            if await self._steps.shown(app_id, display):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(min(1.0, limit))
        return False

    async def _window(self, name: str, action: dict[str, Any]) -> bool:
        """Close or resize an app the owner named, or ask them first."""

        verb = WINDOW_ACTIONS[name]
        found = await self._steps.installed(str(action.get("app") or ""))
        if found is None:
            await self._show_names()
            self._notes.append(
                f"{name} {action.get('app')}: that is not one installed app; use an "
                "exact name from INSTALLED APPS"
            )
            return False
        app_id, display = found
        called = self._called(action)
        confirmed = False
        if name == "close_app" and not await self._asked_to_close(app_id):
            # Closing can lose work: an app the owner did not clearly name is
            # closed only on their own yes.
            self._expect([f"{display} is closed."])
            words = await self._ask_owner(f"Should I close {display}?")
            if self._stopped:
                return False
            if not (words and is_spoken_yes(words)):
                if words and not is_spoken_no(words):
                    self._owner_said.append(words)
                    self._notes.append(f"close {display}: NOT DONE - no yes")
                    return False
                await self._finish("stopped", "")
                await self._announce(f"Okay, I left {display} open.")
                return False
            confirmed = True
        result = await self._steps.window(name, display)
        self._note(name, result, detail=display)
        if not result.get("ok"):
            return False
        self._learn(called, app_id, display, confirmed=confirmed)
        done = {
            "close": "closed",
            "maximise": "maximised",
            "minimise": "minimised",
            "restore": "restored",
        }[verb]
        self._window_proof = f"{display} is {done}."
        if self._handoff is not None and self._handoff.operation in {
            name,
            f"{name}_window",
        }:
            await self._finish("done", self._window_proof)
        return True

    async def _loop(self) -> None:
        await self._prepare()
        screen = await self._look()
        while not self._stopped:
            if self._over_budget():
                await self._finish(
                    "failed",
                    "I could not finish that in time; tell me how to continue.",
                )
                return
            for words in self._owner_said:
                self._notes.append(f"OWNER SAID: {words}")
            for words in self._heard:
                self._notes.append(
                    f"OWNER SAID TO JARVIS (JARVIS may already be handling it): {words}"
                )
            self._owner_said.clear()
            self._heard.clear()
            prompt = (
                f"GOAL (the owner's words): {self.goal}\n\nDONE SO FAR:\n"
                + ("\n".join(self._notes[-16:]) or "(nothing yet)")
                + (f"\n\n{self._names}" if self._names else "")
                + f"\n\nCURRENT SCREEN:\n{screen.text}"
            )
            try:
                reply = await asyncio.to_thread(
                    self._brain.ask, SYSTEM, prompt, screen.image
                )
            except SpendLimitReached:
                raise
            except BrainError as exc:
                self._brain_errors += 1
                LOGGER.warning("Operator brain error: %s", str(exc)[:200])
                if self._brain_errors >= MAX_BRAIN_ERRORS:
                    await self._finish(
                        "failed", "My planning service is not answering right now."
                    )
                    return
                await asyncio.sleep(1.0)
                continue
            self.report.brain_calls += 1
            self.report.cost_usd += reply.cost_usd
            try:
                thought, actions = parse_actions(reply.text)
            except (TypeError, ValueError) as exc:
                self._notes.append(f"(your last reply was unusable: {exc})")
                continue
            LOGGER.info("Operator decided | %s | actions=%s", thought, len(actions))
            self._thought = thought
            for action in actions:
                if self._stopped:
                    return
                outcome = await self._do(action, screen)
                if self.report.finished():
                    return
                if outcome is False:
                    break
                if isinstance(outcome, Screen):
                    screen = outcome
            if self._stopped:
                return
            screen = await self._look()

    # -- one action ------------------------------------------------------------

    async def _do(self, action: dict[str, Any], screen: Screen) -> bool | Screen:
        """True: go on with the next action; False: decide again; Screen: a picture."""

        name = action["action"]
        self.report.steps += 1
        if name == "done":
            return await self._done(action)
        if name == "fail":
            await self._finish(
                "failed", str(action.get("reason") or "I could not do that.")[:300]
            )
            return False
        if name == "pause":
            await asyncio.sleep(min(max(float(action.get("seconds") or 1), 0.2), 5.0))
            return True
        if name == "ask_owner":
            question = str(action.get("question") or "").strip()[:300]
            if not question:
                return False
            words = await self._ask_owner(question)
            if self._stopped:
                return False
            self._notes.append(
                f"YOU ASKED: {question} | OWNER ANSWERED: {words}"
                if words
                else f"YOU ASKED: {question} | no answer; do not ask again"
            )
            return False
        if name in WINDOW_ACTIONS:
            return await self._window(name, action)
        self._window_proof = ""
        if name == "open_app" and (
            self._handoff is not None and self._handoff.operation == "close_app"
        ):
            self._notes.append("open_app: NOT DONE - the owner asked to close an app")
            return False
        if name == "open_app":
            result = await self._steps.open_app(str(action.get("app") or ""))
            opened = result.get("opening") or result.get("started")
            shown = opened[1] if opened else result.get("ok") and result.get("app")
            if shown:
                # Its window takes a while: time to record what comes next.
                self._expect(
                    [
                        f"{shown} is open.",
                        f"Should I close {shown}?",
                        f"{shown} is closed.",
                    ]
                )
            if result.get("opening"):
                app_id, display = result["opening"]
                LOGGER.info("Operator waits for the opened app's window")
                if await self._wait_shown(app_id, display, OPENING_WAIT_SECONDS):
                    front = await self._steps.step(
                        {"action": "activate", "app": display}
                    )
                    if front.get("ok"):
                        result.pop("note", None)
            if result.get("started"):
                app_id, display = result["started"]
                LOGGER.info("Operator waits for the started app's window")
                if await self._wait_shown(app_id, display):
                    result = {
                        "ok": True,
                        "status": "succeeded",
                        "app": display,
                        "app_id": app_id,
                    }
            self._note(name, result, detail=str(action.get("app") or ""))
            if result.get("ok"):
                called = self._called(action)
                self._shown_app = str(result["app"])
                if called and result.get("app_id"):
                    self._opened[called] = (result["app_id"], str(result["app"]))
                if self._handoff is not None and (
                    self._handoff.operation in {"open_app", "focus_window"}
                ):
                    await self._finish("done", f"{result['app']} is open.")
            elif result.get("status") in {"invalid", "failed"}:
                # Show the real names instead of letting the brain guess them.
                await self._show_names()
            return bool(result.get("ok"))
        if name not in {"observe", "find", "read", "look", "activate"}:
            self._worked_in_app = True
        args = {"action": name}
        for key in _ARG_NAMES:
            value = action.get(key)
            if value not in (None, ""):
                args[key] = str(value)
        if self._refused_control and (
            name == "click_point"
            or (name == "press_keys" and _PRESSES_A_BUTTON.search(args.get("keys", "")))
        ):
            # A refused button must not be pressed with the keyboard instead
            # (owner PC, 26 Dec: DOWN, ENTER opened the "Uninstall" question).
            self._notes.append(
                f"{name}: NOT DONE - JARVIS's safety rule refused "
                f"{self._refused_control!r}; no other way to it is allowed"
            )
            return False
        result = await self._steps.step(args)
        if _REFUSED_CONTROL in str(result.get("reason") or ""):
            return await self._refused(result)
        if result.get("ok") and name in {"click", "open_app"}:
            self._refused_control = ""
        if result.get("status") == "confirmation_required":
            result = await self._confirm(args, result)
            if result is None:
                return False
        self._note(name, result, detail=args.get("keys") or args.get("element") or "")
        if name == "look" and result.get("ok"):
            return self._screen_from_look(result)
        if name == "click_point" and result.get("image"):
            return self._screen_from_look(result)
        return bool(result.get("ok"))

    async def _refused(self, result: dict[str, Any]) -> bool:
        """JARVIS's own rule keeps this button for the owner: say exactly that."""

        reason = str(result["reason"])
        control = reason.split(_REFUSED_CONTROL)[0].rsplit(":", 1)[-1].strip(" '\"")
        self._refused_control = control[:60] or "this button"
        self._notes.append(
            f"REFUSED: JARVIS's own safety rule keeps {self._refused_control!r} for "
            "the owner. It is not a PC setting and not about administrator rights"
        )
        LOGGER.info("Operator refused by JARVIS's rule | %s", self._refused_control)
        if blocked_term(self._refused_control) in blocked_terms(self.goal):
            # The refused button is the goal itself: nothing else can help.
            await self._finish(
                "failed",
                f"My own safety rule does not let me press {self._refused_control}. "
                "Please press it yourself.",
            )
        return False

    async def _confirm(
        self, args: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any] | None:
        summary = str(result.get("confirm") or args["action"])
        why = self._thought.strip().rstrip(".")
        # Say why, so "press Enter" is not heard as "send" (owner PC test 24 Dec).
        question = f"Should I {summary}?" + (f" I want to: {why}." if why else "")
        words = await self._ask_owner(question)
        if self._stopped:
            return None
        if words and is_spoken_yes(words):
            return await self._steps.confirmed(args, words)
        self._steps.declined()
        if words and not is_spoken_no(words):
            # Not a yes or a no: the owner said something else; treat it as
            # steering for the next decision.
            self._owner_said.append(words)
            self._notes.append(
                f"{args['action']}: NOT DONE - the owner did not say yes"
            )
            return None
        await self._finish("stopped", "")
        await self._announce("Okay, I won't.")
        return None

    def _note(self, name: str, result: dict[str, Any], *, detail: str = "") -> None:
        status = str(
            result.get("status") or ("succeeded" if result.get("ok") else "failed")
        )
        line = f"{name} {detail}".strip() + f": {status}"
        reason = result.get("reason") or result.get("guidance")
        if not result.get("ok") and reason:
            line += f" - {str(reason)[:200]}"
        if result.get("app"):
            line += f" (in {result['app']})"
        self._notes.append(line)
        LOGGER.info("Operator step | %s", line[:240])

    def _screen_from_look(self, result: dict[str, Any]) -> Screen:
        lines = list(result.get("text_lines") or ())[:60]
        text = (
            "A PICTURE of the window is attached (use click_point on it). Text read from it, "
            "top to bottom:\n" + "\n".join(str(line) for line in lines)
        )
        return Screen(
            text, _read_image(str(result.get("image") or "")), " ".join(lines)
        )

    async def _look(self) -> Screen:
        """What the brain sees: open windows, the app's controls, a picture if hidden."""

        parts: list[str] = []
        seen: list[str] = []
        windows = await self._steps.step({"action": "list_windows"})
        if windows.get("ok"):
            parts.append("OPEN WINDOWS:")
            for item in windows.get("windows") or ():
                mark = "  <- in front" if item.get("active") else ""
                parts.append(
                    f"- {item.get('app')} | {str(item.get('title'))[:90]}{mark}"
                )
                seen.append(str(item.get("title") or ""))
        context = self._steps.desktop.context
        if context.current() is None and context.recently_opened() is None:
            return Screen("\n".join(parts) or "(no windows)", None, " ".join(seen))
        observed = await self._steps.step({"action": "observe"})
        controls = list(observed.get("controls") or ())
        if observed.get("ok"):
            parts.append(
                f"\nWORKING IN: {observed.get('app')} | window: {observed.get('window')}"
            )
            seen.append(str(observed.get("window") or ""))
            parts.append(f"CONTROLS ({len(controls)} shown):")
            for item in controls[:MAX_CONTROLS_SHOWN]:
                parts.append(json.dumps(item, ensure_ascii=False))
                seen.append(f"{item.get('name', '')} {item.get('value', '')}")
        else:
            parts.append(
                f"\n(observe failed: {observed.get('reason') or observed.get('status')})"
            )
        image = None
        if observed.get("ok") and (
            len(controls) < FEW_CONTROLS or not observed.get("coverage_complete", True)
        ):
            look = await self._steps.step({"action": "look"})
            if look.get("ok"):
                picture = self._screen_from_look(look)
                parts.append("\n" + picture.text)
                image = picture.image
                seen.append(picture.seen)
        return Screen("\n".join(parts), image, " ".join(seen))

    async def _done(self, action: dict[str, Any]) -> bool:
        if self._owner_said:
            # Said while this was being finished: do it before reporting done.
            self._notes.append("done: WAIT - the owner just asked for more")
            return False
        if self._window_proof and not self._worked_in_app:
            # Verified by Windows itself; a closed window leaves nothing to read.
            await self._finish("done", self._window_proof)
            return False
        summary = str(action.get("summary") or "Done.")[:300]
        shown, claim = self._shown_app, str(action.get("evidence") or "")
        if (
            shown
            and not self._worked_in_app
            and usable_name(claim)
            and name_in(claim, shown)
        ):
            # The evidence is only that this app is open, and JARVIS verified
            # that itself; its window title may be written differently ("FC26").
            await self._finish("done", f"{shown} is open.")
            return False
        evidence = _norm(str(action.get("evidence") or ""))
        screen = await self._look()
        if self._owner_said:
            self._notes.append("done: WAIT - the owner just asked for more")
            return False
        if evidence and evidence_seen(evidence, _norm(screen.seen)):
            await self._finish("done", summary)
            return False
        self._done_misses += 1
        if self._done_misses > MAX_DONE_RETRIES:
            await self._finish(
                "unconfirmed",
                f"{summary} I could not confirm it on the screen, please check.",
            )
            return False
        self._notes.append(
            "done: NOT ACCEPTED - JARVIS could not find your evidence "
            f"{action.get('evidence')!r} on the screen; check the screen, finish the goal "
            "or give evidence that is visible"
        )
        return False
