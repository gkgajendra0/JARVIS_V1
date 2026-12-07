"""The audio of each spoken request, kept until its transcript is accepted.

Gemini starts a reply as soon as it hears the end of speech, but the stock
plugin publishes the final input transcript only with turn_complete, which
Gemini delays until it estimates that reply has finished playing (pinned
livekit-plugins-google 1.8.3, ``_handle_server_content``). For a long reply that
is 20 s or more after the speech (live, 1 Dec 2026: "Explain Snowflake
architecture in detail." accepted 20.1 s after it was said). The canonical
capture is a rolling window (``max_utterance_seconds``, 15 s), so by then the
request's speech has left it: the accepted turn was scored "no_speech_region"
or "speaker_quality_rejected", i.e. unknown, and the private wake ended.

This book keeps a bounded copy of each request's own audio from the moment
Gemini starts answering it until its transcript is accepted, and hands exactly
that audio to speaker verification at acceptance. It never scores or
authorizes anything itself; verification still happens on the accepted turn,
with the same threshold.

Which audio belongs to which request:

- A request opens when Gemini starts a reply for user speech that has no
  accepted transcript (one per local activity epoch). Its audio starts where
  the previous request's audio ended (or at the start of the capture since the
  last accepted turn), so speech Gemini merged across several local VAD
  segments stays in one request, as in the commit-time snapshot before.
- While no newer speech has begun, the copy is extended at each end of speech
  (Gemini may start replying on an interim transcript, mid-utterance).
- A local VAD onset after that closes every older request at the onset (less a
  small margin): speech that starts after Gemini began answering is a new
  request, and is never scored as part of the older one. Its audio is kept
  from that onset at once (provisionally), because Gemini may only answer it
  after the older turn completes, by which time it too has left the window.
- Transcripts arrive in the order Gemini answered, so an accepted user turn
  settles the oldest request Gemini has started answering; provisional
  segments are never settled until Gemini answers them.

Bounds: at most MAX_REQUESTS requests and MAX_REQUEST_SECONDS of audio each,
memory only; a request is dropped when Gemini's turn ends without words, and
everything is dropped when the wake closes.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from dataclasses import dataclass

import numpy as np

from jarvis.identity.speaker_turn import SpeakerTurnAudio

LOGGER = logging.getLogger(__name__)

MAX_REQUESTS = 4
MAX_REQUEST_SECONDS = 30.0
# Local VAD reports an onset shortly after speech began.
ONSET_MARGIN_SECONDS = 0.3
# Speech Gemini queued behind the turn it was answering: after that turn's
# transcript is accepted, Gemini starts answering the queued speech within
# about a second; past this it is not expected to (noise, nothing to say).
QUEUED_REPLY_SECONDS = 4.0


@dataclass
class _Request:
    epoch: int
    start: float | None  # monotonic floor; None = start of the capture
    end: float | None = None  # monotonic, once a newer request began
    audio: SpeakerTurnAudio | None = None
    answered: bool = True  # False: kept speech Gemini has not answered yet
    expect_until: float | None = None  # unanswered: reply expected until then
    completed: bool = False  # provider turn ended; final input follows synchronously
    input_id: str | None = None
    ambiguous: bool = False  # lost or uncertain acoustic boundary
    parts: tuple[SpeakerTurnAudio, ...] = ()
    consensus: bool = False


def _trim(audio: SpeakerTurnAudio | None, start, end) -> SpeakerTurnAudio | None:
    if audio is None or audio.start_monotonic is None:
        return audio
    rate = audio.sample_rate
    first = 0
    last = audio.samples.size
    if start is not None:
        first = max(0, round((start - audio.start_monotonic) * rate))
    if end is not None:
        last = min(last, round((end - audio.start_monotonic) * rate))
    if last - first <= 0:
        return None
    if first == 0 and last == audio.samples.size:
        return audio
    return SpeakerTurnAudio(
        samples=audio.samples[first:last].copy(),
        sample_rate=rate,
        start_monotonic=audio.start_monotonic + first / rate,
        end_monotonic=audio.start_monotonic + last / rate,
    )


def _merge(kept: SpeakerTurnAudio | None, fresh: SpeakerTurnAudio | None):
    """Earlier kept audio that has left the rolling window, then the fresh
    window from where the kept copy ends."""
    if kept is None or kept.start_monotonic is None:
        return fresh
    if fresh is None or fresh.start_monotonic is None:
        return kept
    if fresh.sample_rate != kept.sample_rate:
        return fresh
    if fresh.start_monotonic <= kept.start_monotonic:
        return fresh  # the window still holds everything kept
    head = _trim(kept, None, fresh.start_monotonic)
    if head is None:
        return fresh
    return SpeakerTurnAudio(
        samples=np.concatenate([head.samples, fresh.samples]),
        sample_rate=fresh.sample_rate,
        start_monotonic=head.start_monotonic,
        end_monotonic=fresh.end_monotonic,
    )


def _cap(audio: SpeakerTurnAudio | None) -> SpeakerTurnAudio | None:
    if audio is None:
        return None
    limit = int(MAX_REQUEST_SECONDS * audio.sample_rate)
    if audio.samples.size <= limit:
        return audio
    end = (
        None
        if audio.start_monotonic is None
        else audio.start_monotonic + limit / audio.sample_rate
    )
    return SpeakerTurnAudio(
        samples=audio.samples[:limit].copy(),
        sample_rate=audio.sample_rate,
        start_monotonic=audio.start_monotonic,
        end_monotonic=end,
    )


class RequestAudioBook:
    """Per wake. Not thread-safe: called on the event loop; the capture it
    reads has its own lock."""

    def __init__(self, capture, *, clock=time.monotonic, frozen=False) -> None:
        self._capture = capture
        self._clock = clock
        self._requests: OrderedDict[int, _Request] = OrderedDict()
        self._floor: float | None = None
        self._closed = False
        self._binding_lost = False
        self.frozen = frozen  # restricted integrated lab only
        self._retired_inputs: set[str] = set()
        self._speech_epoch: int | None = None

    def bind_input(self, epoch: int, input_id: str) -> bool:
        """Native input identity is immutable, including after settlement."""
        if (
            self._closed
            or not isinstance(input_id, str)
            or not input_id.strip()
            or input_id in self._retired_inputs
            or self._binding_lost
        ):
            return False
        existing = self.epoch_for_input(input_id)
        if existing is not None:
            return existing == epoch
        request = self._requests.get(epoch)
        if (
            request is None
            or request.ambiguous
            or request.input_id not in (None, input_id)
        ):
            return False
        request.input_id = input_id
        request.answered = True
        return True

    def epoch_for_input(self, input_id: str) -> int | None:
        if (
            self._closed
            or self._binding_lost
            or not isinstance(input_id, str)
            or not input_id.strip()
            or input_id in self._retired_inputs
        ):
            return None
        return next(
            (
                e
                for e, r in self._requests.items()
                if r.input_id == input_id and not r.ambiguous
            ),
            None,
        )

    def audio_for_input(self, input_id: str) -> SpeakerTurnAudio | None:
        epoch = self.epoch_for_input(input_id)
        request = self._requests.get(epoch)
        return (
            request.audio if request is not None and request.end is not None else None
        )

    def certify_consensus(self, input_id: str) -> bool:
        """Called only after the independent and native transcripts agree."""
        epoch = self.epoch_for_input(input_id)
        request = self._requests.get(epoch)
        if request is None or request.end is None or request.audio is None:
            return False
        request.consensus = True
        return True

    def waiting_boundary(self, input_id: str) -> bool:
        request = self._requests.get(self.epoch_for_input(input_id))
        return request is not None and request.end is None

    def needs_consensus(self, input_id: str) -> bool:
        """A closed, bound group still requires independent agreement."""
        request = self._requests.get(self.epoch_for_input(input_id))
        return bool(
            request is not None
            and request.end is not None
            and request.audio is not None
            and len(request.parts) > 1
            and not request.consensus
        )

    def acceptable_input(self, input_id: str) -> bool:
        epoch = self.epoch_for_input(input_id)
        request = self._requests.get(epoch)
        return bool(
            request is not None
            and request.end is not None
            and request.audio is not None
            and request.parts
            and (len(request.parts) == 1 or request.consensus)
        )

    def segments_for_input(self, input_id: str) -> tuple[SpeakerTurnAudio, ...]:
        if not self.acceptable_input(input_id):
            return ()
        return self._requests[self.epoch_for_input(input_id)].parts

    def _freeze_segment(self, request, *, until=None):
        self._refresh(request, until=until)
        audio = request.audio
        segment = audio
        if audio is not None and request.parts:
            # Verify that all previously frozen bytes still form the exact
            # prefix. Cover EVERY remaining sample, including inter-VAD gaps.
            prefix = np.concatenate([part.samples for part in request.parts])
            size = prefix.size
            boundary = request.parts[-1].end_monotonic
            if (
                audio.sample_rate != request.parts[0].sample_rate
                or audio.samples.size <= size
                or not np.array_equal(audio.samples[:size], prefix)
                or boundary is None
                or audio.end_monotonic is None
                or audio.end_monotonic <= boundary
            ):
                segment = None
            else:
                segment = SpeakerTurnAudio(
                    samples=audio.samples[size:].copy(),
                    sample_rate=audio.sample_rate,
                    start_monotonic=boundary,
                    end_monotonic=audio.end_monotonic,
                )
        if request.ambiguous or segment is None or segment.end_monotonic is None:
            request.ambiguous = True
            request.audio = None
            request.parts = ()
        else:
            request.parts += (segment,)
            request.end = segment.end_monotonic
        if not request.answered:
            request.expect_until = self._clock() + QUEUED_REPLY_SECONDS

    # --- lifecycle ---------------------------------------------------------

    def open(self, epoch: int) -> None:
        """Gemini started answering speech of this activity (no transcript)."""
        if self._closed or self._binding_lost:
            return
        if self.frozen:
            # Only local onset creates a request. Completion cleanup is by
            # exact input ID; do not retire a final awaiting its VAD boundary.
            return
        # The pinned provider emits final input in the same call as turn end.
        # A completed entry still present at the NEXT generation had no words.
        for old_epoch in [e for e, r in self._requests.items() if r.completed]:
            self.drop(old_epoch)
        kept = self._requests.get(epoch)
        if kept is not None:
            kept.answered = True
            if kept.end is None:
                self._refresh(kept)
            return
        request = _Request(epoch=epoch, start=self._floor)
        self._refresh(request)
        self._requests[epoch] = request
        self._bound()

    def speech_ended(self) -> None:
        """Local VAD: speech ended. Extend requests no newer speech closed."""
        if self.frozen:
            request = self._requests.get(self._speech_epoch)
            if request is not None and request.end is None:
                self._freeze_segment(request)
            return
        for request in self._requests.values():
            if request.end is None:
                self._refresh(request)

    def onset(self, epoch: int, at: float | None = None) -> None:
        """Local VAD: new speech began (activity ``epoch``). Older requests
        end here; the new speech belongs to a later request."""
        if self._closed:
            return
        at = self._clock() if at is None else at
        cut = at - ONSET_MARGIN_SECONDS
        self._speech_epoch = epoch
        if self.frozen:
            # One unbound provider request may span several local VAD segments.
            # Keep each independently verifiable clip AND the whole PCM for STT.
            unbound = [r for r in self._requests.values() if not r.answered]
            if unbound:
                previous = unbound[-1]
                valid = (
                    len(unbound) == 1
                    and not previous.ambiguous
                    and previous.end is not None
                    and epoch > previous.epoch
                    and len(previous.parts) < MAX_REQUESTS
                    and (previous.expect_until is None or at <= previous.expect_until)
                )
                for old in unbound:
                    self._requests.pop(old.epoch)
                if valid:
                    previous.epoch = epoch
                    previous.end = None
                    previous.expect_until = None
                    self._requests[epoch] = previous
                else:
                    # Never authorize a partial or uncertain acoustic group.
                    self._requests[epoch] = _Request(
                        epoch=epoch,
                        start=cut,
                        answered=False,
                        ambiguous=True,
                        expect_until=at + QUEUED_REPLY_SECONDS,
                    )
                self._bound()
                return
            for old in self._requests.values():
                if old.end is None and old.epoch < epoch:
                    self._freeze_segment(old, until=cut)
                if old.end is not None:
                    cut = max(cut, old.end)
            cut = max(cut, self._floor or 0)
            self._requests[epoch] = _Request(
                epoch=epoch,
                start=cut,
                answered=False,
            )
            self._bound()
            return
        if not self._requests:
            return  # nothing answered yet: speech so far stays one request
        for request in self._requests.values():
            if request.end is None and request.epoch < epoch:
                self._refresh(request, until=cut)
                request.end = cut
                self._advance_floor(request)
        if epoch not in self._requests:
            self._requests[epoch] = _Request(epoch=epoch, start=cut, answered=False)
            self._bound()

    def settle(
        self, *, input_id: str | None = None
    ) -> tuple[bool, SpeakerTurnAudio | None]:
        """A user transcript was accepted. ``(True, audio)``: the audio of the
        request it transcribes (the oldest pending; None if none was heard).
        ``(False, None)``: no request was pending; the caller scores the
        capture as before."""
        if self._binding_lost:
            return True, None  # never fall back to a newer rolling snapshot
        epoch = (
            self.epoch_for_input(input_id)
            if self.frozen
            else next((e for e, r in self._requests.items() if r.answered), None)
        )
        if epoch is None:
            return (True, None) if self.frozen else (False, None)
        if self.frozen and not self.acceptable_input(input_id):
            self.drop(epoch)
            return True, None
        request = self._requests.pop(epoch)
        if request.input_id is not None:
            self._retired_inputs.add(request.input_id)
        if self.frozen and request.end is None:
            self._advance_floor(request)
            return True, None  # no finalized acoustic boundary; never guess
        if request.end is None:
            self._refresh(request)
            request.end = (
                request.audio.end_monotonic
                if request.audio is not None
                else self._clock()
            )
        self._advance_floor(request)
        self._expect_queued_reply()
        return True, request.audio

    def turn_complete(
        self, *, input_id: str | None = None
    ) -> tuple[int, object] | None:
        """Mark only the request of the ending provider turn.

        Its final transcript may settle it synchronously just after this event.
        If none follows, the next generation retires it before opening a request.
        """
        if self.frozen:
            epoch = self.epoch_for_input(input_id)
            request = self._requests.get(epoch)
            if request is None or request.completed:
                return None
            request.completed = True
            self._expect_queued_reply()
            return epoch, request
        for epoch, request in self._requests.items():
            if request.answered and not request.completed:
                request.completed = True
                self._expect_queued_reply()
                return epoch, request
        return None

    def drop_completed(self, epoch: int, token: object) -> bool:
        """Retire this completed generation, never another using its epoch."""
        current = self._requests.get(epoch)
        if current is not None and current is not token:
            return False
        if current is not None:
            self.drop(epoch)
        return True

    def _expect_queued_reply(self) -> None:
        if any(r.answered and not r.completed for r in self._requests.values()):
            return
        until = self._clock() + QUEUED_REPLY_SECONDS
        for request in self._requests.values():
            if not request.answered and request.expect_until is None:
                request.expect_until = until

    def drop(self, epoch: int) -> None:
        """Gemini's turn for this activity ended without words: no transcript
        will settle it."""
        request = self._requests.pop(epoch, None)
        if request is not None:
            if request.input_id is not None:
                self._retired_inputs.add(request.input_id)
            if request.end is None:
                request.end = self._clock()
            self._advance_floor(request)
        self._expect_queued_reply()

    def close(self) -> None:
        self._closed = True
        self._requests.clear()
        self._retired_inputs.clear()

    # --- inspection --------------------------------------------------------

    @property
    def floor(self) -> float | None:
        """Audio before this belongs to settled or older requests."""
        return self._floor

    def awaiting_reply(self) -> bool:
        """Speech is kept that Gemini is still expected to answer: queued
        behind a turn it is answering, or for QUEUED_REPLY_SECONDS after."""
        now = self._clock()
        return any(
            not r.answered
            and not r.ambiguous
            and (r.expect_until is None or now < r.expect_until)
            for r in self._requests.values()
        )

    def next_answered(self) -> int | None:
        """The activity the next accepted user transcript belongs to: the
        oldest request Gemini has answered and not yet transcribed."""
        if self._binding_lost:
            return None
        return next((e for e, r in self._requests.items() if r.answered), None)

    def unanswered(self, epoch: int) -> bool:
        """Speech of this activity is kept but Gemini has not answered it."""
        request = self._requests.get(epoch)
        return request is not None and not request.answered

    def pending_epochs(self) -> tuple[int, ...]:
        return tuple(self._requests)

    def _bound(self) -> None:
        while len(self._requests) > MAX_REQUESTS:
            epoch = next(
                (e for e, r in self._requests.items() if not r.answered),
                next(iter(self._requests)),
            )
            dropped = self._requests.pop(epoch)
            if dropped.answered or self.frozen:
                # With an unanswered transcript missing from the queue, later
                # PCM cannot safely be assigned to incoming words in this wake.
                self._binding_lost = True
            self._advance_floor(dropped)
            LOGGER.warning(
                "Request audio dropped (too many pending) | epoch=%s", dropped.epoch
            )

    # --- internals ---------------------------------------------------------

    def _refresh(self, request: _Request, *, until: float | None = None) -> None:
        if self.frozen and (request.end is not None or request.ambiguous):
            return
        try:
            fresh = self._capture.snapshot_recent_audio(clear=False)
        except Exception:
            LOGGER.exception("Request audio snapshot failed")
            return
        if self.frozen and fresh is not None:
            kept = request.audio
            # These are detectable loss conditions, not a claim that callback
            # arrival timestamps prove uninterrupted ADC sampling.
            if (
                kept is not None
                and (
                    fresh.sample_rate != kept.sample_rate
                    or (
                        fresh.start_monotonic is not None
                        and kept.end_monotonic is not None
                        and fresh.start_monotonic
                        > kept.end_monotonic + 1 / fresh.sample_rate
                    )
                )
            ) or (
                kept is None
                and request.start is not None
                and fresh.start_monotonic is not None
                and fresh.start_monotonic > request.start + 1 / fresh.sample_rate
                and fresh.duration_seconds >= self._capture.max_turn_seconds
            ):
                request.ambiguous = True
                request.audio = None
                LOGGER.warning("Lab request rejected | reason=audio_boundary_lost")
                return
        fresh = _trim(fresh, request.start, until)
        merged = _trim(_merge(request.audio, fresh), request.start, until)
        if (
            self.frozen
            and merged is not None
            and merged.duration_seconds > MAX_REQUEST_SECONDS
        ):
            request.ambiguous = True
            request.audio = None
            return
        request.audio = _cap(merged)

    def _advance_floor(self, request: _Request) -> None:
        end = request.end
        if end is None and request.audio is not None:
            end = request.audio.end_monotonic
        if end is not None and (self._floor is None or end > self._floor):
            self._floor = end
