"""Operator bench: measure which brain and mode can run the owner's PC tasks.

Owner decision 24 Dec 2026: before JARVIS gets a background "operator" (one
agent that takes a goal such as "message X on WhatsApp" and does every step),
measure on the owner's PC which brain does it reliably, how fast, and at what
cost. This tool is that measurement. It is a standalone lab tool: it never
changes the JARVIS runtime, its memory or its settings.

Two modes:

* ``step``: look -> ask the brain -> act -> look again, until the brain says
  done. The brain sees the screen at every step (more calls, more accurate).
* ``plan``: ask the brain once for the whole plan (no screen detail), carry it
  out locally by finding each named control in the accessibility tree, and ask
  again only when a step cannot be found (fewer calls, cheaper).

Eyes and hands are JARVIS's own HCU desktop engine (accessibility tree, click,
type, keys); apps open through the Windows AppsFolder catalogue. The brain only
decides. What leaves the PC: the task text, window titles and the names of the
controls in the active window (and a screenshot only with ``--screenshot``).
Nothing is saved to JARVIS memory; the results file holds task ids, timings,
token counts and cost, never screen text.

Safety: Enter, Ctrl+S/P, and clicks on Send/Submit/Delete-style controls run
only after the owner types ``y`` in this console. Payment, sign-in, password,
settings, install and power controls are refused outright.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import statistics
import sys
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

MAX_STEPS = 20
MAX_REPLANS = 2
MAX_ACTIONS_PER_REPLY = 4
MAX_CONTROLS = 120
MAX_WINDOWS = 15
BRAIN_TIMEOUT_SECONDS = 45.0
TASKS_PER_MONTH = 600  # 20 tasks a day, for the monthly estimate
_ROOT = Path(__file__).resolve().parent
DEFAULT_TASKS = _ROOT / "tasks.json"

# USD per million tokens (input, output). Checked 24 Dec 2026 from the
# providers' pricing pages; Gemini 3.8 Flash doubles on 1 Jan 2027.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gemini-3.5-flash-lite": (0.30, 2.50),
}
GEMINI_INTRO_PRICES = {"gemini-3.8-flash": (0.75, 3.75)}
GEMINI_INTRO_END = datetime(2027, 1, 1, tzinfo=UTC)
CLAUDE_HAIKU_LONG = (0.50, 2.50)  # Haiku 5.5 prompts over 100k tokens

BRAINS: dict[str, tuple[str, str, str]] = {
    # name: (provider, model, credential env)
    "gemini-flash": ("gemini", "gemini-3.8-flash", "JARVIS_GEMINI_PAID_API_KEY"),
    "gemini-flash-free": ("gemini", "gemini-3.8-flash", "GOOGLE_API_KEY"),
    "gemini-pro": ("gemini", "gemini-3.1-pro-preview", "JARVIS_GEMINI_PAID_API_KEY"),
    "claude-haiku": ("anthropic", "claude-haiku-5-5", "ANTHROPIC_API_KEY"),
    "claude-sonnet": ("anthropic", "claude-sonnet-5-5", "ANTHROPIC_API_KEY"),
    "claude-opus": ("anthropic", "claude-opus-5-5", "ANTHROPIC_API_KEY"),
}

# Tab and window chords JARVIS's editing allowlist does not carry; none of
# them sends, saves or deletes anything.
EXTRA_CHORDS = frozenset(
    {
        ("CTRL", "T"),
        ("CTRL", "W"),
        ("CTRL", "N"),
        ("CTRL", "R"),
        ("CTRL", "TAB"),
        ("CTRL", "SHIFT", "TAB"),
        ("CTRL", "SHIFT", "T"),
        ("F5",),
    }
)

# Fewer visible buttons and fields than this: the app hides its controls.
MIN_VISIBLE_CONTROLS = 5
BUTTON_ROLES = frozenset({"button", "splitbutton", "menuitem"})
INPUT_ROLES = frozenset({"textbox", "edit", "searchbox", "combobox", "document"})

# Windows the operator never types into: the console running this test.
TERMINAL_TERMS = (
    "windowsterminal",
    "windows terminal",
    "powershell",
    "cmd.exe",
    "conhost",
)

ACTION_NAMES = (
    "open_app",
    "click_at",
    "focus_window",
    "click",
    "type",
    "replace_text",
    "press_keys",
    "scroll",
    "wait",
    "done",
    "fail",
)


# -- brains -------------------------------------------------------------------


@dataclass(slots=True)
class BrainReply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0


class Brain(Protocol):
    name: str
    model: str
    free: bool

    def ask(
        self, system: str, text: str, image: tuple[str, bytes] | None
    ) -> BrainReply: ...


class BrainError(RuntimeError):
    pass


def _retrying(call: Callable[[], BrainReply], *, attempts: int = 2) -> BrainReply:
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return call()
        except BrainError as exc:
            last = exc
            if not re.search(
                r"\b(429|500|502|503|504|overload|unavailable|demand)",
                str(exc),
                re.IGNORECASE,
            ):
                raise
            time.sleep(2.0 * (attempt + 1))
    raise BrainError(str(last))


class GeminiBrain:
    def __init__(self, name: str, model: str, api_key: str, *, free: bool) -> None:
        from google import genai

        self.name, self.model, self.free = name, model, free
        self._client = genai.Client(api_key=api_key)

    def ask(
        self, system: str, text: str, image: tuple[str, bytes] | None
    ) -> BrainReply:
        from google.genai import types

        parts: list[Any] = [types.Part.from_text(text=text)]
        if image is not None:
            parts.append(types.Part.from_bytes(data=image[1], mime_type=image[0]))
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            max_output_tokens=2048,
            thinking_config=types.ThinkingConfig(thinking_level="low"),
            http_options=types.HttpOptions(timeout=int(BRAIN_TIMEOUT_SECONDS * 1000)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True
            ),
        )
        if "lite" in self.model:
            config.thinking_config = None

        def call() -> BrainReply:
            started = time.perf_counter()
            try:
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=[types.Content(role="user", parts=parts)],
                    config=config,
                )
            except Exception as exc:
                raise BrainError(f"gemini: {exc}") from exc
            usage = response.usage_metadata
            out = int(getattr(usage, "candidates_token_count", 0) or 0)
            out += int(getattr(usage, "thoughts_token_count", 0) or 0)
            return BrainReply(
                text=response.text or "",
                input_tokens=int(getattr(usage, "prompt_token_count", 0) or 0),
                output_tokens=out,
                seconds=time.perf_counter() - started,
            )

        return _retrying(call)


class ClaudeBrain:
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, name: str, model: str, api_key: str, *, client=None) -> None:
        import httpx

        self.name, self.model, self.free = name, model, False
        self._key = api_key
        self._http = client or httpx.Client(timeout=BRAIN_TIMEOUT_SECONDS)

    def ask(
        self, system: str, text: str, image: tuple[str, bytes] | None
    ) -> BrainReply:
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        if image is not None:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": image[0],
                        "data": base64.b64encode(image[1]).decode("ascii"),
                    },
                }
            )
        body = {
            "model": self.model,
            "max_tokens": 1024,
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        headers = {
            "x-api-key": self._key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        def call() -> BrainReply:
            started = time.perf_counter()
            try:
                response = self._http.post(self.URL, json=body, headers=headers)
            except Exception as exc:
                raise BrainError(f"claude: {exc}") from exc
            if response.status_code != 200:
                raise BrainError(
                    f"claude {response.status_code}: {response.text[:300]}"
                )
            data = response.json()
            usage = data.get("usage") or {}
            reply = "".join(
                part.get("text", "")
                for part in data.get("content") or ()
                if part.get("type") == "text"
            )
            return BrainReply(
                text=reply,
                input_tokens=int(usage.get("input_tokens") or 0)
                + int(usage.get("cache_read_input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                seconds=time.perf_counter() - started,
            )

        return _retrying(call)


def build_brain(
    name: str, env: dict[str, str] | None = None, *, model: str = ""
) -> Brain:
    env = dict(os.environ if env is None else env)
    if name not in BRAINS:
        raise SystemExit(f"unknown brain {name!r}; choose from {', '.join(BRAINS)}")
    provider, default_model, key_env = BRAINS[name]
    model = model.strip() or default_model
    key = (env.get(key_env) or "").strip()
    if not key and provider == "gemini" and key_env != "GOOGLE_API_KEY":
        raise SystemExit(
            f"{name} needs {key_env} (a paid Gemini key); use gemini-flash-free for the free key"
        )
    if not key:
        raise SystemExit(f"{name} needs the environment variable {key_env}")
    if provider == "gemini":
        return GeminiBrain(name, model, key, free=key_env == "GOOGLE_API_KEY")
    return ClaudeBrain(name, model, key)


def cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    free: bool,
    calls: int = 1,
    now: datetime | None = None,
) -> float:
    if free:
        return 0.0
    price = PRICES.get(model)
    if price is None:
        return 0.0
    now = now or datetime.now(UTC)
    if model in GEMINI_INTRO_PRICES and now < GEMINI_INTRO_END:
        price = GEMINI_INTRO_PRICES[model]
    if model == "claude-haiku-5-5" and calls and input_tokens / calls > 100_000:
        price = CLAUDE_HAIKU_LONG
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


# -- parsing ------------------------------------------------------------------


def parse_reply(text: str) -> dict[str, Any]:
    """The JSON object in a brain reply (code fences and prose tolerated)."""

    raw = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    else:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("the brain did not reply with a JSON object")
        raw = raw[start : end + 1]
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise TypeError("the brain reply is not a JSON object")
    return value


def reply_actions(reply: dict[str, Any]) -> list[dict[str, Any]]:
    actions = reply.get("actions")
    if actions is None and "action" in reply:
        actions = [reply]
    if not isinstance(actions, list) or not actions:
        raise ValueError("the brain reply has no actions")
    out = []
    for item in actions[:MAX_ACTIONS_PER_REPLY]:
        if not isinstance(item, dict) or item.get("action") not in ACTION_NAMES:
            raise ValueError(f"unknown action in brain reply: {item!r}"[:200])
        out.append(item)
    return out


# -- the desktop ----------------------------------------------------------------


class NeedsOwner(Protocol):
    def __call__(self, question: str) -> bool: ...


def console_confirm(question: str) -> bool:
    answer = input(f"\n  CONFIRM: {question} [y/N] ").strip().casefold()
    return answer in {"y", "yes", "ha", "haan"}


@dataclass(slots=True)
class ActOutcome:
    ok: bool
    note: str
    finished: bool = False
    failed: bool = False


class Desktop:
    """Eyes and hands over a JARVIS desktop engine, with the safety gate."""

    def __init__(
        self,
        engine,
        catalog,
        confirm: NeedsOwner,
        *,
        settle: float = 0.6,
        foreground: Callable[[int, str], bool] | None = None,
    ) -> None:
        from jarvis.capabilities import desktop_interact as rules

        self.engine = engine
        self.catalog = catalog
        self.confirm = confirm
        self.rules = rules
        self.settle = settle
        # Brings the window (process id, title) really to the front; True
        # when Windows confirms it is the foreground window.
        self.foreground = foreground
        self.human_seconds = 0.0
        self._elements: dict[str, Any] = {}
        self._window = None
        self._frame: tuple[int, int] | None = None

    # eyes
    def active_window(self):
        windows = self.engine.windows()
        active = next((w for w in windows if w.active), None)
        return windows, active

    def look(
        self, *, detail: bool = True, screenshot: bool = False
    ) -> tuple[str, tuple[str, bytes] | None]:
        windows, active = self.active_window()
        self._window = active
        lines = ["OPEN WINDOWS (ref | app | title):"]
        for w in windows[:MAX_WINDOWS]:
            mark = "  <- active" if w.active else ""
            lines.append(f"{w.ref} | {w.app} | {w.title[:90]}{mark}")
        self._elements = {}
        if detail and active is not None:
            observation = self.engine.observe(active.ref)
            controls = []
            for element in observation.elements:
                if not (element.name or element.value) and element.role not in {
                    "textbox",
                    "edit",
                    "searchbox",
                    "document",
                }:
                    continue
                self._elements[element.ref] = element
                controls.append(element.summary(value_chars=80))
                if len(controls) >= MAX_CONTROLS:
                    break
            lines.append(
                f"\nCONTROLS IN ACTIVE WINDOW {active.ref} ({len(controls)} shown):"
            )
            lines.extend(json.dumps(item, ensure_ascii=False) for item in controls)
        image = None
        if screenshot:
            shot = None
            for _ in range(3):
                try:
                    shot = self.engine.screenshot()
                    break
                except Exception:  # noqa: BLE001 - a moving screen; try again
                    time.sleep(0.7)
            if shot is not None:
                image = _read_image(shot.image)
                self._frame = (shot.width, shot.height)
                lines.append(
                    "\nA SCREENSHOT of the whole screen is attached. To click something "
                    "that has no ref, use click_at with x and y on a 0-1000 scale of "
                    "the screenshot's width and height."
                )
            else:
                lines.append("\n(no screenshot this time: the screen was changing)")
        return "\n".join(lines), image

    def find(self, name: str, role: str = "", index: int = 1):
        _, active = self.active_window()
        if active is None:
            return None
        self._window = active
        query = {"name_contains": name}
        if role:
            query["role"] = role
        search = self.engine.find(active.ref, query, limit=20)
        if not search.matches and role:
            search = self.engine.find(active.ref, {"name_contains": name}, limit=20)
        if not search.matches:
            search = self.engine.find(active.ref, {"text_contains": name}, limit=20)
        matches = list(search.matches)
        if not matches:
            return None
        pick = matches[min(max(index, 1), len(matches)) - 1]
        self._elements[pick.ref] = pick
        return pick

    # safety
    def _ask_owner(self, question: str) -> bool:
        started = time.perf_counter()
        try:
            return bool(self.confirm(question))
        finally:
            self.human_seconds += time.perf_counter() - started

    def _gate_element(self, element, verb: str, flagged: bool) -> str | None:
        """None to go ahead, else the reason it may not."""

        blocked = self.rules.blocked_control(element) if element is not None else ""
        if blocked:
            return f"refused: the control is about {blocked!r}"
        label = " ".join(
            p
            for p in (getattr(element, "name", ""), getattr(element, "description", ""))
            if p
        ).casefold()
        consequential = any(
            re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", label)
            for term in self.rules.CONSEQUENTIAL_CONTROL_TERMS
        )
        if (consequential or flagged) and not self._ask_owner(
            f"{verb} '{getattr(element, 'name', '')[:60]}'?"
        ):
            return "the owner said no"
        return None

    # hands
    def act(self, action: dict[str, Any]) -> ActOutcome:
        kind = action["action"]
        flagged = bool(action.get("needs_confirmation"))
        rid = "bench-" + uuid.uuid4().hex[:16]
        window_ref = self._window.ref if self._window is not None else ""
        try:
            if kind == "done":
                return ActOutcome(
                    True, str(action.get("summary") or "done"), finished=True
                )
            if kind == "fail":
                return ActOutcome(
                    False, str(action.get("reason") or "gave up"), failed=True
                )
            if kind == "wait":
                time.sleep(min(max(float(action.get("seconds") or 1), 0.2), 5.0))
                return ActOutcome(True, "waited")
            if kind == "open_app":
                app = self.catalog.resolve(str(action.get("app") or ""))
                self.catalog.launch(app)
                time.sleep(max(self.settle, 1.5))
                return self._front_after_open(app.display_name, rid)
            if kind == "focus_window":
                return self._focus(str(action.get("window") or ""), rid)
            if kind == "click_at":
                return self._click_at(action, flagged, rid)
            if kind in {"press_keys", "type"}:
                refusal = self._typing_target_refusal()
                if refusal:
                    return ActOutcome(False, refusal)
            if kind == "press_keys":
                keys = bench_keys(self.rules, action.get("keys"))
                consequence = self.rules.key_consequence(tuple(keys))
                if (
                    consequence
                    and self._may_submit()
                    and not self._ask_owner(
                        f"press {'+'.join(keys)} in "
                        f"{getattr(self._window, 'app', 'the active window')}?"
                    )
                ):
                    return ActOutcome(False, "the owner said no", failed=True)
                self.engine.act(
                    window_ref, {"type": "keypress", "keys": list(keys)}, request_id=rid
                )
                time.sleep(self.settle)
                return ActOutcome(True, f"pressed {'+'.join(keys)}")
            if kind == "type":
                text = str(action.get("text") or "")
                if not text or len(text) > 2000:
                    return ActOutcome(False, "type needs text up to 2000 characters")
                out: dict[str, Any] = {"type": "type", "text": text}
                ref = str(action.get("ref") or "")
                if ref:
                    out["ref"] = ref
                self.engine.act(window_ref, out, request_id=rid)
                time.sleep(self.settle / 2)
                return ActOutcome(True, f"typed {len(text)} characters")
            # actions on one control
            element = self._target(action)
            if element is None:
                return ActOutcome(False, "control not found on screen")
            if kind == "click":
                reason = self._gate_element(element, "click", flagged)
                if reason:
                    return ActOutcome(
                        False,
                        reason,
                        failed=reason.startswith("refused") or "owner" in reason,
                    )
                self.engine.act(
                    window_ref, {"type": "click", "ref": element.ref}, request_id=rid
                )
                time.sleep(self.settle)
                return ActOutcome(True, f"clicked {element.role} '{element.name[:40]}'")
            if kind == "replace_text":
                self.engine.act(
                    window_ref,
                    {
                        "type": "set_value",
                        "ref": element.ref,
                        "value": str(action.get("text") or ""),
                    },
                    request_id=rid,
                )
                return ActOutcome(True, f"set text of '{element.name[:40]}'")
            if kind == "scroll":
                direction = str(action.get("direction") or "down")
                self.engine.act(
                    window_ref,
                    {"type": "scroll", "ref": element.ref, "direction": direction},
                    request_id=rid,
                )
                return ActOutcome(True, f"scrolled {direction}")
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the brain
            return ActOutcome(False, f"{type(exc).__name__}: {str(exc)[:200]}")
        return ActOutcome(False, f"unsupported action {kind}")

    def _focus(self, ref: str, rid: str) -> ActOutcome:
        """Bring the window to the front and confirm it really is in front."""

        self.engine.act(ref, {"type": "activate", "ref": ref}, request_id=rid)
        time.sleep(self.settle / 2)
        observation = self.engine.observe(ref)
        window = observation.window
        if (
            self.foreground is not None
            and window is not None
            and window.pid
            and not self.foreground(window.pid, window.title)
        ):
            return ActOutcome(False, f"{ref} did not come to the front")
        time.sleep(self.settle / 2)
        _, active = self.active_window()
        if active is not None and window is not None and active.app != window.app:
            return ActOutcome(
                False, f"{ref} did not come to the front ({active.app} is)"
            )
        self._window = window or self._window
        return ActOutcome(True, f"focused {ref}")

    def _front_after_open(self, name: str, rid: str) -> ActOutcome:
        """A launched app may open behind the terminal: bring it forward."""

        wanted = name.casefold()
        words = [w for w in re.split(r"\W+", wanted) if len(w) > 2]
        for _ in range(6):
            windows, active = self.active_window()
            if (
                active is not None
                and wanted in f"{active.app} {active.title}".casefold()
            ):
                self._window = active
                return ActOutcome(True, f"opened {name}")
            match = next(
                (
                    w
                    for w in windows
                    if any(word in f"{w.app} {w.title}".casefold() for word in words)
                ),
                None,
            )
            if match is not None:
                focused = self._focus(match.ref, rid)
                note = f"opened {name}" + ("" if focused.ok else f" ({focused.note})")
                return ActOutcome(True, note)
            time.sleep(0.5)
        return ActOutcome(True, f"opened {name} (its window was not found yet)")

    def _click_at(self, action: dict[str, Any], flagged: bool, rid: str) -> ActOutcome:
        """Click a point the brain saw on the screenshot (0-1000 scale)."""

        if self._frame is None:
            return ActOutcome(
                False, "click_at needs a screenshot (run with --screenshot)"
            )
        try:
            x = float(action["x"])
            y = float(action["y"])
        except (KeyError, TypeError, ValueError):
            return ActOutcome(False, "click_at needs numbers x and y")
        if not (0 <= x <= 1000 and 0 <= y <= 1000):
            return ActOutcome(False, "x and y are on a 0-1000 scale")
        refusal = self._typing_target_refusal()
        if refusal and "terminal" not in refusal.casefold():
            return ActOutcome(False, refusal)
        if flagged and not self._ask_owner(
            f"click at {x:.0f},{y:.0f} ({str(action.get('what') or 'a control')[:60]})?"
        ):
            return ActOutcome(False, "the owner said no", failed=True)
        width, height = self._frame
        self.engine.click_point(x / 1000 * width, y / 1000 * height, request_id=rid)
        time.sleep(self.settle)
        return ActOutcome(
            True, f"clicked at {x:.0f},{y:.0f} {action.get('what') or ''}".strip()
        )

    def _typing_target_refusal(self) -> str:
        """Keys and text never go into a terminal (this test runs in one)."""

        _, active = self.active_window()
        if active is None:
            return "no window is in front"
        self._window = active
        name = f"{active.app} {active.title}".casefold()
        if any(term in name for term in TERMINAL_TERMS):
            return (
                f"the window in front is {active.app}, not the target app; "
                "focus the target window first"
            )
        return ""

    def _may_submit(self) -> bool:
        """Enter needs the owner only where the window has a send-like control."""

        if self._window is None:
            return True
        try:
            observation = self.engine.observe(self._window.ref)
        except Exception:  # noqa: BLE001 - unknown means ask
            return True
        controls = [
            e
            for e in observation.elements
            if e.role in BUTTON_ROLES or e.role in INPUT_ROLES
        ]
        if not observation.coverage_complete or len(controls) < MIN_VISIBLE_CONTROLS:
            # The app hides its controls (WhatsApp, owner PC 24 Dec): a Send
            # button may be there unseen, so Enter is never assumed harmless.
            return True
        for element in observation.elements:
            label = f"{element.name} {element.description}".casefold()
            if element.role in BUTTON_ROLES and any(
                re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", label)
                for term in self.rules.SUBMIT_TERMS
            ):
                return True
        return False

    def _target(self, action: dict[str, Any]):
        ref = str(action.get("ref") or "")
        if ref and ref in self._elements:
            return self._elements[ref]
        target = action.get("target")
        if isinstance(target, dict) and target.get("name"):
            return self.find(
                str(target["name"]),
                str(target.get("role") or ""),
                int(target.get("index") or 1),
            )
        return None


def bench_keys(rules, value: object) -> tuple[str, ...]:
    """JARVIS's key allowlist plus the tab and window chords above."""

    try:
        return tuple(rules.normalize_keys(value))
    except ValueError:
        parts = tuple(
            part.strip().upper() for part in str(value or "").split("+") if part.strip()
        )
        parts = tuple("CTRL" if p == "CONTROL" else p for p in parts)
        if parts in EXTRA_CHORDS:
            return parts
        raise


