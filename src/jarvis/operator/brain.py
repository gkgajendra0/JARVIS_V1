"""The operator's brain: a paid text-and-picture model that decides each step.

The bench (24 Dec 2026) measured paid Gemini 3.8 Flash at about $0.005-0.016 per
everyday task. Calls are bounded by a daily spending limit in rupees that the
owner sets (``JARVIS_OPERATOR_DAILY_LIMIT_INR``, default 50); past it the
operator stops and says so. The ledger lives next to machine.json and holds
only dates, amounts and call counts.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol

LOGGER = logging.getLogger(__name__)

MODEL_ENV = "JARVIS_OPERATOR_MODEL"
LIMIT_ENV = "JARVIS_OPERATOR_DAILY_LIMIT_INR"
KEY_ENV = "JARVIS_GEMINI_PAID_API_KEY"
DEFAULT_MODEL = "gemini-3.8-flash"
DEFAULT_DAILY_LIMIT_INR = 50.0
USD_TO_INR = 88.0
CALL_TIMEOUT_SECONDS = 30.0

# USD per million tokens (input, output), checked 24 Dec 2026.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-pro-preview": (2.00, 12.00),
}
INTRO_PRICES = {"gemini-3.8-flash": (0.75, 3.75)}
INTRO_END = datetime(2027, 1, 1, tzinfo=UTC)
_RETRYABLE = re.compile(
    r"\b(429|500|502|503|504|overload|unavailable|demand)", re.IGNORECASE
)


class BrainError(RuntimeError):
    """The brain could not answer (network, provider, limit)."""


class SpendLimitReached(BrainError):
    """Today's operator spending limit is used up."""


class SpendNotRecorded(SpendLimitReached):
    """Spending could not be recorded, so no paid call is made (fail closed)."""


@dataclass(slots=True)
class BrainReply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0


class OperatorBrain(Protocol):
    model: str

    def ask(
        self, system: str, text: str, image: tuple[str, bytes] | None
    ) -> BrainReply: ...


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, *, now: datetime | None = None
) -> float:
    price = PRICES.get(model)
    if price is None:
        # Unknown model: charge the most expensive known rate, never zero.
        price = max(PRICES.values())
    now = now or datetime.now(UTC)
    if model in INTRO_PRICES and now < INTRO_END:
        price = INTRO_PRICES[model]
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


def default_ledger_path() -> Path:
    from jarvis.machine_config import default_machine_config_path

    return default_machine_config_path().with_name("operator_spend.json")


def daily_limit_inr(env: dict[str, str] | None = None) -> float:
    from jarvis.machine_config import configured_text, load_machine_settings

    if env is not None:
        raw = env.get(LIMIT_ENV, "")
    else:
        try:
            machine = load_machine_settings()
        except (OSError, RuntimeError, TypeError, ValueError):
            machine = {}
        raw = configured_text(LIMIT_ENV, machine, "") or ""
    try:
        value = float(str(raw).strip()) if str(raw).strip() else DEFAULT_DAILY_LIMIT_INR
    except ValueError:
        value = DEFAULT_DAILY_LIMIT_INR
    return max(0.0, value)


MAX_OUTPUT_TOKENS = 2048
# Thinking tokens are billed as output and are not capped by max_output_tokens.
THINKING_TOKEN_BOUND = 8192
IMAGE_TOKEN_BOUND = 2600


def max_call_usd(model: str, system: str, text: str, image: object) -> float:
    """An upper bound on one call's cost (reserved before the call is made)."""

    tokens_in = (
        (len(system) + len(text)) // 2 + (IMAGE_TOKEN_BOUND if image else 0) + 64
    )
    return cost_usd(model, tokens_in, MAX_OUTPUT_TOKENS + THINKING_TOKEN_BOUND)


