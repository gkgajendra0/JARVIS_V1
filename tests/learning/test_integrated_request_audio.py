"""Frozen request PCM, rather than the latest sound at transcript acceptance."""

import numpy as np
import pytest

from jarvis.identity.speaker_turn import InMemorySpeakerTurnCapture
from jarvis.voice.request_audio import RequestAudioBook


def feed(capture, clock, level, seconds):
    for _ in range(round(seconds * 50)):
        capture.push_frame(
            np.full(960, level, np.int16).tobytes(),
            sample_rate=48000,
            num_channels=1,
            samples_per_channel=960,
            observed_at_monotonic=clock[0],
        )
        clock[0] += 0.02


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
    feed(capture, clock, 9000, 0.3)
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
    book.onset(2, at=clock[0] + 0.3)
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
    book.onset(2, at=clock[0] + 0.3)
    feed(capture, clock, 9000, 2)
    book.speech_ended()
    book.open(2)
    assert not book.bind_input(2, "old")
    assert book.epoch_for_input("old") is None


@pytest.mark.parametrize("identity", [None, "", " ", 0])
def test_missing_native_identity_never_matches_unbound_audio(identity):
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    assert book.epoch_for_input(identity) is None
    assert book.settle(input_id=identity) == (True, None)
    assert not book.bind_input(1, identity)


def test_provider_generation_cannot_create_request_without_onset():
    clock, capture, book = environment()
    feed(capture, clock, 1000, 2)
    book.open(1)
    assert not book.bind_input(1, "unsolicited")
    assert book.pending_epochs() == ()
    book.onset(2, at=clock[0] + 0.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    assert book.bind_input(2, "real")
    assert book.settle(input_id="real")[1] is not None
    book.open(2)
    assert not book.bind_input(2, "continuation")


def test_unbound_multi_segment_request_is_not_authorized_by_last_speaker():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 9000, 2)
    book.speech_ended()
    book.onset(2, at=clock[0] + 0.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    book.open(2)
    assert book.bind_input(2, "combined")
    assert book.audio_for_input("combined").duration_seconds == pytest.approx(4)
    assert not book.acceptable_input("combined")
    assert book.settle(input_id="combined") == (True, None)


def test_rolled_out_prefix_is_not_certified():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 16)
    book.speech_ended()
    assert not book.bind_input(1, "truncated")


def test_grouped_request_keeps_all_segments_and_requires_consensus():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    feed(capture, clock, 0, 0.4)
    book.onset(2, at=clock[0] + 0.3)
    feed(capture, clock, 2000, 2)
    book.speech_ended()
    assert book.pending_epochs() == (2,)
    assert book.bind_input(2, "paused")
    complete = book.audio_for_input("paused")
    assert complete.duration_seconds == pytest.approx(4.4)
    assert not book.acceptable_input("paused")
    assert book.certify_consensus("paused")
    first, second = book.segments_for_input("paused")
    assert np.all(first.samples == 1000)
    assert np.all(second.samples[:19200] == 0)
    assert np.all(second.samples[19200:] == 2000)
    assert np.array_equal(
        np.concatenate([first.samples, second.samples]), complete.samples
    )
    assert book.settle(input_id="paused") == (True, complete)
    assert book.pending_epochs() == ()
    assert not book.certify_consensus("paused")


def test_grouped_request_verdict_requires_every_segment():
    from jarvis.voice.speaker_turn_evidence import combine_grouped_speaker_scores

    assert combine_grouped_speaker_scores([(0.7, "scored"), (0.6, "scored")])[0] == 0.6
    assert combine_grouped_speaker_scores([(0.7, "scored"), (0.2, "scored")])[0] == 0.2
    assert combine_grouped_speaker_scores([(0.7, "scored"), (None, "short")])[0] is None
    assert (
        combine_grouped_speaker_scores([(0.7, "scored"), (float("nan"), "bad")])[0]
        is None
    )


def test_expired_unbound_request_does_not_hold_wake_forever():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    assert book.awaiting_reply()
    clock[0] += 5
    assert not book.awaiting_reply()


def test_native_completion_only_marks_exact_request():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    assert book.bind_input(1, "first")
    book.onset(2, at=clock[0] + 0.3)
    feed(capture, clock, 2000, 2)
    book.speech_ended()
    assert book.bind_input(2, "second")
    assert book.turn_complete(input_id="missing") is None
    epoch, token = book.turn_complete(input_id="second")
    assert epoch == 2
    assert book.drop_completed(epoch, token)
    assert book.epoch_for_input("first") == 1


def test_grouped_request_rejects_changed_pcm_prefix():
    clock, capture, book = environment()
    book.onset(1, at=100.3)
    feed(capture, clock, 1000, 2)
    book.speech_ended()
    # Replace capture with a different signal at the same timestamps. It must
    # not be possible to certify the new PCM using the old segment verdict.
    capture.clear()
    clock[0] = 100.0
    feed(capture, clock, 9000, 2)
    book.onset(2, at=clock[0] + 0.3)
    feed(capture, clock, 2000, 2)
    book.speech_ended()
    assert not book.bind_input(2, "changed")