def _read_image(value: str) -> tuple[str, bytes] | None:
    if not value:
        return None
    if value.startswith("data:"):
        head, _, data = value.partition(",")
        return head[5:].split(";")[0] or "image/png", base64.b64decode(data)
    path = Path(value)
    if path.is_file():
        mime = (
            "image/jpeg" if path.suffix.casefold() in {".jpg", ".jpeg"} else "image/png"
        )
        return mime, path.read_bytes()
    return None


# -- the operator loops ------------------------------------------------------------

_COMMON = """You operate the owner's Windows PC. You only decide; a local program carries out your actions.
Reply with ONE JSON object and nothing else.
Actions (each is an object with "action" plus its fields):
- {"action":"open_app","app":"Google Chrome"}  opens an installed app by its Start-menu name
- {"action":"focus_window","window":"w3"}  brings an open window to the front
- {"action":"click", %(target)s}
- {"action":"click_at","x":120,"y":340,"what":"chat with X"}  click a point on the SCREENSHOT (0-1000 scale),
  only when a screenshot is attached and the control has no ref
- {"action":"type","text":"hello"}  types into the focused field (click a field first to focus it)
- {"action":"replace_text", %(target)s,"text":"..."}  sets a field's whole text
- {"action":"press_keys","keys":"CTRL+T"}  one chord: CTRL+T new tab, CTRL+L address bar, CTRL+W close tab, ENTER, ESCAPE, TAB, arrows
- {"action":"scroll", %(target)s,"direction":"down"}
- {"action":"wait","seconds":2}
- {"action":"done","summary":"what was achieved"}
- {"action":"fail","reason":"why it cannot be done"}
Rules:
- Prefer keyboard shortcuts and typing over clicking when they do the same thing.
- At the start the window in front is the terminal running this test: first open or focus the
  app the goal needs. Keys and text go to the window in front.
- If the goal's app is already open, use it instead of opening another copy.
- Anything that sends, submits, posts, deletes or pays: add "needs_confirmation": true (the owner confirms).
- Never type passwords, never change system settings, never buy anything.
- Say done only when the goal is visibly achieved."""

