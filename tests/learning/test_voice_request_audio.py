"""A request's own audio is kept until its late transcript is verified.

Live voice test at e88bf78a (1 Dec 2026, lab memory-v1-voice-gate-e88bf78a-
d19e6076a9624f8f83b387df6d5bafc7): "Explain Snowflake architecture in detail."
was said at about 16:56:41; Gemini's held-back answer kept the final
transcript until turn_complete at 16:57:02.9 (its estimate of a long reply's
playback). By then the speech had left the 15 s rolling capture, so the turn
was scored "no_speech_region" (and in a second wake
"speaker_quality_rejected"): unknown; the private wake ended. The repair had
already given up at the old 20 s bound ("speaking fallback without project
context") 0.1 s before the transcript.

Here the real rolling capture (InMemorySpeakerTurnCapture, 15 s) is fed
real-time PCM whose level stands for who is speaking; the scorer and segment
gate look at the audio they are given. Nothing is lowered or bypassed: the
threshold is the production one and verification still happens only on the
accepted turn.
"""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest
import pytest_asyncio
from test_project_voice import Wake, settle
from test_project_voice import lab as project_lab
from test_voice_request_lifecycle import OTHER, OWNER, Harness, _until

from jarvis.identity.speaker_turn import InMemorySpeakerTurnCapture
from jarvis.voice import canonical_active_speaker_runtime as canonical
from jarvis.voice.speaker_turn_evidence import SpeakerTurnStatus

lab = project_lab
LATE = 22.0  # beyond the 15 s capture window and the old 20 s bound


@pytest_asyncio.fixture
async def heard(lab, learning, monkeypatch):
    voice = await lab.runtime()
    harness = Harness(voice, monkeypatch, learning.service, real_capture=True)
    seed = Wake(voice)
    await seed.ask("create project called Nepal trip", "Done.")
    await seed.ask("We will take the Jimny.", "Noted.")
    seed.close()
    await settle(voice)
    try:
        yield harness
    finally:
        await harness.stop()


def _status(harness, text):
    turn = next(t for t in harness.conversation.turns if t.text == text)
    evidence = harness.runtime._speaker_evidence.current(turn.turn_id)
    return None if evidence is None else evidence.status


# --- through the real session ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_transcript_arriving_after_the_window_is_verified_on_its_own_audio(
    heard,
):
    request = "Explain Snowflake architecture in detail."
    await heard.start()
    await heard.say(OWNER, 2.5)
    heard.gemini_answers(request, "A long answer.")  # held back: history exists
    project = heard.runtime._project_turns
    assert await _until(lambda: project.metrics.unprepared_responses_blocked == 1, 2)
    await asyncio.sleep(LATE)  # the speech leaves the rolling capture
    assert not heard.ended
    assert project.metrics.fallbacks == 0  # the repair is still waiting
    heard.gemini_turn_complete()
    assert await _until(lambda: request in heard.user_turns(), 2.0)
    assert await _until(lambda: _status(heard, request) is not None, 3.0)
    assert _status(heard, request) is SpeakerTurnStatus.OWNER
    assert await _until(lambda: project.metrics.repairs == 1, 3.0)
    answered = time.monotonic()
    heard.gemini_answers("", "Snowflake separates storage and compute.")
    heard.gemini_turn_complete()
    assert await _until(lambda: heard.heard_since(answered) > 0, 3.0)
    assert not heard.ended


@pytest.mark.asyncio
async def test_a_speaker_change_during_the_delay_is_scored_as_its_own_request(heard):
    """The owner asks; while Gemini's transcript is delayed another person
    speaks. Each transcript is verified on its own speaker's audio: the
    owner's stays the owner's, the other person's is not the owner's."""
    owner_request = "Explain Snowflake architecture in detail."
    other_request = "Tell me the hotel too."
    await heard.start()
    await heard.say(OWNER, 2.5)
    heard.gemini_answers(owner_request, "A long answer.")
    await asyncio.sleep(3.0)
    await heard.say(OTHER, 2.5)  # new speech after Gemini began answering
    await asyncio.sleep(LATE - 6.0)
    assert not heard.ended
    heard.gemini_turn_complete()  # the owner's turn ends: its transcript
    assert await _until(lambda: owner_request in heard.user_turns(), 2.0)
    assert await _until(lambda: _status(heard, owner_request) is not None, 3.0)
    assert _status(heard, owner_request) is SpeakerTurnStatus.OWNER
    # The owner's history is now in the model (verified owner turn); the
    # newer speech supersedes the owner's held answer, as before. The wake
    # stays open for Gemini's reply to the queued speech.
    project = heard.runtime._project_turns
    assert await _until(lambda: project.private_released, 4.0)
    await asyncio.sleep(1.5)
    assert not heard.ended
    replied = time.monotonic()
    heard.gemini_answers(other_request, "The Yak and Yeti.")  # answers the other
    await asyncio.sleep(1.5)  # its transcript is still coming
    assert heard.heard_since(replied) == 0  # never released on the owner's turn
    heard.gemini_turn_complete()
    assert await _until(lambda: other_request in heard.user_turns(), 2.0)
    assert await _until(lambda: _status(heard, other_request) is not None, 3.0)
    assert _status(heard, other_request) is SpeakerTurnStatus.NON_OWNER
    await asyncio.sleep(2.0)
    assert heard.heard_since(replied) == 0  # a non-owner's reply is never heard


@pytest.mark.asyncio
async def test_closing_the_wake_during_the_delay_drops_the_kept_audio(heard):
    await heard.start()
    book = heard.runtime._request_audio
    await heard.say(OWNER, 2.5)
    started = time.monotonic()
    heard.gemini_answers("Explain Snowflake architecture in detail.", "A long one.")
    assert await _until(lambda: book.pending_epochs() != (), 2.0)
    heard.runtime._active_end.set()
    await asyncio.wait_for(heard.task, 15)
    assert book.pending_epochs() == ()
    assert heard.runtime._request_audio is None
    assert heard.capture.snapshot_recent_audio(clear=False) is None  # released
    assert heard.heard_since(started) == 0


