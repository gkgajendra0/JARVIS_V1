from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc

import jarvis.voice.audio as audio_module
from jarvis.voice.audio import (
    LocalAudioOutput,
    LocalAudioRuntime,
    SessionAudioInput,
)
from jarvis.voice.observed_audio import ObservedSessionAudioInput


def frame(value: int, samples: int = 480) -> rtc.AudioFrame:
    return rtc.AudioFrame(
        data=np.full(samples, value, dtype=np.int16).tobytes(),
        sample_rate=48_000,
        num_channels=1,
        samples_per_channel=samples,
    )


class FakeDetector:
    def __init__(self) -> None:
        self.enabled = True

    def disable(self, *, clear_buffer: bool = True) -> None:
        del clear_buffer
        self.enabled = False


class FakeMediaDevices:
    def __init__(self) -> None:
        self.input_options = None

    def open_input(self, **options):
        self.input_options = options
        return object()


class FakeApm:
    def __init__(self) -> None:
        self.reverse_frames: list[rtc.AudioFrame] = []

    def process_reverse_stream(self, audio_frame: rtc.AudioFrame) -> None:
        self.reverse_frames.append(audio_frame)


@pytest.mark.asyncio
async def test_session_audio_input_is_bounded_and_closes() -> None:
    audio_input = SessionAudioInput(capacity_frames=1)
    first = frame(1)

    assert audio_input.push_frame(first) is True
    assert audio_input.push_frame(frame(2)) is False
    assert await audio_input.__anext__() is first

    audio_input.close()
    with pytest.raises(StopAsyncIteration):
        await audio_input.__anext__()


@pytest.mark.asyncio
async def test_activation_sends_pre_roll_in_order_without_reopening_device() -> None:
    runtime = LocalAudioRuntime(
        FakeDetector(),  # type: ignore[arg-type]
        input_device_name=None,
        output_device_name=None,
        pre_roll_seconds=0.02,
        ring_buffer_seconds=0.05,
    )
    runtime._append_ring(frame(1))
    runtime._append_ring(frame(2))
    runtime._append_ring(frame(3))
    session_input = SessionAudioInput(capacity_frames=5)

    runtime.activate_session(session_input)

    first = await session_input.__anext__()
    second = await session_input.__anext__()
    assert np.frombuffer(first.data, dtype=np.int16)[0] == 2
    assert np.frombuffer(second.data, dtype=np.int16)[0] == 3
    assert runtime.detector.enabled is False


@pytest.mark.asyncio
async def test_activation_drops_wake_window_but_preserves_post_wake_pre_roll() -> None:
    runtime = LocalAudioRuntime(
        FakeDetector(),  # type: ignore[arg-type]
        input_device_name=None,
        output_device_name=None,
        pre_roll_seconds=0.05,
        ring_buffer_seconds=0.10,
    )
    runtime._append_ring(frame(1), observed_at_monotonic=10.00)
    runtime._append_ring(frame(2), observed_at_monotonic=10.01)
    runtime._append_ring(frame(3), observed_at_monotonic=10.02)
    runtime._append_ring(frame(4), observed_at_monotonic=10.03)
    session_input = SessionAudioInput(capacity_frames=5)

    runtime.activate_session(
        session_input,
        pre_roll_after_monotonic=10.02,
    )

    preserved = await session_input.__anext__()
    assert np.frombuffer(preserved.data, dtype=np.int16)[0] == 4
    assert session_input._queue.empty()


def test_activation_preserves_pre_roll_observation_timestamps() -> None:
    runtime = LocalAudioRuntime(
        FakeDetector(),  # type: ignore[arg-type]
        input_device_name=None,
        output_device_name=None,
        pre_roll_seconds=0.02,
        ring_buffer_seconds=0.05,
    )

    runtime._append_ring(
        frame(1),
        observed_at_monotonic=10.01,
    )
    runtime._append_ring(
        frame(2),
        observed_at_monotonic=10.02,
    )
    runtime._append_ring(
        frame(3),
        observed_at_monotonic=10.03,
    )

    observed: list[float] = []

    session_input = ObservedSessionAudioInput(
        lambda _frame, observed_at: observed.append(observed_at)
    )

    runtime.activate_session(session_input)

    assert observed == [10.02, 10.03]


def test_observed_session_audio_input_forwards_existing_timestamp() -> None:
    observed: list[float] = []

    session_input = ObservedSessionAudioInput(
        lambda _frame, observed_at: observed.append(observed_at)
    )

    assert session_input.push_frame(
        frame(1),
        observed_at_monotonic=42.5,
    )

    assert observed == [42.5]


