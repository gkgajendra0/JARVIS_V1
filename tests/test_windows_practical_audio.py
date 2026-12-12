"""W4: already-rendered speech in the OutputPlayer is bounded on interruption.

Evidence (acceptance log 2026-12-12): the OutputPlayer bytearray held 137,280-186,240
bytes (1.43-1.94 s at 48 kHz mono int16) throughout the session, and clear_buffer
only cleared the AudioSource queue (player_buffer 152,640 B -> 151,680 B), so
interrupted speech kept playing for that long.
"""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc
from livekit.rtc import media_devices as lk_media_devices

from jarvis.voice import media_devices_audio
from jarvis.voice.media_devices_audio import MediaDevicesAudioOutput

ONE_SECOND = 48_000 * 2


def _speech(seconds: float) -> bytearray:
    samples = np.full(int(48_000 * seconds), 9_000, dtype=np.int16)
    return bytearray(samples.tobytes())


def _output(buffer: bytearray) -> MediaDevicesAudioOutput:
    output = MediaDevicesAudioOutput(None, output_device=None)
    output._player = SimpleNamespace(
        _buffer=buffer, _stream=SimpleNamespace(active=True, stopped=False)
    )
    return output


def test_interruption_silences_and_bounds_already_rendered_speech():
    buffer = _speech(1.6)
    output = _output(buffer)
    output.clear_buffer()
    assert len(buffer) <= int(0.3 * ONE_SECOND)
    assert not any(buffer)  # nothing audible remains queued


def test_short_backlog_is_silenced_without_growing():
    buffer = _speech(0.1)
    output = _output(buffer)
    output.clear_buffer()
    assert len(buffer) == int(0.1 * ONE_SECOND) and not any(buffer)


def test_backlog_bound_can_be_disabled_for_ab_comparison(monkeypatch):
    monkeypatch.setenv("JARVIS_PLAYER_BACKLOG_BOUND", "0")
    buffer = _speech(1.6)
    output = _output(buffer)
    output.clear_buffer()
    assert len(buffer) == int(1.6 * ONE_SECOND) and any(buffer)


@pytest.mark.asyncio
async def test_idle_segment_start_trims_silence_padding_but_never_a_playing_tail():
    class Source:
        queued_duration = 0.0

        async def capture_frame(self, frame):
            pass

        def clear_queue(self):
            pass

    frame = rtc.AudioFrame(
        data=bytes(960), sample_rate=48_000, num_channels=1, samples_per_channel=480
    )
    buffer = bytearray(int(1.5 * ONE_SECOND))
    output = _output(buffer)
    output._source = Source()
    # A previous reply's tail may still be in the player: do not trim.
    output._player_tail_clear_at = time.monotonic() + 5
    await output.capture_frame(frame)
    assert len(buffer) == int(1.5 * ONE_SECOND)
    output.clear_buffer()

    buffer[:] = bytes(int(1.5 * ONE_SECOND))
    output._player_tail_clear_at = 0.0
    await output.capture_frame(frame)
    assert len(buffer) <= int(0.3 * ONE_SECOND)
    output.clear_buffer()


def test_player_callback_contract_is_the_one_the_bound_relies_on():
    # The race argument depends on the pinned OutputPlayer callback reading len()
    # once, slicing from the front and deleting from the front.
    source = inspect.getsource(lk_media_devices.OutputPlayer.__init__)
    assert "available = len(self._buffer)" in source
    assert "del self._buffer[:bytes_needed]" in source
    assert "del self._buffer[:available]" in source