STEP_SYSTEM = (
    _COMMON
    % {
        "target": '"ref":"r12"',
    }
    + """
You see the screen every turn: open windows and the controls of the active window, each with a ref.
Use only refs shown in the CURRENT screen. Reply as {"thought":"one short line","actions":[...]} with 1 to 4 actions
to do in order; use several only when you are sure of the next screens (e.g. CTRL+L, type, ENTER). If an action
failed, look at the new screen and try another way."""
)

PLAN_SYSTEM = (
    _COMMON
    % {
        "target": '"target":{"name":"Search","role":"textbox","index":1}',
    }
    + """
You do NOT see the controls. Write the whole plan now: {"thought":"one short line","actions":[...all steps..., {"action":"done","summary":"..."}]}
Name controls by the visible label you expect ("name"), optionally "role" (button, textbox, listitem, link, tab) and
"index" (1 = first match on screen). If you are told a step could not be done, you get the current screen and
write a new plan for the rest."""
)


@dataclass(slots=True)
class RunResult:
    task: str
    brain: str
    model: str
    mode: str
    finished: bool = False
    gave_up: bool = False
    steps: int = 0
    brain_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    brain_seconds: float = 0.0
    owner_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)
    final: str = ""
    success: bool | None = None
    checked_by: str = ""
    check_note: str = ""
    when: str = ""