def test_input_capture_keeps_apm_features_and_a_bounded_catch_up_buffer(
    monkeypatch,
) -> None:
    created: dict[str, object] = {}

    class RecordingCapture:
        apm = object()
        delay_estimator = object()

        def __init__(self, **options) -> None:
            created.update(options)

        def start(self) -> None:
            created["started"] = True

    monkeypatch.setattr(audio_module, "MicrophoneCapture", RecordingCapture)
    runtime = LocalAudioRuntime(
        FakeDetector(),  # type: ignore[arg-type]
        input_device_name=None,
        output_device_name=None,
        pre_roll_seconds=0.02,
        ring_buffer_seconds=0.05,
    )
    media_devices = FakeMediaDevices()
    runtime._media_devices = media_devices

    async def open_capture():
        return runtime._open_input_capture(57)

    capture = asyncio.run(open_capture())

    assert {
        key: created[key]
        for key in (
            "input_device",
            "capacity_frames",
            "enable_aec",
            "noise_suppression",
            "high_pass_filter",
            "auto_gain_control",
            "started",
        )
    } == {
        "input_device": 57,
        "capacity_frames": 1_000,
        "enable_aec": True,
        "noise_suppression": True,
        "high_pass_filter": True,
        "auto_gain_control": True,
        "started": True,
    }
    # open_output() reads the AEC state from these MediaDevices attributes.
    assert media_devices._apm is capture.apm
    assert media_devices._delay_estimator is capture.delay_estimator


def test_device_name_resolution_rejects_missing_and_ambiguous_devices() -> None:
    devices = [
        {
            "index": 6,
            "name": "Voicemeeter Out B1",
            "hostapi": 0,
            "hostapi_name": "MME",
        },
        {
            "index": 57,
            "name": "Voicemeeter Out B1",
            "hostapi": 2,
            "hostapi_name": "Windows WASAPI",
        },
        {
            "index": 58,
            "name": "Voicemeeter Out A5",
            "hostapi": 2,
            "hostapi_name": "Windows WASAPI",
        },
    ]

    assert LocalAudioRuntime._resolve_device(devices, "index:57", kind="input") == 57
    assert LocalAudioRuntime._resolve_device(devices, "Out A5", kind="input") == 58
    with pytest.raises(RuntimeError, match="not found"):
        LocalAudioRuntime._resolve_device(devices, "Tribit", kind="input")
    with pytest.raises(RuntimeError, match="index not found"):
        LocalAudioRuntime._resolve_device(devices, "index:45", kind="input")
    with pytest.raises(RuntimeError, match="index is invalid"):
        LocalAudioRuntime._resolve_device(devices, "index:B1", kind="input")
    with pytest.raises(RuntimeError, match=r"index:6.*index:57"):
        LocalAudioRuntime._resolve_device(devices, "Voicemeeter Out B1", kind="input")


def test_stable_device_selector_disambiguates_host_api() -> None:
    devices = [
        {
            "index": 6,
            "name": "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)",
            "hostapi": 0,
            "hostapi_name": "MME",
        },
        {
            "index": 57,
            "name": "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)",
            "hostapi": 2,
            "hostapi_name": "Windows WASAPI",
        },
    ]

    selector = "name:Voicemeeter Out B1|hostapi:Windows WASAPI"

    assert LocalAudioRuntime._resolve_device(devices, selector, kind="input") == 57


def test_stable_device_selector_survives_portaudio_index_drift() -> None:
    selector = "name:Speakers (Tribit XSound Plus 2)|hostapi:Windows WASAPI"
    before = [
        {
            "index": 54,
            "name": "Speakers (Tribit XSound Plus 2)",
            "hostapi": 2,
            "hostapi_name": "Windows WASAPI",
        }
    ]
    after = [
        {
            "index": 73,
            "name": "Speakers (Tribit XSound Plus 2)",
            "hostapi": 2,
            "hostapi_name": "Windows WASAPI",
        }
    ]

    assert LocalAudioRuntime._resolve_device(before, selector, kind="output") == 54
    assert LocalAudioRuntime._resolve_device(after, selector, kind="output") == 73


def test_stable_device_selector_fails_closed_on_missing_host_api() -> None:
    devices = [
        {
            "index": 20,
            "name": "Speakers (Tribit XSound Plus 2)",
            "hostapi": 0,
            "hostapi_name": "MME",
        }
    ]

    selector = "name:Speakers (Tribit XSound Plus 2)|hostapi:Windows WASAPI"

    with pytest.raises(RuntimeError, match="not found for stable selector"):
        LocalAudioRuntime._resolve_device(devices, selector, kind="output")


