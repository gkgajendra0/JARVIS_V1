"""Frozen request PCM, rather than the latest sound at transcript acceptance."""

import numpy as np
import pytest

from jarvis.identity.speaker_turn import InMemorySpeakerTurnCapture
from jarvis.voice.request_audio import RequestAudioBook


def feed(capture, clock, level, seconds):
    for _ in range(round(seconds * 50)):
        capture.push_frame(
            np.full(960, level, np.int16).tobytes(),
            sample_rate=48000, num_channels=1, samples_per_channel=960,
            observed_at_monotonic=clock[0],
        )
        clock[0] += .02


def environment():
    clock = [100.0]
    capture = InMemorySpeakerTurnCapture()
    book = RequestAudioBook(capture, clock=lambda: clock[0], frozen=True)
    return clock, capture, book


def test_late_noise_cannot_replace_request_audio_or_advance_its_end():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 3.4)
    book.speech_ended()
    book.open(1)
    assert book.bind_input(1, "input-1")
    original = book.audio_for_input("input-1")
    feed(capture, clock, 0, 10)
    feed(capture, clock, 9000, .3)
    _, scored = book.settle(input_id="input-1")
    assert scored is original
    assert scored.duration_seconds == pytest.approx(3.4)
    assert np.all(scored.samples == 1000)
    assert book.floor == pytest.approx(103.4)


def test_transcript_identity_cannot_consume_another_speakers_audio():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    book.open(1)
    book.bind_input(1, "owner")
    book.onset(2, at=clock[0] + .3)
    feed(capture, clock, 9000, 2)
    book.speech_ended()
    book.open(2)
    book.bind_input(2, "other")
    assert book.settle(input_id="missing") == (True, None)
    _, other = book.settle(input_id="other")
    assert np.all(other.samples == 9000)
    _, owner = book.settle(input_id="owner")
    assert np.all(owner.samples == 1000)
    assert book.settle(input_id="owner") == (True, None)


def test_late_native_input_cannot_rebind_a_retired_identity():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    book.open(1)
    assert book.bind_input(1, "old")
    book.settle(input_id="old")
    book.onset(2, at=clock[0]+.3)
    feed(capture, clock, 9000, 2)
    book.speech_ended()
    book.open(2)
    assert not book.bind_input(2, "old")
    assert book.epoch_for_input("old") is None