class SpendLedger:
    """Today's operator spend in rupees: persisted, shared by every instance,
    reserved before each call (review 25 Dec, second round).

    - Every call (each retry too) first reserves its maximum possible cost;
      the call is refused if spent + reserved + that bound would pass the
      limit, so the limit holds as long as the bound holds. The reservation
      is settled to the real cost after the call; a call whose billing is
      unknown (it failed after being sent) keeps its reservation as spent.
    - The record is read fresh for every decision, so two ledgers (two tasks)
      on one day share one total.
    - An unreadable record locks paid calls for the rest of the day, and the
      lock itself is written back (a new task the same day stays locked); the
      damaged file is kept beside it. Writes are atomic.
    """

    def __init__(
        self, path: Path | None, *, limit_inr: float, today=date.today
    ) -> None:
        self._path = path
        self._limit = float(limit_inr)
        self._today = today
        self._lock = threading.Lock()
        self._memory: dict[str, Any] = {}
        # A cost that could not be saved: this ledger makes no further calls.
        self._unrecorded = False

    @property
    def limit_inr(self) -> float:
        return self._limit

    def _fresh(self) -> dict[str, Any]:
        return {
            "day": self._today().isoformat(),
            "spent_inr": 0.0,
            "calls": 0,
            "reserved": {},
        }

    def _read(self) -> dict[str, Any]:
        if self._path is None:
            state = self._memory or self._fresh()
        elif not self._path.is_file():
            state = self._fresh()
        else:
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                state = {
                    "day": str(data["day"]),
                    "spent_inr": float(data["spent_inr"]),
                    "calls": int(data.get("calls") or 0),
                    "reserved": {
                        str(k): float(v)
                        for k, v in (data.get("reserved") or {}).items()
                    },
                    "locked": bool(data.get("locked", False)),
                }
                values = [state["spent_inr"], *state["reserved"].values()]
                if not state["day"] or not all(
                    math.isfinite(v) and v >= 0 for v in values
                ):
                    raise ValueError("implausible ledger")
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                state = self._lockout()
        if state["day"] != self._today().isoformat():
            state = self._fresh()  # a new day starts from zero (and unlocked)
        return state

    def _lockout(self) -> dict[str, Any]:
        """Damaged record: keep a copy, and lock paid calls for today - durably.

        The damaged file is copied aside and only REPLACED by the lock record;
        if the lock cannot be saved, the damaged file stays and every reader
        locks again (it never becomes a missing file that reads as zero).
        """

        if self._path is not None:
            try:
                shutil.copy2(
                    self._path,
                    self._path.with_name(
                        f"{self._path.name}.unreadable-{int(time.time())}"
                    ),
                )
            except OSError:
                pass
        state = {**self._fresh(), "spent_inr": self._limit, "locked": True}
        self._write(state)
        LOGGER.warning("Operator spend ledger unreadable; no paid calls until tomorrow")
        return state

    def _write(self, state: dict[str, Any]) -> bool:
        """True only if the record is safely on disk (or in memory, pathless)."""

        if self._path is None:
            self._memory = state
            return True
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_name(self._path.name + ".tmp")
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(state, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._path)
        except OSError:
            LOGGER.warning("Operator spend ledger could not be saved")
            return False
        return True

    @staticmethod
    def _committed(state: dict[str, Any]) -> float:
        return state["spent_inr"] + sum(state["reserved"].values())

    def spent_today_inr(self) -> float:
        with self._lock:
            return self._read()["spent_inr"]

    def check(self) -> None:
        with self._lock:
            state = self._read()
            if state.get("locked") or self._committed(state) >= self._limit:
                raise SpendLimitReached(
                    f"today's operator limit of Rs {self._limit:.0f} is used up"
                )
            if self._unrecorded:
                raise SpendNotRecorded("an earlier cost could not be recorded")

    def reserve(self, usd_bound: float) -> str:
        """Reserve a call's maximum cost; refused if it could pass the limit."""

        amount = max(0.0, usd_bound) * USD_TO_INR
        with self._lock:
            state = self._read()
            if state.get("locked") or self._committed(state) + amount > self._limit:
                raise SpendLimitReached(
                    f"today's operator limit of Rs {self._limit:.0f} is used up"
                )
            if self._unrecorded:
                raise SpendNotRecorded("an earlier cost could not be recorded")
            token = uuid.uuid4().hex[:12]
            state["reserved"][token] = amount
            if not self._write(state):
                # Not on disk, not reserved: no paid call (review 25 Dec).
                raise SpendNotRecorded("today's spending could not be recorded")
            return token

    def settle(self, token: str, usd: float | None) -> None:
        """The real cost; None: unknown (the reservation counts as spent)."""

        with self._lock:
            state = self._read()
            reserved = state["reserved"].pop(token, None)
            if usd is None:
                spent = reserved or 0.0
            else:
                spent = max(0.0, usd) * USD_TO_INR
            state["spent_inr"] += spent
            state["calls"] += 1
            if not self._write(state):
                self._unrecorded = True

    def add(self, usd: float) -> None:
        """A cost with no reservation (kept for callers that settle directly)."""

        with self._lock:
            state = self._read()
            state["spent_inr"] += max(0.0, usd) * USD_TO_INR
            state["calls"] += 1
            if not self._write(state):
                self._unrecorded = True


