"""Owner PC, 26 Dec 2026, a game running: "it took a lot of time"."""

from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace

import pytest
from livekit import rtc

from jarvis.computer.hcu_engine import HcuDesktopEngine
from jarvis.observability.logging import ConsoleHandler, RepeatedWarningFilter
from jarvis.operator import brain as brain_module
from jarvis.voice import audio
from jarvis.voice.own_voice import SAMPLE_RATE, is_reading_of


def test_a_stuck_console_never_holds_the_audio_loop():
    release, written = threading.Event(), []

    class Stuck:
        def write(self, text):
            release.wait(5)
            written.append(text)

        def flush(self):
            pass

    handler = ConsoleHandler()
    handler.stream = Stuck()
    logger = logging.getLogger("test.console")
    logger.propagate = False
    logger.addHandler(handler)
    try:
        started = time.perf_counter()
        for number in range(20):
            logger.warning("line %s", number)
        assert time.perf_counter() - started < 0.5
        release.set()
        handler.flush()
        assert written == [f"line {number}\n" for number in range(20)]
    finally:
        logger.removeHandler(handler)


def test_the_repeated_audio_warning_is_shown_once():
    shown = RepeatedWarningFilter()

    def record(name, text):
        return logging.LogRecord(name, 30, "", 0, text, None, None)

    results = [
        shown.filter(record("livekit", "AudioMixer: stream timeout, ignoring"))
        for _ in range(5)
    ]
    assert results == [True, False, False, False, False]
    assert shown.filter(record("livekit", "something else"))
    assert shown.filter(record("jarvis", "AudioMixer"))


def test_jarvis_does_not_hear_its_own_recording(monkeypatch):
    now = [10.0]
    monkeypatch.setattr(audio.time, "monotonic", lambda: now[0])
    microphone = audio.SessionAudioInput()
    loud = rtc.AudioFrame(b"\x10\x10" * 480, 48_000, 1, 480)

    def heard():
        microphone.push_frame(loud)
        frame = microphone._queue.get_nowait()
        assert (frame.sample_rate, frame.samples_per_channel) == (48_000, 480)
        return any(frame.data)

    assert heard()
    with microphone.deaf():
        assert not heard()
    assert not heard()  # the echo's tail
    now[0] += 0.5
    assert heard()


def test_a_short_recording_without_transcript_is_used():
    def pcm(seconds):
        return b"\1\0" * int(SAMPLE_RATE * seconds)

    text = "VODKA is closed."
    assert is_reading_of(text, (pcm(1.2), ""), exact=False)
    assert not is_reading_of(text, (pcm(5), ""), exact=False)
    assert not is_reading_of(text, (pcm(1.2), ""), exact=True)


def test_a_hanging_planner_is_asked_again_early(tmp_path, monkeypatch):
    monkeypatch.setattr(brain_module.time, "sleep", lambda _s: None)
    timeouts = []

    def generate_content(*, model, contents, config):
        timeouts.append(config.http_options.timeout)
        if len(timeouts) == 1:
            raise TimeoutError("The read operation timed out")
        return SimpleNamespace(text="{}", usage_metadata=None)

    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    ledger = SimpleNamespace(check=lambda: None, add=lambda _usd: None)
    made = brain_module.GeminiOperatorBrain(api_key="k", ledger=ledger, client=client)
    assert made.ask("s", "t", None).text == "{}"
    assert timeouts == [12_000, 30_000]


def test_the_screen_reader_starts_before_the_first_command():
    starts = []
    engine = HcuDesktopEngine(
        binary="x",
        transport_factory=lambda: starts.append("connect") or SimpleNamespace(),
        starter=lambda: starts.append("start"),
        waker=None,
    )
    assert engine.warm() == "started"
    assert engine.warm() == "ready"
    engine._used -= 1_000
    assert engine.warm() == "checked"
    assert starts == ["connect", "start"]


@pytest.mark.parametrize("name", ["desktop_engine"])
def test_it_is_part_of_the_startup_prewarm(name):
    from jarvis.voice.runtime_prewarm import default_tasks

    tasks = dict(default_tasks(None))
    assert tasks[name]() == "not_selected"


@pytest.mark.parametrize(
    ("words", "level"),
    [
        ("Jarvis, bring down volume to 50%.", 50),
        ("turn the volume down to 30", 30),
        ("volume up to 80 percent", 80),
        ("reduce the volume to 20", 20),
        ("decrease the volume by 10", None),
        ("volume down", None),
        ("increase volume 10", None),
    ],
)
def test_a_direction_with_an_end_point_needs_no_planner(words, level):
    # Owner PC, 26 Dec: "bring down volume to 50%" took 12 s and failed.
    from jarvis.voice.hands_canonical_commands import parse_canonical_command

    command = parse_canonical_command(words)
    if level is None:
        assert command is None or command.kind != "action"
    else:
        assert command.operation == "set_master_volume"
        assert command.parameters == {"percent": level}
