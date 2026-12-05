"""Opt-in lab transcript consensus, never speaker or operation authority.

Only independently completed audio transcription matching a specific native
pending transcript can finalize that exact input. Local silence merely ends
the clip: it is not itself a final transcript or permission to play anything.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
import wave
from collections import deque
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)
_TRANSCRIPTION_TIMEOUT_SECONDS = 8.0


@dataclass
class _Utterance:
    start: float
    epoch: int
    ended: float | None = None
    started_request: bool = False
    done: bool = False
    input_id: str | None = None
    native_final: str | None = None
    deadline: float | None = None
    bound_audio: object | None = None


class ParallelInputFinalizer:
    def __init__(self, bridge, transcribe, *, quiet_seconds=0.9, max_calls=12):
        self.bridge = bridge
        self.transcribe = transcribe
        self.quiet_seconds = quiet_seconds
        self.max_calls = max_calls
        self.calls = 0
        self._frames = deque(maxlen=3000)
        self._group = None
        self._timer = None
        self._tasks = set()
        self._closed = False
        self._speaking = False
        session = bridge.livekit_session
        session.on("user_state_changed", self._activity_event)
        session.on("user_input_transcribed", self._transcribed)
        bridge.add_close_observer(self.close)
        bridge.lab_consensus_wait = self._wait_for_consensus

    def observe_frame(self, frame, observed_at):
        if self._closed:
            return
        if frame.sample_rate != 48000 or frame.num_channels != 1:
            self.close()
            LOGGER.warning("Parallel input unavailable | reason=unsupported_pcm")
            return
        self._frames.append((observed_at, bytes(frame.data)))

    def _boundary(self):
        model = self.bridge.livekit_session.llm
        for _ in range(4):
            boundary = getattr(model, "_jarvis_input_boundary", None)
            if boundary is not None:
                return boundary
            model = getattr(model, "inner", None)
            if model is None:
                break
        return None

    def _activity_event(self, event):
        if self._closed:
            return
        if event.new_state == "speaking":
            # Block an in-flight completion immediately. Read the activity id
            # next tick: SDK event listeners are a set, not registration ordered.
            self._speaking = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        asyncio.get_running_loop().call_soon(self._activity, event)

    def _activity(self, event):
        if self._closed:
            return
        now = time.monotonic()
        if event.new_state == "speaking":
            self._speaking = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            group = self._group
            if group is None or group.started_request or group.done:
                group = _Utterance(
                    now - 0.4, self.bridge.conversation.user_activity_epoch
                )
                self._group = group
            group.epoch = self.bridge.conversation.user_activity_epoch
            group.ended = None
            return
        if event.new_state != "listening" or self._group is None:
            return
        self._speaking = False
        self._group.ended = now
        self._timer = asyncio.get_running_loop().call_later(
            self.quiet_seconds, self._attempt
        )

    def _pending_consensus(self, identity):
        group = self._group
        book = getattr(self.bridge, "_jarvis_request_audio", None)
        if (
            self._closed
            or self._speaking
            or group is None
            or group.done
            or not group.started_request
            or group.input_id != identity
            or group.deadline is None
            or group.deadline <= time.monotonic()
            or self.bridge.conversation.user_activity_epoch != group.epoch
            or book is None
            or not book.frozen
            or not book.needs_consensus(identity)
            or book.epoch_for_input(identity) != group.epoch
            or book.audio_for_input(identity) is not group.bound_audio
        ):
            return None
        return group

    def _wait_for_consensus(self, identity, text):
        """Bridge's exact native final may wait for an already running call."""
        group = self._pending_consensus(identity)
        if group is None or (
            group.native_final is not None and group.native_final != text
        ):
            return None
        group.native_final = text
        return max(0.0, group.deadline - time.monotonic())

    def _transcribed(self, event):
        if self._closed or self._group is None:
            return
        if event.is_final:
            # Native completion wins; do not pay for or replay another final.
            if (
                self._group.input_id == getattr(event, "item_id", None)
                and self._group.input_id is not None
            ):
                # A native final is not enough for a grouped request. Listener
                # registration order is unspecified; do not cancel the evidence
                # that the bridge needs, even if its handler has not run yet.
                if self._pending_consensus(self._group.input_id) is not None:
                    return
                self._group.done = True
                for task in self._tasks:
                    if task is not asyncio.current_task():
                        task.cancel()
            return
        group = self._group
        if (
            group.ended is not None
            and time.monotonic() >= group.ended + self.quiet_seconds
        ):
            self._attempt()

    def _attempt(self):
        if self._timer is not None:
            self._timer.cancel()
        self._timer = None
        group = self._group
        if (
            self._closed
            or getattr(
                self.bridge.livekit_session, "_jarvis_private_wake_closing", False
            )
            or self._speaking
            or group is None
            or group.done
            or group.started_request
            or group.ended is None
            or self.calls >= self.max_calls
            or self.bridge.conversation.user_activity_epoch != group.epoch
        ):
            return
        book = getattr(self.bridge, "_jarvis_request_audio", None)
        if (
            not (book is not None and book.frozen)
            and self.bridge.user_turn_activity() != group.epoch
        ):
            self._retry_ready(group)
            return
        boundary = self._boundary()
        token = boundary[0]() if boundary is not None else None
        if token is None:
            self._retry_ready(group)
            return
        if book is not None and book.frozen:
            if book.epoch_for_input(token[1]) != group.epoch:
                self._retry_ready(group)
                return
            audio = book.audio_for_input(token[1])
            if audio is None or audio.sample_rate != 48000:
                self._retry_ready(group)
                return
            payload = audio.samples.tobytes()
            group.bound_audio = audio
        else:
            entries = [
                (t, b)
                for t, b in self._frames
                if group.start <= t <= group.ended + 0.25
            ]
            if not entries or group.ended - group.start > 25:
                return
            if self._frames[0][0] > group.start + 0.5:
                return  # Never certify a clip whose beginning rolled out.
            payload = b"".join(b for _, b in entries)
        if len(payload) > 25 * 48000 * 2:
            return
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(payload)
        self.calls += 1
        group.started_request = True
        group.input_id = token[1]
        group.deadline = time.monotonic() + _TRANSCRIPTION_TIMEOUT_SECONDS
        task = asyncio.create_task(
            self._finish(group, boundary, token, buffer.getvalue())
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _retry_ready(self, group):
        # The SDK can emit its first transcript before speech-created handlers
        # have established the request/audio binding. Wait boundedly; never
        # interpret a missing or older binding as permission for this request.
        if time.monotonic() < group.ended + 4:
            self._timer = asyncio.get_running_loop().call_later(0.05, self._attempt)

    def _request_still_bound(self, group, token):
        book = getattr(self.bridge, "_jarvis_request_audio", None)
        if book is not None and book.frozen:
            return book.epoch_for_input(token[1]) == group.epoch
        return self.bridge.user_turn_activity() == group.epoch

    async def _finish(self, group, boundary, token, wav):
        started = time.monotonic()
        try:
            async with asyncio.timeout(_TRANSCRIPTION_TIMEOUT_SECONDS):
                text = await self.transcribe(wav, token[2].isascii())
            if (
                self._closed
                or getattr(
                    self.bridge.livekit_session, "_jarvis_private_wake_closing", False
                )
                or self._speaking
                or self._group is not group
                or group.done
                or self._boundary() is not boundary
                or self.bridge.conversation.user_activity_epoch != group.epoch
                or not self._request_still_bound(group, token)
                or not isinstance(text, str)
                or not text.strip()
            ):
                return
            if group.native_final is None:
                group.done = True
                accepted = boundary[1](token, text)
            else:
                # The provider generation is already final. Do not synthesize
                # another final or depend on pending() returning a completed
                # generation. Certify only the same frozen request and exact
                # final words, using the original strict transcript contract.
                from jarvis.voice.gemini_input_finality import transcript_key

                book = self.bridge._jarvis_request_audio
                accepted = (
                    self._pending_consensus(token[1]) is group
                    and bool(transcript_key(text))
                    and transcript_key(token[2]) == transcript_key(text)
                    and transcript_key(group.native_final) == transcript_key(text)
                    and book.certify_consensus(token[1])
                )
            LOGGER.info(
                "Parallel input finalized | matched=%s epoch=%s elapsed_ms=%.0f",
                accepted,
                group.epoch,
                (time.monotonic() - started) * 1000,
            )
        except Exception as exc:  # noqa: BLE001 - native protected path stays intact
            LOGGER.warning("Parallel input unavailable | error=%s", type(exc).__name__)
        finally:
            group.done = True
            if (
                not self._closed
                and group.native_final is not None
                and self.bridge.has_deferred_lab_input(group.input_id)
            ):
                # Success replays the one deferred native final; mismatch,
                # cancellation or failure remains a protected rejection.
                self.bridge.flush_lab_input()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
        for task in self._tasks:
            task.cancel()
        self._frames.clear()

    async def aclose(self):
        self.close()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