def test_stable_device_selector_requires_name_and_host_api() -> None:
    devices = [
        {
            "index": 54,
            "name": "Speakers (Tribit XSound Plus 2)",
            "hostapi": 2,
            "hostapi_name": "Windows WASAPI",
        }
    ]

    with pytest.raises(RuntimeError, match="require both"):
        LocalAudioRuntime._resolve_device(
            devices,
            "name:Speakers (Tribit XSound Plus 2)",
            kind="output",
        )


def test_output_rate_prefers_canonical_when_endpoint_supports_it(monkeypatch) -> None:
    checked: list[int] = []

    def fake_check_output_settings(**options) -> None:
        checked.append(int(options["samplerate"]))

    fake_sounddevice = SimpleNamespace(
        PortAudioError=RuntimeError,
        default=SimpleNamespace(device=(-1, -1)),
        check_output_settings=fake_check_output_settings,
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sounddevice)

    assert LocalAudioRuntime._select_output_sample_rate(54) == 48_000
    assert checked == [48_000]


def test_output_rate_falls_back_to_native_endpoint_rate(monkeypatch) -> None:
    checked: list[int] = []

    def fake_check_output_settings(**options) -> None:
        rate = int(options["samplerate"])
        checked.append(rate)
        if rate == 48_000:
            raise ValueError("invalid sample rate")

    fake_sounddevice = SimpleNamespace(
        PortAudioError=RuntimeError,
        default=SimpleNamespace(device=(-1, -1)),
        check_output_settings=fake_check_output_settings,
        query_devices=lambda device: {
            "index": device,
            "default_samplerate": 44_100.0,
        },
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sounddevice)

    assert LocalAudioRuntime._select_output_sample_rate(54) == 44_100
    assert checked == [48_000, 44_100]


@dataclass
class TimeInfo:
    currentTime: float = 0.0
    outputBufferDacTime: float = 0.01


@pytest.mark.asyncio
async def test_local_output_reports_physical_completion_and_interruption() -> None:
    output = LocalAudioOutput(output_device=None)
    finished = []
    output.on("playback_finished", finished.append)
    output._loop = asyncio.get_running_loop()

    await output.capture_frame(frame(1))
    output.flush()
    outdata = np.zeros((480, 1), dtype=np.int16)
    output._playback_callback(outdata, 480, TimeInfo(), None)
    await asyncio.sleep(0)

    assert finished[0].interrupted is False
    assert finished[0].playback_position == pytest.approx(0.01)

    await output.capture_frame(frame(2))
    output.flush()
    output.clear_buffer()

    assert finished[1].interrupted is True
    assert finished[1].playback_position == 0
    await output.aclose()


@pytest.mark.asyncio
async def test_local_output_resamples_physical_playback_but_keeps_aec_canonical() -> (
    None
):
    apm = FakeApm()
    output = LocalAudioOutput(
        output_device=None,
        apm=apm,
        output_sample_rate=44_100,
    )
    finished = []
    output.on("playback_finished", finished.append)
    output._loop = asyncio.get_running_loop()

    for _ in range(10):
        await output.capture_frame(frame(1000))
    output.flush()

    outdata = np.zeros((441, 1), dtype=np.int16)
    for _ in range(20):
        output._playback_callback(outdata, 441, TimeInfo(), None)
        if finished and apm.reverse_frames:
            break
    await asyncio.sleep(0)

    assert output.physical_sample_rate == 44_100
    assert finished
    assert finished[0].interrupted is False
    assert finished[0].playback_position > 0
    assert apm.reverse_frames
    assert all(audio_frame.sample_rate == 48_000 for audio_frame in apm.reverse_frames)
    assert all(
        audio_frame.samples_per_channel == 480 for audio_frame in apm.reverse_frames
    )
    await output.aclose()


@pytest.mark.asyncio
async def test_followup_retains_transition_audio_beyond_normal_wake_preroll():
    runtime = LocalAudioRuntime(
        FakeDetector(),
        input_device_name=None,
        output_device_name=None,
        pre_roll_seconds=0.01,
        ring_buffer_seconds=0.10,
    )
    for value in range(1, 7):
        runtime._append_ring(frame(value), observed_at_monotonic=10.0 + value / 100)
    incoming = SessionAudioInput(capacity_frames=8)
    runtime.activate_session(
        incoming, pre_roll_after_monotonic=10.01, retain_since_boundary=True
    )
    values = []
    while not incoming._queue.empty():
        item = await incoming.__anext__()
        values.append(int(np.frombuffer(item.data, dtype=np.int16)[0]))
    assert values == [2, 3, 4, 5, 6]
