"""Owner, 26 Dec 2026: "I'm hearing 2 voices ... this local voice is bad"."""

from __future__ import annotations

import asyncio
import types

import pytest

from jarvis.voice import livekit_session, own_voice
from jarvis.voice.livekit_session import gemini_recorder
from jarvis.voice.own_voice import OwnVoice, is_reading_of
from jarvis.voice.system_speech import SystemSpeaker


def pcm(seconds):
    return b"\1\0" * int(own_voice.SAMPLE_RATE * seconds)


class Recorder:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def __call__(self, texts):
        self.asked.append(list(texts))
        await asyncio.sleep(0)
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        return [(pcm(1), text) if answer is None else answer for text in texts]


def test_joined_words_are_the_same_sentence():
    # Owner PC, 26 Dec: refused, and the question came 8 s later.
    text = "Should I close EA SPORTS FC™ 26?"
    heard = "Should I closeEA SPORTSFC™ 26?"
    assert is_reading_of(text, (pcm(4), heard), exact=False)
    assert is_reading_of(text, (pcm(4), heard), exact=True)
    assert not is_reading_of(text, (pcm(4), "I cannot do that for you"), exact=False)


def test_a_transcript_that_stops_early_is_not_a_wrong_reading():
    text = "EA SPORTS FC™ 26 is closed."
    assert is_reading_of(text, (pcm(3.2), " EA SPORTS F C ™"), exact=False)
    assert not is_reading_of(text, (pcm(3.2), " EA SPORTS F C ™"), exact=True)
    assert not is_reading_of(text, (pcm(1.2), " EA SPORTS F C ™"), exact=False)


@pytest.mark.asyncio
async def test_expected_sentences_are_ready_when_needed_and_kept(tmp_path):
    first = Recorder()
    voice = OwnVoice(first, folder=tmp_path, identity="live|Charon")
    voice.expect(["VODKA is open.", "VODKA is closed."])
    # Needed while it is being recorded: not recorded twice.
    assert await voice.sentence("VODKA is open.") == pcm(1)
    await asyncio.gather(*voice._expected)
    assert voice.ready("VODKA is closed.") == pcm(1)
    assert first.asked == [["VODKA is open."], ["VODKA is closed."]]
    # After a restart nothing is recorded again.
    again = Recorder()
    voice = OwnVoice(again, folder=tmp_path, identity="live|Charon")
    assert await voice.sentence("VODKA is closed.") == pcm(1)
    assert again.asked == []


@pytest.mark.asyncio
async def test_an_uncertain_reading_is_not_kept_for_later_days(tmp_path):
    text = "EA SPORTS FC 26 is closed."
    voice = OwnVoice(Recorder((pcm(3), "EA SPORTS FC")), folder=tmp_path)
    assert await voice.sentence(text) == pcm(3)
    assert list(tmp_path.iterdir()) == []


def test_only_the_sentence_itself_is_accepted():
    ok = "Okay, I left VODKA open."
    assert is_reading_of(ok, (pcm(1.8), "Okay, I left Vodka open."), exact=True)
    # Heard on the owner's PC: the instructions, read aloud.
    echo = "Say exactly this, briefly, in the language the user is speaking"
    assert not is_reading_of("The game is stopped.", (pcm(5), echo), exact=False)
    assert not is_reading_of(ok, (pcm(0), ok), exact=False)  # an empty sound
    assert not is_reading_of(ok, (pcm(20), ok), exact=False)  # more than it says
    assert not is_reading_of(ok, (pcm(1), "Sure."), exact=False)
    assert is_reading_of(
        "FC 26 is closed now.", (pcm(2), "FC twenty-six is closed now."), exact=False
    )
    assert is_reading_of("क्या मैं इसे बंद करूँ?", (pcm(2), "क्या मैं इसे बंद करूँ"), exact=True)


@pytest.mark.asyncio
async def test_fixed_sentences_are_recorded_once_and_kept(tmp_path):
    first = Recorder((pcm(1), "Sure, one moment"), None)
    voice = OwnVoice(first, folder=tmp_path, identity="live|Charon")
    assert await voice.prepare(("One moment.", "Done.")) == 2
    assert len(first.asked) == 2  # the wrong reading was not kept
    again = Recorder()
    voice = OwnVoice(again, folder=tmp_path, identity="live|Charon")
    assert await voice.prepare(("One moment.", "Done.")) == 2
    assert again.asked == []
    assert voice.ready("Done.") == pcm(1)
    # Another voice needs its own recordings.
    other = Recorder()
    await OwnVoice(other, folder=tmp_path, identity="live|Kore").prepare(("Done.",))
    assert [asked[1:] for asked in other.asked] == [["Done."]]


