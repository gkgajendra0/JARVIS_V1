"""Recover silent realtime replies only under their originating response lease."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jarvis.config import JarvisConfig
from jarvis.conversation import ConversationRole, ConversationSession, ConversationTurn
from jarvis.voice.media_devices_audio import PlaybackQualitySnapshot
from jarvis.voice.request_binding import VoiceInvocation
from jarvis.voice.scripted_speech import ScriptedSpeech, build_scripted_speech
from jarvis.voice.voice_output_safety import (
    non_user_facing_reason,
    strip_self_narration,
)

LOGGER = logging.getLogger(__name__)

_SILENT_RMS_DBFS = -55.0
_SILENT_PEAK_ABS = 512
_QUALITY_WAIT_SECONDS = 10.0
_QUALITY_POLL_SECONDS = 0.02
_NO_AUDIO_GRACE_SECONDS = 1.5


def needs_scripted_recovery(quality: PlaybackQualitySnapshot) -> bool:
    """Return True only for objectively near-silent completed assistant audio."""
    return (
        not quality.interrupted
        and quality.rms_dbfs <= _SILENT_RMS_DBFS
        and quality.peak_abs <= _SILENT_PEAK_ABS
    )


@dataclass(slots=True)
class _RecoveryLease:
    invocation: VoiceInvocation
    output: Any
    renderer_generation: int
    baseline_sequence: int
    scheduled: bool = False


class _LeasedOutput:
    """Delegate SDK output events, but never admit PCM from an expired producer."""

    def __init__(self, output, current: Callable[[], bool]) -> None:
        self.output = output
        self.current = current
        self.submitted = False
        # Renderer generation the replay's PCM entered. A clear since then has
        # already settled it; a later generation may hold newer audio.
        self.generation: int | None = None

    def __getattr__(self, name):
        return getattr(self.output, name)

    async def capture_frame(self, frame) -> None:
        if not self.current():
            raise asyncio.CancelledError
        if not self.submitted:
            self.generation = self.output.playback_generation
        self.submitted = True
        # The renderer repeats this check after its capture lock / backpressure
        # wait, before each native submission. A wrapper-only check is not enough.
        await self.output.capture_frame(frame, lease_current=self.current)
        if not self.current():
            raise asyncio.CancelledError

    def flush(self) -> None:
        if not self.current():
            raise asyncio.CancelledError
        self.output.flush()


class SilentRealtimeAudioRecovery:
    """Replay only a uniquely correlated, still-current assistant reply."""

    def __init__(
        self,
        config: JarvisConfig,
        *,
        conversation: ConversationSession,
        output_getter: Callable[[], Any],
        speech_factory: Callable[
            [JarvisConfig], ScriptedSpeech
        ] = build_scripted_speech,
    ) -> None:
        self._config = config
        self._conversation = conversation
        self._output_getter = output_getter
        self._speech_factory = speech_factory
        self._lease: _RecoveryLease | None = None
        self._active_replay: tuple[_RecoveryLease, _LeasedOutput] | None = None
        self._allow_unplayed = None
        self._replayed = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    def bind_unplayed_turn_policy(self, *, allow, replayed=None) -> None:
        """Preserve the project response gate; no unleased realtime fallback."""
        self._allow_unplayed = allow
        self._replayed = replayed

    @staticmethod
    def _settle_replay(lease: _RecoveryLease, proxy: _LeasedOutput) -> None:
        """Settle replay PCM exactly once, never audio from a later generation.

        The renderer's clear settles its open and pending segments as
        interrupted and advances its generation, so a second call is a no-op.
        """
        if not proxy.submitted or proxy.generation is None:
            return
        try:
            if lease.output.playback_generation != proxy.generation:
                return
            lease.output.clear_buffer()
        except Exception:
            # Never replace the replay's original failure with a cleanup error.
            LOGGER.exception("Could not settle scripted recovery audio")

    def invalidate(self) -> None:
        self._lease = None
        active, self._active_replay = self._active_replay, None
        if active is not None:
            self._settle_replay(*active)
        for task in tuple(self._tasks):
            task.cancel()

    def close(self) -> None:
        self._closed = True
        self.invalidate()

    def observe_user_state(self, event) -> None:
        if event.new_state == "speaking":
            self.invalidate()

    def observe_speech(self, event) -> None:
        # A new response or system speech invalidates old recovery even when
        # there was no new owner utterance. Bind before any PCM is rendered.
        self.invalidate()
        if self._closed or getattr(event, "source", None) != "generate_reply":
            return
        handle = event.speech_handle
        request = self._conversation.response_request(handle.id)
        output = self._output_getter()
        if request is None or output is None:
            return
        invocation = VoiceInvocation(self._conversation, request, handle)
        if not invocation.is_current():
            return
        started = getattr(output, "started_segment_sequence", None)
        generation = getattr(output, "playback_generation", None)
        quality = output.last_completed_quality
        completed = quality.sequence if quality is not None else 0
        if (
            not isinstance(started, int)
            or not isinstance(generation, int)
            or started != completed
        ):
            # Another segment is pending or the renderer cannot expose an exact
            # boundary. Do not attribute its eventual quality to this response.
            return
        self._lease = _RecoveryLease(invocation, output, generation, started)

    def _release_replay(
        self, lease: _RecoveryLease, proxy: _LeasedOutput, *, settle: bool
    ) -> None:
        if self._active_replay is None or self._active_replay[1] is not proxy:
            # Invalidation already took ownership and settled it.
            return
        self._active_replay = None
        if settle:
            self._settle_replay(lease, proxy)

    def _current(self, lease: _RecoveryLease) -> bool:
        return (
            not self._closed
            and self._lease is lease
            and lease.invocation.is_current()
            and self._output_getter() is lease.output
            and lease.output.playback_generation == lease.renderer_generation
        )

    def observe_turn(self, turn: ConversationTurn) -> None:
        lease = self._lease
        if lease is None:
            return
        if turn.role is ConversationRole.USER:
            # The first final transcript of the bound activity may legitimately
            # arrive after speech_created; only a different request revokes it.
            if not self._current(lease):
                self.invalidate()
            return
        if lease.scheduled or not self._current(lease):
            return
        handle = lease.invocation.speech_handle
        if not turn.external_item_id or not any(
            item.id == turn.external_item_id for item in handle.chat_items
        ):
            return
        lease.scheduled = True
        if turn.interrupted:
            return
        task = asyncio.create_task(
            self._recover_turn(turn, lease),
            name=f"jarvis-silent-audio-recovery-{turn.turn_id[:8]}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _quality_for_lease(
        self, lease: _RecoveryLease
    ) -> tuple[PlaybackQualitySnapshot | None, bool]:
        """Return exact segment evidence, or an explicitly unplayed response."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _QUALITY_WAIT_SECONDS
        no_audio_deadline = loop.time() + _NO_AUDIO_GRACE_SECONDS
        expected = lease.baseline_sequence + 1
        while self._current(lease):
            started = lease.output.started_segment_sequence
            quality = lease.output.last_completed_quality
            if started > expected:
                return None, False
            if started == expected and quality is not None:
                if quality.sequence == expected:
                    return quality, False
                if quality.sequence > expected:
                    return None, False
            if started == lease.baseline_sequence and loop.time() >= no_audio_deadline:
                return None, True
            if loop.time() >= deadline:
                return None, False
            await asyncio.sleep(_QUALITY_POLL_SECONDS)
        return None, False

    async def _recover_turn(
        self, turn: ConversationTurn, lease: _RecoveryLease
    ) -> None:
        # The SDK adds every assistant item to this handle before yielding
        # back to the event loop. A single segment cannot be assigned to one
        # of several messages without message-level audio provenance.
        assistant_items = [
            item
            for item in lease.invocation.speech_handle.chat_items
            if getattr(item, "role", None) == "assistant"
        ]
        if len(assistant_items) != 1 or assistant_items[0].id != turn.external_item_id:
            return
        quality, unplayed = await self._quality_for_lease(lease)
        if not self._current(lease):
            return
        if unplayed:
            if self._allow_unplayed is None:
                return
            try:
                if self._allow_unplayed(turn) is not True:
                    return
            except Exception:
                LOGGER.exception("Unplayed-turn gate check failed")
                return
        elif quality is None or not needs_scripted_recovery(quality):
            return

        text = strip_self_narration(turn.text).strip()
        if not text or non_user_facing_reason(text) is not None:
            return
        if not self._current(lease):
            return

        proxy = _LeasedOutput(lease.output, lambda: self._current(lease))
        # Ownership is held until the replay's PCM has played out or has been
        # settled; invalidation in between settles it through this record.
        self._active_replay = (lease, proxy)
        speech = None
        played = False
        spoken = False
        try:
            speech = self._speech_factory(self._config)
            if not self._current(lease):
                return
            LOGGER.warning(
                "Recovering silent assistant turn | turn_id=%s", turn.turn_id
            )
            # speak() returns only after the renderer reported the segment's
            # playback finished (bounded by its playback timeout).
            await speech.speak(proxy, text)
            played = True
            spoken = self._current(lease)
        except asyncio.CancelledError:
            self._release_replay(lease, proxy, settle=True)
            raise
        except Exception:
            # A new realtime generation would have no lease from this response.
            # Never retry through that older unguarded fallback.
            LOGGER.exception("Scripted TTS recovery failed | turn_id=%s", turn.turn_id)
            self._release_replay(lease, proxy, settle=True)
        finally:
            try:
                if speech is not None:
                    await speech.aclose()
            except Exception:
                LOGGER.exception("Scripted TTS close failed | turn_id=%s", turn.turn_id)
            finally:
                self._release_replay(lease, proxy, settle=not played)

        if unplayed and spoken and self._current(lease) and self._replayed is not None:
            recovered = lease.output.last_completed_quality
            if (
                recovered is not None
                and recovered.sequence > lease.baseline_sequence
                and not recovered.interrupted
                and not needs_scripted_recovery(recovered)
            ):
                self._replayed(turn)