_CLIENTS: dict[str, Any] = {}
_CLIENTS_LOCK = threading.Lock()


def _shared_client(api_key: str):
    """One client per key, with JARVIS's shared TLS context.

    A new google-genai client builds its own TLS context from the certifi
    bundle; made on the event loop for every goal it stalled JARVIS for
    about 1 s (owner PC log 24 Dec: ``Event loop stall ... brain.py
    __init__ > _ensure_httpx_ssl_ctx``), delaying the microphone with it.
    """

    with _CLIENTS_LOCK:
        client = _CLIENTS.get(api_key)
        if client is None:
            from google import genai
            from google.genai import types

            from jarvis.voice.gemini_tls import shared_ssl_context

            context = shared_ssl_context()
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    client_args={"verify": context},
                    async_client_args={"verify": context, "ssl": context},
                ),
            )
            _CLIENTS[api_key] = client
        return client


class GeminiOperatorBrain:
    """Paid Gemini, JSON replies, one retry on overload, spend-limited."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_MODEL,
        ledger: SpendLedger,
        client=None,
    ) -> None:
        if not api_key:
            raise BrainError(f"{KEY_ENV} is not set")
        self.model = model
        self._ledger = ledger
        if client is None:
            client = _shared_client(api_key)
        self._client = client

    def ask(
        self, system: str, text: str, image: tuple[str, bytes] | None
    ) -> BrainReply:
        from google.genai import types

        self._ledger.check()
        bound = max_call_usd(self.model, system, text, image)
        parts: list[Any] = [types.Part.from_text(text=text)]
        if image is not None:
            parts.append(types.Part.from_bytes(data=image[1], mime_type=image[0]))
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            max_output_tokens=MAX_OUTPUT_TOKENS,
            http_options=types.HttpOptions(timeout=int(CALL_TIMEOUT_SECONDS * 1000)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=True
            ),
        )
        if "lite" not in self.model:
            config.thinking_config = types.ThinkingConfig(thinking_level="low")
        last: Exception | None = None
        for attempt in range(2):
            started = time.perf_counter()
            token = self._ledger.reserve(bound)  # every attempt, retries included
            try:
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=[types.Content(role="user", parts=parts)],
                    config=config,
                )
            except Exception as exc:
                # Billing unknown: the reservation stays counted as spent.
                self._ledger.settle(token, None)
                last = exc
                if attempt == 0 and _RETRYABLE.search(str(exc)):
                    time.sleep(1.5)
                    continue
                raise BrainError(f"the operator brain is unavailable: {exc}") from exc
            usage = response.usage_metadata
            out = int(getattr(usage, "candidates_token_count", 0) or 0)
            out += int(getattr(usage, "thoughts_token_count", 0) or 0)
            tokens_in = int(getattr(usage, "prompt_token_count", 0) or 0)
            usd = cost_usd(self.model, tokens_in, out)
            self._ledger.settle(token, usd)
            return BrainReply(
                text=response.text or "",
                input_tokens=tokens_in,
                output_tokens=out,
                seconds=time.perf_counter() - started,
                cost_usd=usd,
            )
        raise BrainError(f"the operator brain is unavailable: {last}")


def build_brain(env: dict[str, str] | None = None) -> GeminiOperatorBrain:
    from jarvis.machine_config import configured_text, load_machine_settings

    source = dict(os.environ if env is None else env)
    try:
        machine = load_machine_settings() if env is None else {}
    except (OSError, RuntimeError, TypeError, ValueError):
        machine = {}
    model = (
        source.get(MODEL_ENV) or configured_text(MODEL_ENV, machine, "") or ""
    ).strip() or DEFAULT_MODEL
    ledger = SpendLedger(
        default_ledger_path() if env is None else None,
        limit_inr=daily_limit_inr(source if env is not None else None),
    )
    return GeminiOperatorBrain(
        api_key=(source.get(KEY_ENV) or "").strip(), model=model, ledger=ledger
    )