def speaker(own, *, turns=lambda: 0, played=None, model=None):
    async def play(recording):
        played.append(recording)

    return SystemSpeaker(
        own=own.sentence,
        play=play,
        request=model or (lambda text: pytest.fail("the conversation was asked")),
        played=lambda: 0,
        busy=lambda: False,
        user_turns=turns,
        start_seconds=0.05,
    )


@pytest.mark.asyncio
async def test_sentences_never_go_through_the_conversation():
    played = []
    voice = OwnVoice(Recorder((pcm(5), "Say exactly this"), None))
    say = speaker(voice, played=played)
    task = asyncio.create_task(say("The game is stopped."))
    await asyncio.sleep(0)
    assert say.active
    assert await task is True
    assert played == [pcm(1)]
    assert not say.active


@pytest.mark.asyncio
async def test_a_result_is_still_told_after_the_owner_spoke_but_not_a_question():
    played, turns = [], iter(range(100))
    say = speaker(OwnVoice(Recorder()), turns=lambda: next(turns), played=played)
    assert await say("The game is stopped.") is True
    assert await say("Should I close VODKA?") is False
    assert len(played) == 1


@pytest.mark.asyncio
async def test_there_is_no_other_voice():
    # Owner, 26 Dec: "the local voice of jarvis is noise remove it".
    import importlib.util

    assert importlib.util.find_spec("jarvis.voice.local_status_speech") is None
    played = []
    say = speaker(OwnVoice(Recorder(OSError("offline"))), played=played)
    assert await say("The game is stopped.") is False
    assert played == []


@pytest.mark.asyncio
async def test_google_failing_is_told_with_the_stored_sentence(monkeypatch):
    played = []

    async def play(_output, recording):
        played.append(recording)

    monkeypatch.setattr(own_voice, "play", play)
    voice = OwnVoice(Recorder(OSError("offline")))
    offline = own_voice.OwnVoiceStatus(voice, offline=True)
    with pytest.raises(RuntimeError):
        await offline.speak(None, "Sir, Gemini is down.")
    voice._fixed[own_voice.OUTAGE] = b"outage"
    await offline.speak(None, "Sir, Gemini is down.")
    assert played == [b"outage"]


@pytest.mark.asyncio
async def test_a_result_waits_for_the_reply_to_the_owner():
    # Owner PC, 26 Dec: a sentence was played over the reply to a question.
    played, state = [], {"unanswered": True}
    say = speaker(OwnVoice(Recorder()), played=played)
    say._awaiting_reply = lambda: state["unanswered"]
    task = asyncio.create_task(say("The game is stopped.", patient=True))
    await asyncio.sleep(0.2)
    assert played == []
    state["unanswered"] = False
    assert await asyncio.wait_for(task, 1) is True


@pytest.mark.asyncio
async def test_a_cut_off_result_is_repeated():
    plays = []

    async def play(recording):
        plays.append(recording)
        return len(plays) > 1

    say = speaker(OwnVoice(Recorder()), played=[])
    say._play = play
    assert await say("The game is stopped.") is True
    assert len(plays) == 2