@pytest.mark.asyncio
async def test_a_provider_turn_that_never_completes_is_capped(heard, monkeypatch):
    monkeypatch.setattr(canonical, "FINAL_INPUT_WAIT_SECONDS", 3.0)
    await heard.start()
    await heard.say(OWNER, 2.0)
    started = time.monotonic()
    heard.gemini_answers("Explain Snowflake architecture in detail.", "A long one.")
    assert await _until(lambda: heard.ended, 12.0)  # cap, then normal expiry
    assert heard.heard_since(started) == 0


# --- the book on the real capture ------------------------------------------------


def _book(capture, clock):
    from jarvis.voice.request_audio import RequestAudioBook

    return RequestAudioBook(capture, clock=clock)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _feed(capture, clock, level, seconds):
    frames = int(seconds * 50)
    for _ in range(frames):
        capture.push_frame(
            np.full(320, level, dtype=np.int16).tobytes(),
            sample_rate=16_000,
            num_channels=1,
            samples_per_channel=320,
            observed_at_monotonic=clock.now,
        )
        clock.now += 0.02


def _who(audio):
    speech = audio.samples[audio.samples != 0]
    return {int(v): int(np.count_nonzero(speech == v)) for v in np.unique(speech)}


def test_kept_audio_outlives_the_rolling_window_and_settles_once():
    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    _feed(capture, clock, 0, 1.0)
    _feed(capture, clock, OWNER, 2.5)
    book.open(1)
    book.speech_ended()
    _feed(capture, clock, 0, 25.0)  # longer than the window
    assert capture.snapshot_recent_audio(clear=False).samples.max() == 0
    settled, audio = book.settle()
    assert settled
    assert _who(audio) == {OWNER: 2.5 * 16_000}
    assert book.settle() == (False, None)  # nothing else pending


def test_speech_after_gemini_began_answering_is_a_separate_request():
    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    _feed(capture, clock, OWNER, 2.5)
    book.open(1)  # Gemini answers the owner
    _feed(capture, clock, 0, 1.0)
    onset = clock.now
    _feed(capture, clock, OTHER, 2.5)
    book.onset(2, at=onset + 0.3)  # local VAD reports it a little late
    book.speech_ended()
    book.open(2)
    _feed(capture, clock, 0, 20.0)
    _, first = book.settle()
    _, second = book.settle()
    assert set(_who(first)) == {OWNER}
    assert set(_who(second)) == {OTHER}


def test_merged_speech_before_gemini_answers_stays_one_request():
    """Gemini may answer speech from two people with no pause as one turn;
    both are scored together, as the commit-time snapshot always did, never
    split so that only the owner's part is verified."""
    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    _feed(capture, clock, OTHER, 2.0)
    book.onset(2)  # local VAD split, but no request was open yet
    _feed(capture, clock, OWNER, 2.0)
    book.open(2)
    _, audio = book.settle()
    assert set(_who(audio)) == {OTHER, OWNER}


def test_a_turn_without_words_drops_its_audio_and_moves_the_floor():
    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    _feed(capture, clock, OTHER, 2.0)  # a cough Gemini answered
    book.open(1)
    book.drop(1)  # its turn ended with no input words
    _feed(capture, clock, OWNER, 2.5)
    book.open(2)
    _, audio = book.settle()
    assert set(_who(audio)) == {OWNER}


def test_kept_audio_and_pending_requests_are_bounded():
    from jarvis.voice import request_audio

    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    for epoch in range(1, request_audio.MAX_REQUESTS + 3):
        _feed(capture, clock, OWNER, 1.0)
        book.onset(epoch)
        book.open(epoch)
    assert len(book.pending_epochs()) == request_audio.MAX_REQUESTS
    long = _book(capture, clock)
    for _ in range(4):  # a 60 s request, extended at each end of speech
        _feed(capture, clock, OWNER, 14.0)
        long.open(99)
        long.speech_ended()
    _, audio = long.settle()
    assert audio.samples.size <= request_audio.MAX_REQUEST_SECONDS * 16_000
    long.close()
    assert long.pending_epochs() == ()


def test_capture_keeps_audio_after_a_settled_request():
    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    _feed(capture, clock, OWNER, 2.0)
    cut = clock.now
    _feed(capture, clock, OTHER, 2.0)
    capture.discard_before(cut)
    kept = capture.snapshot_recent_audio(clear=False)
    assert set(_who(kept)) == {OTHER}


def test_evicted_answered_request_cannot_shift_transcripts_to_newer_audio():
    from jarvis.voice import request_audio

    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    for epoch in range(1, request_audio.MAX_REQUESTS + 2):
        book.onset(epoch)
        _feed(capture, clock, OWNER, 2.0)
        book.open(epoch)
    # The first transcript may still arrive. Losing its identity must not
    # silently assign it to any later request's speaker evidence.
    assert book.next_answered() is None
    assert book.settle() == (True, None)


def test_wordless_turn_bounds_queued_speech_even_without_another_generation():
    clock = _Clock()
    capture = InMemorySpeakerTurnCapture(max_turn_seconds=15.0)
    book = _book(capture, clock)
    _feed(capture, clock, OWNER, 2.0)
    book.open(1)
    book.onset(2)
    _feed(capture, clock, OTHER, 2.0)
    book.speech_ended()
    book.drop(1)  # no transcript: settle() is never called
    clock.now += 5.0
    assert not book.awaiting_reply()
