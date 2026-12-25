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
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.authority.spoken_confirmation import is_spoken_no, is_spoken_yes
from jarvis.operator.brain import BrainError, OperatorBrain, SpendLimitReached
from jarvis.operator.outcome import (
    EFFECT_ACTIONS,
    SUBMIT_CONTROL_TERMS,
    Effect,
    EffectLog,
    ScreenLine,
    phrase_on_line,
    retry_allowed,
    screen_fingerprint,
    verify_completion,
)

LOGGER = logging.getLogger(__name__)

MAX_STEPS = 30
MAX_SECONDS = 300.0
MAX_ACTIONS_PER_REPLY = 4
ANSWER_WAIT_SECONDS = 60.0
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
OWN_ACTIONS = frozenset({"open_app", "pause", "ask_owner", "done", "fail"})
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
    "unverified",
)

SYSTEM = """You are the JARVIS operator. You carry out the owner's goal on their Windows PC.
You only decide; JARVIS carries out each action through its governed hands and tells you the result.
Reply with ONE JSON object: {"thought":"one short line","actions":[1 to 4 actions in order]}.
Use several actions only when you are sure of the screens in between (e.g. press_keys CTRL+L, type, press_keys ENTER).

Actions:
- {"action":"open_app","app":"Google Chrome"}  open an installed app, or bring it to the front if it is already open.
  Work in an app only after opening it this way. The next actions work in the app opened last.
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
  point on a 0-1000 scale of the picture (y first). For an icon without words, label = what it does (e.g. "send").
  JARVIS checks what is really at the point; if nothing identifies it, add "unverified":true and the owner is asked.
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
- Never type passwords, never pay, sign in, install or change settings.
- If an action failed, read why and try another way; after 3 failed ways, fail with the reason.
- OWNER SAID lines are the owner speaking during the task: follow them; they change or narrow the goal.
  OWNER SAID TO JARVIS lines may be about something else that JARVIS handles itself (closing an app,
  a question): do not undo it. If the goal is already achieved, finish with done; never reopen an
  app the owner asked to close.
- Say done only when the screen shows the goal is achieved; "evidence" must be words JARVIS can find on screen
  as one NEW line about this task (a window title, a result), not your own description. When something was
  sent or submitted, the evidence is the sent text as it now shows outside the input box. JARVIS checks
  this against its own record of what it did and refuses "done" otherwise.
- If a step's outcome is UNKNOWN, look before anything else; JARVIS repeats it only if the screen shows it
  did not happen."""


@dataclass(slots=True)
class Screen:
    text: str
    image: tuple[str, bytes] | None = None
    seen: str = ""  # everything readable (joined)
    # Each readable line, marked when it is the content of an editable field.
    lines: tuple[ScreenLine, ...] = ()
    app: str = ""
    window: str = ""  # the window's title as JARVIS read it
    # The window has a send/submit control: its text box holds a message to
    # be delivered (decided from the window, not from the goal's language).
    submit_window: bool = False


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


# Returns False when the words could not be spoken to the owner.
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


_INPUT_ROLES = frozenset(
    {"textbox", "document", "text area", "searchbox", "combobox", "edit"}
)
_ACTION_ROLES = frozenset(
    {
        "button",
        "splitbutton",
        "menuitem",
        "link",
        "hyperlink",
        "listitem",
        "tab",
        "tabitem",
    }
)


def evidence_seen(evidence: str, seen: str) -> bool:
    """The evidence as a phrase on one line of ``seen`` (see outcome.py)."""

    return any(phrase_on_line(evidence, line) for line in (seen.splitlines() or [seen]))