@pytest.mark.asyncio
async def test_a_reply_never_mixes_into_a_playing_sentence():
    from tests.test_audio_segment_settlement import Source, frame, media_output

    order = []

    class Recording(Source):
        async def capture_frame(self, frame):
            order.append(int(frame.data[0]))
            await asyncio.sleep(0.001)

    output = media_output(Recording())
    loud = b"\x10\x10" * (own_voice.SAMPLE_RATE // 5)
    sentence = asyncio.create_task(own_voice.play(output, loud))
    await asyncio.sleep(0.005)
    for _ in range(5):
        await output.capture_frame(frame(value=0x2020))
    assert sentence.done() and await sentence is True
    # The resampled sentence first and whole, then the reply.
    first = order.index(0x2020)
    assert first > 1 and set(order[first:]) == {0x2020}


@pytest.mark.asyncio
async def test_hindi_in_latin_letters_is_recognised():
    said = "क्या मैं वोडका बंद कर दूँ"
    text = "Kya main VODKA band kar doon?"
    assert is_reading_of(text, (pcm(2), said), exact=False)
    assert not is_reading_of(text, (pcm(2), "हाँ"), exact=False)


def message(*, audio=None, text=None, done=False):
    part = types.SimpleNamespace(inline_data=types.SimpleNamespace(data=audio))
    return types.SimpleNamespace(
        server_content=types.SimpleNamespace(
            model_turn=types.SimpleNamespace(parts=[part]) if audio else None,
            output_transcription=types.SimpleNamespace(text=text) if text else None,
            turn_complete=done,
        )
    )


@pytest.mark.asyncio
async def test_one_connection_with_the_same_voice_records_them_all(monkeypatch):
    monkeypatch.setattr(livekit_session, "_RECORD_SENTENCE_SECONDS", 0.1)
    opened, sent = [], []

    class Session:
        async def send_client_content(self, *, turns, turn_complete):
            assert turn_complete
            sent.append(turns[0].parts[0].text)

        async def receive(self):
            if "Never" in sent[-1]:
                await asyncio.sleep(5)
            yield message(audio=b"\1\0")
            yield message(audio=b"\2\0", text="One ")
            yield message(text="moment.")
            yield message(done=True)

    class Connection:
        async def __aenter__(self):
            return Session()

        async def __aexit__(self, *_):
            opened.append("closed")

    def connect(*, model, config):
        voice = config.speech_config.voice_config.prebuilt_voice_config.voice_name
        opened.append((model, voice, config.tools))
        return Connection()

    client = types.SimpleNamespace(
        aio=types.SimpleNamespace(live=types.SimpleNamespace(connect=connect))
    )
    record = gemini_recorder(model="live", voice="Charon", client=lambda: client)
    results = await record(["One moment.", "Never.", "Done."])
    # After a timeout nothing more is asked: a late answer would be mixed up.
    assert results == [(b"\1\0\2\0", "One moment."), None, None]
    assert opened == [("live", "Charon", None), "closed"]


@pytest.mark.asyncio
async def test_the_wake_stays_open_while_a_sentence_is_on_its_way():
    from tests.test_voice_runtime import ack_runtime

    runtime, _session, _audio = ack_runtime()
    runtime._active_end = asyncio.Event()
    speaking = True
    runtime._sentence_in_progress = lambda: speaking
    runtime._arm_timeout(0.02)
    await asyncio.sleep(0.1)
    assert not runtime._active_end.is_set()
    speaking = False
    await asyncio.wait_for(runtime._active_end.wait(), 1)


@pytest.mark.asyncio
async def test_an_empty_segment_is_not_a_spoken_sentence():
    # Owner PC, 26 Dec: "Should I close VODKA?" played for 0.000 s, counted as
    # asked, and waited a minute for an answer.
    from tests.test_audio_segment_settlement import frame, media_output

    output = media_output()
    await output.capture_frame(frame(count=48))
    output.flush()
    assert output.started_segment_sequence == 1
    assert output.audible_segment_count == 0
    for _ in range(20):
        await output.capture_frame(frame())
    assert output.started_segment_sequence == 2
    assert output.audible_segment_count == 1


@pytest.mark.asyncio
async def test_a_fixed_sentence_without_transcript_is_used_at_last():
    # Owner PC, 26 Dec: "I am working on it." came back without words each time.
    recorder = Recorder((pcm(1.5), ""), (pcm(1.5), ""))
    voice = OwnVoice(recorder)
    assert await voice.prepare(("I am working on it.",)) == 1
    assert len(recorder.asked) == 2  # a transcript is wanted first
    long = Recorder((pcm(9), ""), (pcm(9), ""))
    assert await OwnVoice(long).prepare(("I am working on it.",)) == 0


@pytest.mark.asyncio
async def test_the_wake_reply_never_asks_the_conversation(monkeypatch):
    from tests.test_voice_runtime import ack_runtime

    monkeypatch.setattr("jarvis.voice.runtime._WAKE_ACK_GRACE_SECONDS", 0.01)
    played = []

    async def play(_output, recording):
        played.append(recording)

    monkeypatch.setattr(own_voice, "play", play)
    runtime, session, _audio = ack_runtime()
    runtime._own_voice = OwnVoice(Recorder())
    runtime._own_voice._fixed[own_voice.WAKE_REPLY] = b"yes"
    task = asyncio.create_task(runtime._run_one_session(pre_roll_after_monotonic=1.0))
    await asyncio.wait_for(session.started.wait(), 1)
    try:
        await asyncio.sleep(0.1)
        assert played == [b"yes"]
        assert session.generated_replies == []
    finally:
        runtime.request_shutdown()
        await asyncio.wait_for(task, 2)