def test_bounding_is_safe_against_a_concurrently_draining_callback():
    """Run the pinned callback's exact buffer operations on a real thread."""

    buffer = _speech(2.0)
    errors: list[BaseException] = []
    stop = threading.Event()
    frame_count = 4800  # BLOCKSIZE used by the production OutputPlayer

    def callback_loop() -> None:
        outdata = np.zeros((frame_count, 1), dtype=np.int16)
        try:
            while not stop.is_set():
                bytes_needed = frame_count * 2
                available = len(buffer)
                if available >= bytes_needed:
                    chunk = buffer[:bytes_needed]
                    outdata[:, 0] = np.frombuffer(
                        chunk, dtype=np.int16, count=frame_count
                    )
                    del buffer[:bytes_needed]
                elif available > 0:
                    outdata[: available // 2, 0] = np.frombuffer(
                        buffer[:available], dtype=np.int16, count=available // 2
                    )
                    outdata[available // 2 :, 0] = 0
                    del buffer[:available]
                else:
                    outdata.fill(0)
                buffer.extend(_speech(0.1))  # mixer keeps appending
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion
            errors.append(exc)

    output = _output(buffer)
    worker = threading.Thread(target=callback_loop)
    worker.start()
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        output._bound_player_backlog(silence=True, reason="test")
    stop.set()
    worker.join(timeout=2)
    assert errors == []


def test_direct_audio_comparison_mode_is_still_opt_in():
    source = inspect.getsource(media_devices_audio)
    assert "if self._direct_output_comparison:" in source


def test_backlog_constants_are_bounded():
    assert 0.2 <= media_devices_audio._PLAYER_BACKLOG_FLOOR_SECONDS <= 0.5


@pytest.mark.asyncio
async def test_clear_without_player_is_harmless():
    output = MediaDevicesAudioOutput(None, output_device=None)
    output.clear_buffer()
    await asyncio.sleep(0)


# -- opt-in local barge-in fallback ------------------------------------------------

from jarvis.voice.local_barge_in import (
    LocalBargeInFallback,
    local_barge_in_enabled,
)


class FakeSession:
    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}
        self.current_speech = SimpleNamespace(
            interrupted=False, allow_interruptions=True
        )
        self.interrupts: list[bool] = []

    def on(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)

    def emit(self, name, **fields):
        for handler in self.handlers.get(name, []):
            handler(SimpleNamespace(**fields))

    def interrupt(self, *, force=False):
        self.interrupts.append(force)
        self.current_speech.interrupted = True


def test_local_barge_in_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("JARVIS_LOCAL_BARGE_IN_FALLBACK", raising=False)
    assert local_barge_in_enabled() is False


@pytest.mark.asyncio
async def test_sustained_speech_without_server_interrupt_stops_local_playback():
    session = FakeSession()
    fallback = LocalBargeInFallback(session, confirm_seconds=0.1)
    session.emit("agent_state_changed", new_state="speaking")
    session.emit("user_state_changed", new_state="speaking")
    await asyncio.sleep(0.15)
    assert session.interrupts == [False]  # never forced
    assert fallback.fired == 1


@pytest.mark.asyncio
async def test_server_interrupt_first_means_no_local_action():
    session = FakeSession()
    LocalBargeInFallback(session, confirm_seconds=0.1)
    session.emit("agent_state_changed", new_state="speaking")
    session.emit("user_state_changed", new_state="speaking")
    session.emit("agent_state_changed", new_state="listening")  # server interrupted
    await asyncio.sleep(0.15)
    assert session.interrupts == []


@pytest.mark.asyncio
async def test_short_noise_and_uninterruptible_speech_are_left_alone():
    session = FakeSession()
    LocalBargeInFallback(session, confirm_seconds=0.1)
    session.emit("agent_state_changed", new_state="speaking")
    session.emit("user_state_changed", new_state="speaking")
    session.emit("user_state_changed", new_state="listening")  # < confirm window
    await asyncio.sleep(0.15)
    session.current_speech.allow_interruptions = False
    session.emit("user_state_changed", new_state="speaking")
    await asyncio.sleep(0.15)
    assert session.interrupts == []


@pytest.mark.asyncio
async def test_user_speech_while_agent_silent_is_not_a_barge_in():
    session = FakeSession()
    LocalBargeInFallback(session, confirm_seconds=0.1)
    session.emit("agent_state_changed", new_state="listening")
    session.emit("user_state_changed", new_state="speaking")
    await asyncio.sleep(0.15)
    assert session.interrupts == []
