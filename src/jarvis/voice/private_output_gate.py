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
  preload result landing late) starts holding from that frame.

Ordinary non-private conversation is never held.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import AsyncIterable, Callable

LOGGER = logging.getLogger(__name__)

TRANSCRIPT_WAIT_SECONDS = 60.0
MAX_TRANSCRIPT_SECONDS = 60.0
_POLL = 0.05
MAX_HELD_ITEMS = 4096
MAX_HELD_BYTES = 8 * 1024 * 1024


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
    ):
        self._evidence = evidence
        self._settlement = settlement
        self._released = released
        self._on_denied = on_denied
        self._transcript_wait = transcript_wait
        self._closing = closing
        # One verdict per generation (its user-activity epoch), shared by its
        # audio and transcript streams.
        self._verdicts: dict[object, asyncio.Task] = {}
        self.held_frames = 0
        self.dropped_frames = 0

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
            if request is not None:
                return await self._evidence.owner_verified(request), request
            if loop.time() >= deadline:
                return False, None
            await asyncio.sleep(_POLL)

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

        Every yielded item checks closing, current speech activity and exact
        accepted request again. Output EOF is not input-transcript completion:
        the stock Google plugin may publish final input only at turn_complete.
        Held output is bounded while waiting for that actual verdict.
        """
        initial_epoch = self._settlement.speech_epoch()
        iterator = stream.__aiter__()
        held = deque()
        held_bytes = 0
        approved = None
        verdict = None
        verdict_key = None
        ended = False
        end_deadline = None
        upcoming = asyncio.ensure_future(iterator.__anext__())
        try:
            while True:
                if self._closing():
                    self.dropped_frames += len(held)
                    return
                required = self.required()
                current_epoch = self._settlement.activity_epoch()
                epoch = initial_epoch if current_epoch is None else current_epoch
                request = self._settlement.current_request(epoch)
                key = (epoch, request)
                if approved != key:
                    approved = None
                if required and held and approved is None:
                    if verdict_key != key:
                        verdict = self._shared_verdict(epoch, request)
                        verdict_key = key
                    if verdict.done():
                        try:
                            checked_request = verdict.result()[1]
                        except (Exception, asyncio.CancelledError):  # noqa: BLE001
                            checked_request = request
                        # A final transcript can arrive while the verdict was
                        # waiting. Rebind before using its result, never release
                        # on an earlier turn just because it shares an epoch.
                        if checked_request != request:
                            verdict_key = None
                            await asyncio.sleep(0)
                            continue
                        if not self._decide(verdict, kind):
                            self.dropped_frames += len(held)
                            return
                        approved = key
                if held and (not required or approved == key):
                    item, size = held.popleft()
                    held_bytes -= size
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
                if verdict is not None and not verdict.done():
                    waiting.append(verdict)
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
                if len(held) > MAX_HELD_ITEMS or held_bytes > MAX_HELD_BYTES:
                    self.dropped_frames += len(held)
                    LOGGER.warning(
                        "Private output withheld | reason=buffer_limit | kind=%s", kind
                    )
                    if self._on_denied is not None:
                        self._on_denied(request)
                    return
        finally:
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
                request,
            )
            return True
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