class Operator:
    def __init__(
        self, brain: Brain, desktop: Desktop, *, screenshot: bool = False, log=print
    ) -> None:
        self.brain = brain
        self.desktop = desktop
        self.screenshot = screenshot
        self.log = log

    def _ask(
        self, result: RunResult, system: str, text: str, image
    ) -> list[dict[str, Any]] | None:
        try:
            reply = self.brain.ask(system, text, image)
        except BrainError as exc:
            result.errors.append(str(exc)[:200])
            self.log(f"    brain error: {str(exc)[:160]}")
            return None
        result.brain_calls += 1
        result.input_tokens += reply.input_tokens
        result.output_tokens += reply.output_tokens
        result.brain_seconds += reply.seconds
        try:
            parsed = parse_reply(reply.text)
            actions = reply_actions(parsed)
        except (TypeError, ValueError) as exc:
            result.errors.append(f"bad reply: {exc}"[:200])
            self.log(f"    unusable reply ({exc})")
            return []
        thought = str(parsed.get("thought") or "")[:120]
        self.log(f"    brain {reply.seconds:.1f}s: {thought}")
        return actions

    def run(self, task_id: str, goal: str, mode: str) -> RunResult:
        result = RunResult(
            task=task_id,
            brain=self.brain.name,
            model=self.brain.model,
            mode=mode,
            when=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        started = time.perf_counter()
        self.desktop.human_seconds = 0.0
        try:
            if mode == "step":
                self._step_loop(result, goal)
            else:
                self._plan_loop(result, goal)
        except Exception as exc:  # noqa: BLE001 - one broken run must not end the bench
            result.errors.append(f"{type(exc).__name__}: {str(exc)[:200]}")
            result.gave_up, result.final = True, "the run crashed"
            self.log(f"    run crashed: {type(exc).__name__}: {str(exc)[:160]}")
        finally:
            result.seconds = time.perf_counter() - started - self.desktop.human_seconds
            result.owner_seconds = self.desktop.human_seconds
            result.cost_usd = cost_usd(
                self.brain.model,
                result.input_tokens,
                result.output_tokens,
                free=self.brain.free,
                calls=result.brain_calls,
            )
        return result

    def _do(
        self, result: RunResult, actions: Iterable[dict[str, Any]]
    ) -> tuple[bool, list[str]]:
        notes = []
        for action in actions:
            result.steps += 1
            outcome = self.desktop.act(action)
            note = f"{action['action']}: {'ok' if outcome.ok else 'FAILED'} - {outcome.note}"
            notes.append(note)
            self.log(f"      {note}")
            if outcome.finished:
                result.finished, result.final = True, outcome.note
                return True, notes
            if outcome.failed:
                result.gave_up, result.final = True, outcome.note
                return True, notes
            if not outcome.ok:
                return False, notes
        return False, notes

    def _step_loop(self, result: RunResult, goal: str) -> None:
        history: list[str] = []
        while result.steps < MAX_STEPS and result.brain_calls < MAX_STEPS:
            screen, image = self.desktop.look(detail=True, screenshot=self.screenshot)
            done_so_far = "\n".join(history[-12:]) or "(nothing yet)"
            text = f"GOAL: {goal}\n\nDONE SO FAR:\n{done_so_far}\n\nCURRENT SCREEN:\n{screen}"
            actions = self._ask(result, STEP_SYSTEM, text, image)
            if actions is None:
                if len(result.errors) >= 3:
                    result.gave_up, result.final = True, "brain unavailable"
                    return
                continue
            if not actions:
                history.append("(your last reply was not valid JSON with actions)")
                continue
            stop, notes = self._do(result, actions)
            history.extend(notes)
            if stop:
                return
        result.gave_up, result.final = True, result.final or "step limit reached"

    def _plan_loop(self, result: RunResult, goal: str) -> None:
        screen, _ = self.desktop.look(detail=False)
        text = f"GOAL: {goal}\n\nCURRENT SCREEN:\n{screen}"
        for attempt in range(MAX_REPLANS + 1):
            actions = self._ask(result, PLAN_SYSTEM, text, None)
            if not actions:
                if (
                    len(result.errors) >= 3
                    or actions is None
                    and attempt == MAX_REPLANS
                ):
                    break
                continue
            stop, notes = self._do(result, actions)
            if stop:
                return
            screen, _ = self.desktop.look(detail=True)
            text = (
                f"GOAL: {goal}\n\nSTEPS DONE:\n"
                + "\n".join(notes)
                + f"\n\nThe last step could not be done. CURRENT SCREEN:\n{screen}\n"
                'Write a new plan for the rest (refs from this screen may be used as "ref").'
            )
        result.gave_up, result.final = (
            True,
            result.final or "plan could not be completed",
        )


# -- tasks, runs and the report ---------------------------------------------------------


def load_tasks(path: Path, values: dict[str, str]) -> list[dict[str, str]]:
    tasks = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for item in tasks:
        goal = str(item["goal"])
        missing = sorted(set(re.findall(r"\{(\w+)\}", goal)) - set(values))
        if missing:
            item = {**item, "skip": f"needs --var {', '.join(missing)}"}
        else:
            goal = goal.format(**values)
            if isinstance(item.get("check"), dict):
                item = {**item, "check": _format_check(item["check"], values)}
        out.append({**item, "goal": goal})
    return out


def _format_check(check: dict[str, Any], values: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in check.items():
        if isinstance(value, list):
            out[key] = [str(v).format(**values) for v in value]
        else:
            out[key] = str(value).format(**values)
    return out


def verify(desktop: Desktop, check: dict[str, Any]) -> tuple[bool, str]:
    """Check the result from the screen itself, not from the brain's word.

    ``app``: the active window's app name contains this; ``title``: its title
    contains every one of these; ``text``: every one appears in a control's
    name or value; ``text_any``: at least one does; ``text_none``: none does.
    Case is ignored.
    """

    _, active = desktop.active_window()
    if active is None:
        return False, "no active window"
    title = active.title.casefold()
    if check.get("app") and str(check["app"]).casefold() not in active.app.casefold():
        return False, f"active app is {active.app!r}"
    for part in check.get("title") or ():
        if part.casefold() not in title:
            return False, f"title lacks {part!r}"
    wanted = [str(t).casefold() for t in check.get("text") or ()]
    anyof = [str(t).casefold() for t in check.get("text_any") or ()]
    banned = [str(t).casefold() for t in check.get("text_none") or ()]
    if wanted or anyof or banned:
        observation = desktop.engine.observe(active.ref)
        seen = (
            " \n ".join(f"{e.name} {e.value}".casefold() for e in observation.elements)
            + " \n "
            + title
        )
        for part in wanted:
            if part not in seen:
                return False, f"screen lacks {part!r}"
        if anyof and not any(part in seen for part in anyof):
            return False, "screen lacks the expected result"
        for part in banned:
            if part in seen:
                return False, f"screen still shows {part!r}"
    return True, "verified on screen"


def summarize(rows: list[dict[str, Any]]) -> str:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["brain"], row["mode"]), []).append(row)
    lines = [
        (
            f"{'brain':<18}{'mode':<6}{'runs':>5}{'success':>9}{'false done':>11}"
            f"{'median s':>10}{'calls':>7}{'cost/task':>11}{'per month':>11}"
        ),
    ]
    for (brain, mode), items in sorted(groups.items()):
        judged = [r for r in items if r.get("success") is not None]
        ok = sum(1 for r in judged if r["success"])
        rate = f"{ok}/{len(judged)}" if judged else "-"
        false_done = sum(1 for r in judged if r.get("finished") and not r["success"])
        median = statistics.median(r["seconds"] for r in items)
        calls = statistics.mean(r["brain_calls"] for r in items)
        cost = statistics.mean(r["cost_usd"] for r in items)
        lines.append(
            f"{brain:<18}{mode:<6}{len(items):>5}{rate:>9}{false_done:>11}"
            f"{median:>10.1f}{calls:>7.1f}"
            f"{'$' + format(cost, '.4f'):>11}{'$' + format(cost * TASKS_PER_MONTH, '.2f'):>11}"
        )
    lines.append(
        f"(per month = {TASKS_PER_MONTH} tasks; time excludes waiting for your "
        "confirmations; false done = the brain said done but it was not)"
    )
    return "\n".join(lines)


