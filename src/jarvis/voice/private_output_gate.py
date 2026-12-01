"""Nothing private becomes audible before its exact request is verified.

Owner decision 2026-11-28: once owner-private context is in the live model
context (project history, released personal facts, recalled or inspected
memory, a receipt naming facts), the reply to a new request must not reach
playback until that exact request has positive owner speaker evidence.
Stopping speech after a failed verification is too late.

The gate sits at the output boundary: the agent's audio output nodes
(realtime audio and TTS) and its transcript node pass every frame / text
delta through ``PrivateOutputGate.hold``:

- no private context released (or enforcement off): frames pass at once;
- otherwise frames are held (not played, not forwarded) until the verdict:
  the request is the accepted turn of the user activity the generation
  started on (never an earlier request once someone spoke after it); while
  that transcript is not accepted the verdict is pending; then its speaker
  evidence is awaited; audio and transcript of one generation share it;
- owner: the held frames are released in order and the rest streams;
- unknown, non-owner or evidence timeout: everything held and everything
  after is dropped, and the wake is ended (``on_denied``); a transcript that
  never arrives, or a closing wake: dropped (nothing is heard);
- private context released while a reply is already streaming (a tool or
  preload result landing late) starts holding from that frame;
- a reply already streaming is held again only when a newer user turn is
  accepted (a barge-in or interloper transcript); its verdict is then that
  newer turn's. A bare voice-activity onset is not a request: a generation's
  content is fixed by the input before it started, and an onset is also what
  the assistant's own echo, a cough or a door produces. Holding on every onset
  stalled and cut approved replies (live voice test, 29 Nov 2026). A
  generation that STARTS after newer activity is still bound to that activity
  and held until its transcript is accepted and verified.
- the assistant's own words picked up by the microphone (echo the canceller
  missed, for example "stood" of "understood") are recognised against the
  transcript this gate just released (``is_echo``) and are not a newer turn.
  Echo never authorizes anything: a reply that starts on an echoed activity
  is still verified for it; without an owner score it is withheld, but it
  does not end the wake (no one else spoke).

Ordinary non-private conversation is never held.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import deque
from collections.abc import AsyncIterable, Callable

LOGGER = logging.getLogger(__name__)

TRANSCRIPT_WAIT_SECONDS = 60.0
MAX_TRANSCRIPT_SECONDS = 60.0
_POLL = 0.05
MAX_HELD_ITEMS = 4096
MAX_HELD_BYTES = 8 * 1024 * 1024
# A user transcript is the assistant's own echo when its words occur, in
# order and contiguously, in what the assistant said in the last ECHO_WINDOW
# seconds; only its first word may be the end of a spoken word and its last
# word the start of one (an echo clipped at either side: "stood" from
# "understood"). ECHO_GRACE: how long a "not echo" answer may still change
# while the output transcript catches up.
ECHO_WINDOW_SECONDS = 10.0
ECHO_GRACE_SECONDS = 3.0
ECHO_MIN_LETTERS = 4
_ECHO_CACHE = 64
_WORD = re.compile(r"[^\W_]+")


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def _contains_clipped(spoken: list[str], heard: list[str]) -> bool:
    n = len(heard)
    for start in range(len(spoken) - n + 1):
        window = spoken[start : start + n]
        if n == 1:
            if heard[0] in window[0]:
                return True
            continue
        if (
            window[0].endswith(heard[0])
            and window[-1].startswith(heard[-1])
            and window[1:-1] == heard[1:-1]
        ):
            return True
    return False


class PrivateOutputGate:
    def __init__(
        self,
        *,
        evidence,
        settlement,
        released: Callable[[], bool],
        on_denied: Callable[[str | None], None] | None = None,
        transcript_wait: float = TRANSCRIPT_WAIT_SECONDS,
        closing: Callable[[], bool] = lambda: False,
        turn_text: Callable[[str], str | None] | None = None,
    ):
        self._evidence = evidence
        self._settlement = settlement
        self._released = released
        self._on_denied = on_denied
        self._transcript_wait = transcript_wait
        self._closing = closing
        self._turn_text = turn_text
        self._spoken: deque[tuple[float, str]] = deque()
        self._echo: dict[str, tuple[bool, float]] = {}
        # One verdict per generation (its user-activity epoch), shared by its
        # audio and transcript streams.
        self._verdicts: dict[object, asyncio.Task] = {}
        self._waiting: set[object] = set()
        self.held_frames = 0
        self.dropped_frames = 0

    # --- the assistant's own echo -----------------------------------------

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    def note_spoken(self, text: str) -> None:
        """Record transcript of output that was released to playback."""
        if not text:
            return
        now = self._now()
        self._spoken.append((now, text))
        while self._spoken and now - self._spoken[0][0] > ECHO_WINDOW_SECONDS:
            self._spoken.popleft()

    def is_echo(self, turn_id: str | None) -> bool:
        """Is this accepted user turn the assistant's own recently spoken words?

        Decided against the released output transcript of the last
        ECHO_WINDOW_SECONDS; a positive answer is kept for the turn, a negative
        one may still turn positive for ECHO_GRACE_SECONDS (output transcript
        can lag the audio). Turns shorter than ECHO_MIN_LETTERS letters are
        never echo. This never authorizes output; it only keeps an echo from
        re-holding an approved reply or ending the wake.
        """
        if turn_id is None or self._turn_text is None:
            return False
        now = self._now()
        cached = self._echo.get(turn_id)
        if cached is not None and (cached[0] or now - cached[1] > ECHO_GRACE_SECONDS):
            return cached[0]
        try:
            heard = _words(self._turn_text(turn_id) or "")
        except Exception:  # noqa: BLE001 - unknown text: not echo
            heard = []
        spoken = _words(
            "".join(t for at, t in self._spoken if now - at <= ECHO_WINDOW_SECONDS)
        )
        echo = sum(map(len, heard)) >= ECHO_MIN_LETTERS and _contains_clipped(
            spoken, heard
        )
        self._echo[turn_id] = (echo, cached[1] if cached else now)
        while len(self._echo) > _ECHO_CACHE:
            self._echo.pop(next(iter(self._echo)))
        if echo:
            LOGGER.info("Assistant echo recognised | turn_id=%s", turn_id)
        return echo

    def _request_epochs(self, initial_epoch) -> tuple:
        """The activities whose requests this streaming reply must be verified
        for: the one it started on and, once accepted, the newest later
        non-echo user turn (both must be the owner's)."""
        if initial_epoch is None:
            return (self._settlement.activity_epoch(),)
        newer = self._settlement.newer_turn(initial_epoch, skip=self.is_echo)
        return (initial_epoch,) if newer is None else (initial_epoch, newer[0])

    @staticmethod
    def _checked_request(task, request):
        try:
            return task.result()[1]
        except (Exception, asyncio.CancelledError):  # noqa: BLE001
            return request

    def required(self) -> bool:
        return bool(
            self._evidence is not None and self._evidence.enforcing and self._released()
        )

    async def _verdict(self, epoch) -> tuple[bool, str | None]:
        """(verified, request). request None: the generation's transcript was
        never accepted (or the wake is closing)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + MAX_TRANSCRIPT_SECONDS
        while True:
            if self._closing():
                return False, None
            request = self._settlement.current_request(epoch)
            activity = self._activity_owner(epoch)
            if request is not None:
                current = getattr(self._evidence, "current", lambda _t: None)(request)
                if current is None and activity is True:
                    # The accepted turn is still being scored; its activity's
                    # audio already scored as the owner. The turn's own
                    # evidence is still checked by the wake guard.
                    return True, request
                return await self._evidence.owner_verified(request), request
            if activity is True:
                # The audio of this exact request scored as the owner before
                # Gemini sent its transcript (that arrives only with
                # turn_complete, after its estimated playback).
                return True, None
            if loop.time() >= deadline:
                return False, None
            await asyncio.sleep(_POLL)

    def _activity_owner(self, epoch):
        check = getattr(self._evidence, "activity_owner", None)
        return check(epoch) if callable(check) and epoch is not None else None

    def verdict_pending(self) -> bool:
        """A held reply is waiting for an accepted request's verdict (bounded
        by the evidence wait): the wake is not idle."""
        return bool(self._waiting)

    def _shared_verdict(self, epoch, request=None) -> asyncio.Task:
        key = (epoch, request)
        task = self._verdicts.get(key)
        if task is None:
            task = asyncio.ensure_future(self._verdict(epoch))
            self._verdicts[key] = task
            while len(self._verdicts) > 16:
                old = self._verdicts.pop(next(iter(self._verdicts)))
                if not old.done():
                    old.cancel()
        return task

    def close(self) -> None:
        for task in self._verdicts.values():
            if not task.done():
                task.cancel()
        self._verdicts.clear()

    @staticmethod
    def _item_bytes(item) -> int:
        data = getattr(item, "data", None)
        if data is not None:
            return getattr(data, "nbytes", len(data))
        if isinstance(item, str):
            return len(item.encode("utf-8"))
        return len(item) if isinstance(item, (bytes, bytearray, memoryview)) else 1

    async def hold(self, stream: AsyncIterable, *, kind: str = "audio"):
        """One release path for buffered and live items.

        Every yielded item checks closing, newer accepted (non-echo) requests
        and the exact accepted request again. Output EOF is not input-transcript completion:
        the stock Google plugin may publish final input only at turn_complete.
        Held output is bounded while waiting for that actual verdict.
        """
        initial_epoch = self._settlement.speech_epoch()
        iterator = stream.__aiter__()
        held = deque()
        held_bytes = 0
        approved = None
        verdicts: tuple = ()
        verdict_keys = None
        ended = False
        end_deadline = None
        request = None
        announced = False
        token = object()
        upcoming = asyncio.ensure_future(iterator.__anext__())
        try:
            while True:
                if self._closing():
                    self.dropped_frames += len(held)
                    return
                required = self.required()
                key = tuple(
                    (epoch, self._settlement.current_request(epoch))
                    for epoch in self._request_epochs(initial_epoch)
                )
                request = key[-1][1]
                if approved != key:
                    approved = None
                if required and held and approved is None:
                    if verdict_keys != key:
                        verdicts = tuple(self._shared_verdict(*k) for k in key)
                        verdict_keys = key
                    if all(v.done() for v in verdicts):
                        # A final transcript can arrive while a verdict was
                        # waiting. Rebind before using its result, never release
                        # on an earlier turn just because it shares an epoch.
                        if any(
                            self._checked_request(v, k[1]) != k[1]
                            for v, k in zip(verdicts, key, strict=True)
                        ):
                            verdict_keys = None
                            await asyncio.sleep(0)
                            continue
                        if not all(self._decide(v, kind) for v in verdicts):
                            self.dropped_frames += len(held)
                            return
                        approved = key
                if (
                    required
                    and held
                    and approved is None
                    and any(k[1] is not None for k in key)
                ):
                    self._waiting.add(token)
                else:
                    self._waiting.discard(token)
                if held and (not required or approved == key):
                    item, size = held.popleft()
                    held_bytes -= size
                    if kind == "transcript" and isinstance(item, str):
                        self.note_spoken(item)
                    yield item
                    # Re-enter the same checks after EACH item, including when
                    # flushing buffered audio/text and the upstream is at EOF.
                    continue
                if ended:
                    if not held:
                        return
                    if asyncio.get_running_loop().time() >= end_deadline:
                        self.dropped_frames += len(held)
                        LOGGER.warning(
                            "Private output withheld | reason=request_unresolved | kind=%s",
                            kind,
                        )
                        return
                waiting = []
                if upcoming is not None:
                    waiting.append(upcoming)
                waiting.extend(v for v in verdicts if not v.done())
                if not waiting:
                    await asyncio.sleep(_POLL)
                    continue
                done, _ = await asyncio.wait(
                    waiting, timeout=_POLL, return_when=asyncio.FIRST_COMPLETED
                )
                if upcoming is None or upcoming not in done:
                    continue
                try:
                    item = upcoming.result()
                except StopAsyncIteration:
                    ended, upcoming = True, None
                    end_deadline = (
                        asyncio.get_running_loop().time() + self._transcript_wait
                    )
                    continue
                upcoming = asyncio.ensure_future(iterator.__anext__())
                size = self._item_bytes(item)
                held.append((item, size))
                held_bytes += size
                if required and approved is None:
                    self.held_frames += 1
                    if not announced:
                        announced = True
                        LOGGER.info(
                            "Private output held for owner verification | kind=%s | "
                            "turn_id=%s",
                            kind,
                            request or "pending_transcript",
                        )
                if len(held) > MAX_HELD_ITEMS or held_bytes > MAX_HELD_BYTES:
                    self.dropped_frames += len(held)
                    LOGGER.warning(
                        "Private output withheld | reason=buffer_limit | kind=%s", kind
                    )
                    if self._on_denied is not None:
                        self._on_denied(request)
                    return
        finally:
            self._waiting.discard(token)
            if upcoming is not None and not upcoming.done():
                upcoming.cancel()
                with contextlib.suppress(BaseException):
                    await upcoming
            close = getattr(iterator, "aclose", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    await close()

    def _decide(self, task, kind) -> bool:
        try:
            verified, request = task.result()
        except asyncio.CancelledError:
            verified, request = False, None
        except Exception as exc:  # noqa: BLE001 - fail closed
            LOGGER.warning(
                "Private output verdict failed | error=%s", type(exc).__name__
            )
            verified, request = False, None
        if verified:
            LOGGER.info(
                "Private output released after owner verification | kind=%s | "
                "turn_id=%s",
                kind,
                request if request is not None else "pending_transcript:activity_audio",
            )
            return True
        if self.is_echo(request):
            # The model answered the assistant's own echoed words: withhold the
            # reply (it has no owner verdict), but no one else spoke, so the
            # wake is not ended.
            LOGGER.warning(
                "Private output withheld | reason=assistant_echo | kind=%s | "
                "turn_id=%s",
                kind,
                request,
            )
            return False
        LOGGER.warning(
            "Private output withheld | reason=speaker_not_verified | kind=%s | "
            "turn_id=%s",
            kind,
            request,
        )
        if request is not None and self._on_denied is not None:
            try:
                self._on_denied(request)
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning(
                    "Private output denial handler failed | error=%s",
                    type(exc).__name__,
                )
        return False


def output_gate_for(session) -> PrivateOutputGate | None:
    return getattr(session, "_jarvis_private_output_gate", None)


def register_output_gate(session, gate) -> None:
    session._jarvis_private_output_gate = gate


def unregister_output_gate(session, gate) -> None:
    if getattr(session, "_jarvis_private_output_gate", None) is gate:
        session._jarvis_private_output_gate = None