def _submit_control(item: dict[str, Any]) -> bool:
    name = _norm(str(item.get("name") or ""))
    role = str(item.get("role") or "").casefold()
    return role in _ACTION_ROLES and any(
        re.search(rf"(?<![a-z]){term}(?![a-z])", name) for term in SUBMIT_CONTROL_TERMS
    )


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
        on_question: Callable[[Any], Any] | None = None,
        speech_position: Callable[[], Any] | None = None,
    ) -> None:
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
        self._on_question = on_question
        self._speech_position = speech_position
        # Set once a question has been spoken: which owner speech may answer
        # it (OperatorService QuestionMark). None: nothing may.
        self.question_mark: Any = None
        self._repeated = False
        self._stopped = False
        self._done_misses = 0
        self._brain_errors = 0
        # Every correction from the owner is a new revision of the task; an
        # action decided under an older revision is never carried out.
        self._revision = 0
        self._baseline: dict[str, int] = {}
        # JARVIS's own record of every step that can change something.
        self._log = EffectLog()
        self._submit_seen = False

    # -- owner input ---------------------------------------------------------

    def steer(self, words: str) -> None:
        words = " ".join(str(words).split())[:500]
        if words and words not in self._owner_said:
            self._owner_said.append(words)
            self._revision += 1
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
        return self._answer is not None and not self._answer.done()

    def answer(self, words: str) -> bool:
        """The owner's reply to the operator's question; False if none was asked."""

        if not self.waiting_for_answer():
            return False
        self._answer.set_result(" ".join(str(words).split())[:500])
        return True

    async def repeat_question(self) -> None:
        """The owner spoke over the question: ask it once more, then only
        speech begun after the repeat answers it."""

        if not self.waiting_for_answer() or self._repeated:
            return
        self._repeated = True
        question = self.report.question
        self.question_mark = None
        asked = self._speech_position() if self._speech_position else None
        spoken = await self._announce(f"Please answer after the question. {question}")
        if self.waiting_for_answer() and spoken is not False and self._on_question:
            self.question_mark = self._on_question(asked)

    async def _ask_owner(self, question: str) -> str | None:
        loop = asyncio.get_running_loop()
        self._answer = loop.create_future()
        self.report.state, self.report.question = "waiting", question
        self.question_mark, self._repeated = None, False
        asked = self._speech_position() if self._speech_position else None
        spoken = await self._announce(question)
        if spoken is not False and self._on_question is not None:
            self.question_mark = self._on_question(asked)
        try:
            return await asyncio.wait_for(self._answer, self._answer_wait)
        except TimeoutError:
            return None
        finally:
            self._answer = None
            self.question_mark = None
            self.report.question = ""
            if not self.report.finished():
                self.report.state = "running"

    # -- the loop ------------------------------------------------------------

    async def run(self) -> OperatorReport:
        try:
            await self._loop()
            if not self.report.finished():
                # Stopped by the owner (or the loop ended): always a final state.
                await self._finish(
                    "stopped" if self._stopped else "failed",
                    "Stopped." if self._stopped else "I could not finish that.",
                )
        except asyncio.CancelledError:
            await self._finish("stopped", "Stopped.")
            raise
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

    async def _loop(self) -> None:
        screen = await self._look()
        for item in screen.lines:
            line = _norm(item.text)
            self._baseline[line] = self._baseline.get(line, 0) + 1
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
            revision = self._revision
            prompt = (
                f"GOAL (the owner's words): {self.goal}\n\nDONE SO FAR:\n"
                + ("\n".join(self._notes[-16:]) or "(nothing yet)")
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
                if self._revision != revision:
                    self._notes.append(
                        "OWNER CORRECTED YOU while you were deciding: the rest of your "
                        "planned actions were NOT done; decide again from the correction"
                    )
                    LOGGER.info("Operator dropped actions decided before a correction")
                    break
                outcome = await self._do(action, screen, revision)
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

    async def _do(
        self, action: dict[str, Any], screen: Screen, revision: int | None = None
    ) -> bool | Screen:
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
        if name == "open_app":
            result = await self._steps.open_app(str(action.get("app") or ""))
            self._note(name, result, detail=str(action.get("app") or ""))
            return bool(result.get("ok"))
        args = {"action": name}
        for key in _ARG_NAMES:
            value = action.get(key)
            if value not in (None, ""):
                args[key] = str(value)
        if name not in EFFECT_ACTIONS:
            result = await self._steps.step(args)
        else:
            result = await self._effect(name, args, screen, revision)
            if result is None:
                return False
        self._note(name, result, detail=args.get("keys") or args.get("element") or "")
        if name == "look" and result.get("ok"):
            return self._screen_from_look(result)
        if name == "click_point" and result.get("image"):
            return self._screen_from_look(result)
        return bool(result.get("ok"))

    def _target_name(self, name: str, args: dict[str, Any]) -> str:
        if name == "click_point":
            return args.get("label", "")
        ref = args.get("element", "")
        controls = getattr(self._steps.desktop.context, "controls", {}) or {}
        control = controls.get(ref) if ref else None
        return str((control or {}).get("name") or ref)

    def _stale(self, revision: int | None, name: str) -> bool:
        if revision is None or revision == self._revision:
            return False
        self._notes.append(
            f"{name}: NOT DONE - the owner corrected the task after you decided it; "
            "decide again from the correction"
        )
        return True

    async def _effect(
        self, name: str, args: dict[str, Any], screen: Screen, revision: int | None
    ) -> dict[str, Any] | None:
        """One step that can change something, through the execution contract."""

        effect = Effect(
            action=name,
            app=screen.app,
            target=self._target_name(name, args),
            payload=args.get("text") or args.get("keys") or "",
            revision=self._revision if revision is None else revision,
            before=screen_fingerprint(screen.lines),
            window=screen.window,
        )
        maybe_done = False
        earlier = self._log.unresolved_unknown(effect.identity)
        if earlier is not None:
            if earlier.consequential:
                # Never repeated: a server may have it even if the screen
                # did not change. The owner decides (review 25 Dec).
                self._notes.append(
                    f"{name}: NOT DONE - this step needed the owner's yes and its outcome "
                    "is UNKNOWN; JARVIS never repeats it"
                )
                return None
            if not retry_allowed(earlier, screen.lines):
                self._notes.append(
                    f"{name}: NOT DONE - the same step before had an UNKNOWN outcome and the "
                    "screen has changed since, so it probably happened; continue from the "
                    "current screen instead of repeating it"
                )
                return None
            earlier.move("not_done")  # JARVIS saw no change: it did not happen
            maybe_done = True
        self._log.add(effect)
        if self._stale(revision, name):
            effect.move("invalidated")
            return None
        effect.move("attempted")
        result = await self._steps.step(args)
        if result.get("status") == "confirmation_required":
            effect.consequential = True
            effect.move("requested")
            result = await self._confirm(
                args, result, maybe_done=maybe_done, revision=revision, screen=screen
            )
            if result is None:
                if effect.state == "requested":
                    effect.move("not_done")
                return None
            effect.move("authorized")
        if (
            result.get("status") == "outcome_unknown"
            or result.get("execution_outcome") == "unknown"
        ):
            effect.move("unknown")
            if effect.consequential:
                place = f' in "{effect.window}"' if effect.window else ""
                await self._finish(
                    "unconfirmed",
                    f"I am not sure whether that went through{place}; please check. "
                    "If it did not, ask me again.",
                )
        elif result.get("ok") and result.get("execution_outcome") not in {
            "not_started",
            "no_effect",
        }:
            effect.move("delivered")
        else:
            effect.move("not_done")
        return result

    async def _confirm(
        self,
        args: dict[str, Any],
        result: dict[str, Any],
        *,
        maybe_done: bool = False,
        revision: int | None = None,
        screen: Screen | None = None,
    ) -> dict[str, Any] | None:
        summary = str(result.get("confirm") or args["action"])
        why = self._thought.strip().rstrip(".")
        # Say why, so "press Enter" is not heard as "send" (owner PC test 24 Dec).
        question = f"Should I {summary}?"
        if screen is not None:
            # What JARVIS itself read, not the planner's description: the owner's
            # yes is the check that it is the right chat or recipient.
            if screen.window:
                question += f' It happens in the window "{screen.window}".'
            if screen.submit_window or self._submit_seen:
                question += " Please check it is the right chat or recipient."
        question += f" I want to: {why}." if why else ""
        if maybe_done:
            question += (
                " My last attempt may already have gone through, so please check first."
            )
        words = await self._ask_owner(question)
        if self._stopped:
            return None
        if words and is_spoken_yes(words):
            # A correction that arrived while the owner was being asked makes
            # this step obsolete, even with a yes.
            if self._stale(revision, args["action"]):
                self._steps.declined()
                return None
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
            text,
            _read_image(str(result.get("image") or "")),
            " ".join(lines),
            tuple(ScreenLine(str(line)) for line in lines),
        )

    async def _look(self) -> Screen:
        """What the brain sees: open windows, the app's controls, a picture if hidden."""

        parts: list[str] = []
        seen: list[str] = []
        lines: list[ScreenLine] = []
        app, submit, window = "", False, ""
        windows = await self._steps.step({"action": "list_windows"})
        if windows.get("ok"):
            parts.append("OPEN WINDOWS:")
            for item in windows.get("windows") or ():
                mark = "  <- in front" if item.get("active") else ""
                parts.append(
                    f"- {item.get('app')} | {str(item.get('title'))[:90]}{mark}"
                )
                seen.append(str(item.get("title") or ""))
                lines.append(ScreenLine(str(item.get("title") or "")))
        context = self._steps.desktop.context
        if context.current() is None and context.recently_opened() is None:
            return Screen(
                "\n".join(parts) or "(no windows)", None, " ".join(seen), tuple(lines)
            )
        observed = await self._steps.step({"action": "observe"})
        controls = list(observed.get("controls") or ())
        if observed.get("ok"):
            parts.append(
                f"\nWORKING IN: {observed.get('app')} | window: {observed.get('window')}"
            )
            seen.append(str(observed.get("window") or ""))
            lines.append(ScreenLine(str(observed.get("window") or "")))
            app = str(observed.get("app") or "")
            window = str(observed.get("window") or "")
            parts.append(f"CONTROLS ({len(controls)} shown):")
            for item in controls[:MAX_CONTROLS_SHOWN]:
                parts.append(json.dumps(item, ensure_ascii=False))
                seen.append(f"{item.get('name', '')} {item.get('value', '')}")
                lines.append(ScreenLine(str(item.get("name") or "")))
                submit = submit or _submit_control(item)
                editable = str(item.get("role") or "").casefold() in _INPUT_ROLES
                if item.get("value") or editable:
                    # An empty input box is recorded too: JARVIS can see it.
                    lines.append(ScreenLine(str(item.get("value") or ""), editable))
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
                lines.extend(picture.lines)
        if submit:
            self._submit_seen = True  # the task touched a window that sends
        return Screen(
            "\n".join(parts), image, " ".join(seen), tuple(lines), app, window, submit
        )

    async def _done(self, action: dict[str, Any]) -> bool:
        summary = str(action.get("summary") or "Done.")[:300]
        evidence = _norm(str(action.get("evidence") or ""))
        screen = await self._look()
        accepted, why = verify_completion(
            goal=self.goal,
            evidence=evidence,
            lines=screen.lines,
            baseline=self._baseline,
            log=self._log,
            submit_window=self._submit_seen or screen.submit_window,
        )
        if accepted:
            delivered, payload = self._log.delivery()
            if delivered is not None and (self._submit_seen or screen.submit_window):
                # Reported from JARVIS's own record: what was sent and where it
                # was sent, never "to <name>" (the screen cannot prove that).
                where = f' in "{delivered.window}"' if delivered.window else ""
                what = f'"{payload}"' if payload else "it"
                summary = f"I sent {what}{where}."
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
            f"done: NOT ACCEPTED - evidence {action.get('evidence')!r}: {why}; check the "
            "screen, finish the goal, or give words on screen that newly prove it"
        )
        return False