def _read_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def judge(
    result: RunResult,
    task: dict[str, Any],
    desktop: Desktop,
    *,
    ask_owner: bool = False,
    ask=input,
) -> None:
    """Success from the screen check; the owner only where nothing can check."""

    check = task.get("check")
    if isinstance(check, dict) and check:
        try:
            ok, note = verify(desktop, check)
        except Exception as exc:  # noqa: BLE001 - a failed look is a failed check
            ok, note = False, f"check failed: {type(exc).__name__}"
        result.success, result.checked_by, result.check_note = ok, "screen", note
        print(f"  screen check: {'PASS' if ok else 'FAIL'} ({note})")
        if not ask_owner:
            return
    answer = ask("  Did it really succeed? [y/n] ").strip().casefold()
    owner = answer in {"y", "yes", "ha", "haan"}
    if result.checked_by == "screen" and owner != result.success:
        result.check_note += f"; owner disagreed ({'y' if owner else 'n'})"
    result.success, result.checked_by = owner, "owner"


def _default_out() -> Path:
    return Path.cwd() / "operator_bench_results.jsonl"


def windows_foreground(pid: int, title: str) -> bool:
    """Bring the visible top-level window of ``pid`` (best title match) to the
    front with JARVIS's lock-safe request, then confirm it within 1.5 s."""

    import win32api
    import win32con
    import win32gui
    import win32process

    from jarvis.capabilities.windows_native import request_foreground

    found: list[tuple[int, int]] = []

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
            return True
        text = win32gui.GetWindowText(hwnd)
        if text:
            found.append((0 if text == title else 1, hwnd))
        return True

    win32gui.EnumWindows(visit, None)
    if not found:
        return False
    hwnd = min(found)[1]
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    request_foreground(
        hwnd,
        win32api=win32api,
        win32con=win32con,
        win32gui=win32gui,
        win32process=win32process,
    )
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def _real_desktop(confirm: NeedsOwner) -> Desktop:
    if os.name != "nt":
        raise SystemExit(
            "the operator bench drives the Windows desktop; run it on the PC"
        )
    from jarvis.computer.hcu_engine import HCU_BIN_ENV, HcuDesktopEngine
    from jarvis.hands.app_catalog import WindowsAppsFolderCatalog
    from jarvis.machine_config import load_machine_settings
    from jarvis.voice.daily_defaults import hcu_candidates, jarvis_home

    if not os.environ.get(HCU_BIN_ENV):
        configured = load_machine_settings().get(HCU_BIN_ENV, "")
        found = configured or next(
            (str(p) for p in hcu_candidates(jarvis_home()) if p.is_file()), ""
        )
        if not found:
            raise SystemExit("HCU computer-use.exe was not found; set JARVIS_HCU_BIN")
        os.environ[HCU_BIN_ENV] = found
    return Desktop(
        HcuDesktopEngine(),
        WindowsAppsFolderCatalog(),
        confirm,
        foreground=windows_foreground,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--brain",
        action="append",
        default=[],
        help=f"one of: {', '.join(BRAINS)} (repeatable)",
    )
    parser.add_argument(
        "--mode",
        action="append",
        default=[],
        choices=("step", "plan"),
        help="repeatable; default both",
    )
    parser.add_argument("--tasks", type=Path, default=DEFAULT_TASKS)
    parser.add_argument(
        "--only", action="append", default=[], help="task ids to run (repeatable)"
    )
    parser.add_argument(
        "--var", action="append", default=[], help="name=value for task placeholders"
    )
    parser.add_argument(
        "--model",
        default="",
        help="use this model id instead of the brain's default (e.g. gemini-3.5-flash-lite)",
    )
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument(
        "--screenshot",
        action="store_true",
        help="also send a screenshot each look (costs more)",
    )
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--summary",
        action="store_true",
        help="only print the summary of the results file",
    )
    parser.add_argument("--list", action="store_true", help="list the tasks and exit")
    parser.add_argument(
        "--pause",
        action="store_true",
        help="wait for Enter before each task (to set the screen up by hand)",
    )
    parser.add_argument(
        "--ask",
        action="store_true",
        help="also ask you after tasks the screen check covers (to audit the checks)",
    )
    args = parser.parse_args(argv)

    out = args.out or _default_out()
    if args.summary:
        print(summarize(_read_rows(out)) if out.is_file() else f"no results at {out}")
        return 0
    values = dict(item.split("=", 1) for item in args.var if "=" in item)
    tasks = load_tasks(args.tasks, values)
    if args.only:
        tasks = [t for t in tasks if t["id"] in set(args.only)]
    if args.list:
        for t in tasks:
            print(f"{t['id']:<20} {t.get('skip') or t['goal']}")
        return 0
    if not args.brain:
        parser.error("give at least one --brain")
    modes = args.mode or ["step", "plan"]
    desktop = _real_desktop(console_confirm)
    brains = [build_brain(name, model=args.model) for name in args.brain]
    print(
        "Runs start by themselves. Hands off the keyboard and mouse; Ctrl+C here stops."
    )
    for run in range(args.runs):
        for task in tasks:
            if task.get("skip"):
                print(f"skip {task['id']}: {task['skip']}")
                continue
            for brain in brains:
                for mode in modes:
                    label = (
                        f"[{run + 1}/{args.runs}] {task['id']} | {brain.name} | {mode}"
                    )
                    if args.pause:
                        input(f"\n{label} -- press Enter to start ")
                    else:
                        print(f"\n{label}")
                        time.sleep(2.0)
                    print(f"  goal: {task['goal']}")
                    result = Operator(brain, desktop, screenshot=args.screenshot).run(
                        task["id"], task["goal"], mode
                    )
                    print(
                        f"  finished={result.finished} in {result.seconds:.1f}s, "
                        f"{result.brain_calls} calls, ${result.cost_usd:.4f}"
                    )
                    judge(result, task, desktop, ask_owner=args.ask)
                    with out.open("a", encoding="utf-8") as handle:
                        handle.write(
                            json.dumps(asdict(result), ensure_ascii=False) + "\n"
                        )
    print("\n" + summarize(_read_rows(out)))
    print(f"\nresults: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
