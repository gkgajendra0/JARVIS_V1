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
    assert other.asked == [["Done."]]


def speaker(own, *, turns=lambda: 0, played=None, model=None, local=None):
    async def play(recording):
        played.append(recording)

    return SystemSpeaker(
        own=own.sentence,
        play=play,
        request=model or (lambda text: pytest.fail("the conversation was asked")),
        played=lambda: 0,
        busy=lambda: False,
        user_turns=turns,
        local=local,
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
async def test_the_windows_voice_only_when_google_cannot_be_reached():
    windows = []

    async def local(text):
        windows.append(text)

    def model(_text):
        raise RuntimeError("closed")

    voice = OwnVoice(Recorder(OSError("offline")))
    say = speaker(voice, played=[], model=model, local=local)
    assert await say("The game is stopped.") is True
    assert windows == ["The game is stopped."]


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
