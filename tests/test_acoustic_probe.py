"""No hardware or inference service is used by these probe-contract tests."""

from types import SimpleNamespace

import numpy as np
import pytest
from livekit import rtc

from jarvis.voice import acoustic_probe
from jarvis.voice.acoustic_probe import ApmTrace, probe_signal, render_match, seal_trace


def frame(value=100):
    return rtc.AudioFrame(
        bytearray(np.full(480, value, dtype=np.int16).tobytes()), 48000, 1, 480
    )


def test_trace_observes_raw_processed_and_actual_reverse_without_changing_them():
    calls = []

    def process(value):
        calls.append("capture")
        np.frombuffer(value.data, dtype=np.int16)[:] //= 2

    apm = SimpleNamespace(
        process_stream=process,
        process_reverse_stream=lambda value: calls.append("render"),
        set_stream_delay_ms=lambda value: calls.append(value),
    )
    trace = ApmTrace(max_frames=2)
    trace.install(apm)
    near, far = frame(100), frame(200)
    apm.process_reverse_stream(far)
    apm.set_stream_delay_ms(37)
    apm.process_stream(near)
    assert calls == ["render", 37, "capture"]
    assert np.frombuffer(trace.frames["raw"][0][1], np.int16)[0] == 100
    assert np.frombuffer(trace.frames["processed"][0][1], np.int16)[0] == 50
    assert np.frombuffer(trace.frames["render"][0][1], np.int16)[0] == 200
    assert np.frombuffer(far.data, np.int16)[0] == 200
    assert trace.summary()["delay_ms"] == {"min": 37, "max": 37}
    trace.restore()
    assert apm.process_stream is process


def test_trace_preserves_apm_exceptions_and_reports_them():
    def broken(_):
        raise RuntimeError("native error")

    apm = SimpleNamespace(
        process_stream=broken,
        process_reverse_stream=broken,
        set_stream_delay_ms=broken,
    )
    trace = ApmTrace(max_frames=2)
    trace.install(apm)
    try:
        for name, value in (
            ("process_stream", frame()),
            ("process_reverse_stream", frame()),
            ("set_stream_delay_ms", 90000),
        ):
            with pytest.raises(RuntimeError):
                getattr(apm, name)(value)
        assert trace.summary()["errors"] == {"capture": 1, "render": 1, "delay": 1}
        assert trace.frames["processed"] == []
    finally:
        trace.restore()


def test_probe_recording_is_bounded_and_sealed(tmp_path):
    apm = SimpleNamespace(
        process_stream=lambda _: None,
        process_reverse_stream=lambda _: None,
        set_stream_delay_ms=lambda _: None,
    )
    trace = ApmTrace(max_frames=2)
    trace.install(apm)
    try:
        for _ in range(8):
            apm.process_stream(frame())
            apm.process_reverse_stream(frame())
            apm.set_stream_delay_ms(30)
        assert all(len(v) == 2 for v in trace.frames.values())
        assert trace.summary()["truncated"]

        class Protector:
            def seal(self, payload, *, purpose):
                assert purpose == "jarvis-acoustic-probe-v1"
                return b"SEALED:" + bytes(payload)

        seal_trace(tmp_path, trace, Protector())
        assert not list(tmp_path.glob("*.wav"))
        assert (tmp_path / "raw.wav.sealed").read_bytes().startswith(b"SEALED:RIFF")
        assert (tmp_path / "timing.json.sealed").read_bytes().startswith(b"SEALED:")
    finally:
        trace.restore()


def test_probe_signal_is_bounded_and_has_silent_edges():
    signal = probe_signal()
    assert signal.dtype == np.int16
    assert signal.size == 14 * 48000
    assert not np.any(signal[:48000])
    assert not np.any(signal[-48000:])
    assert 100 < np.max(np.abs(signal.astype(np.int32))) < 5000


def test_conversation_probe_has_broadband_render_and_a_silent_owner_window():
    signal = probe_signal(conversation=True)
    assert signal.size == 20 * 48000
    assert not np.any(signal[: 2 * 48000])
    assert not np.any(signal[12 * 48000 :])
    assert 15000 <= np.max(np.abs(signal.astype(np.int32))) <= 20000
    spectrum = np.abs(np.fft.rfft(signal[3 * 48000 : 4 * 48000])) ** 2
    assert (
        sum(
            spectrum[lo:hi].sum() > 0.01 * spectrum.sum()
            for lo, hi in ((200, 800), (800, 1500), (1500, 2500), (2500, 3400))
        )
        == 4
    )


def test_phase_metrics_do_not_mix_owner_speech_with_echo_only_audio():
    trace = ApmTrace(max_frames=2)
    trace.frames = {
        k: [(1.0, bytes(frame(20).data)), (10.0, bytes(frame(200).data))]
        for k in ("raw", "processed", "render")
    }
    trace.phases = {"echo_only": (0, 2), "near_only": (9, 11)}
    result = trace.summary()
    assert result["phases"]["echo_only"]["levels"]["raw"]["frames"] == 1
    assert (
        result["phases"]["near_only"]["levels"]["raw"]["rms_dbfs"]
        > result["phases"]["echo_only"]["levels"]["raw"]["rms_dbfs"]
    )


def test_conversation_excitation_supports_native_echo_cancellation_at_long_delay():
    far = probe_signal(conversation=True)[: 12 * 48000]
    rng = np.random.default_rng(8)
    delayed = np.concatenate((np.zeros(350 * 48), far))[: far.size]
    near = (delayed * 0.2 + rng.normal(0, 3, far.size)).astype(np.int16)
    powers = []
    for enabled in (False, True):
        apm = rtc.AudioProcessingModule(
            echo_cancellation=enabled,
            noise_suppression=True,
            high_pass_filter=True,
            auto_gain_control=True,
        )
        output = []
        for start in range(0, far.size, 480):
            reverse = rtc.AudioFrame(far[start : start + 480].tobytes(), 48000, 1, 480)
            capture = rtc.AudioFrame(near[start : start + 480].tobytes(), 48000, 1, 480)
            apm.process_reverse_stream(reverse)
            if enabled:
                apm.set_stream_delay_ms(350)
            apm.process_stream(capture)
            output.append(np.frombuffer(capture.data, np.int16).copy())
        settled = np.concatenate(output)[5 * 48000 : 10 * 48000].astype(np.float64)
        powers.append(np.mean(settled**2))
    assert 10 * np.log10(powers[0] / powers[1]) > 20


def test_real_apm_trace_uses_the_original_native_processor():
    apm = rtc.AudioProcessingModule(echo_cancellation=True)
    trace = ApmTrace(max_frames=2)
    trace.install(apm)
    try:
        apm.process_reverse_stream(frame())
        apm.set_stream_delay_ms(20)
        apm.process_stream(frame())
        assert trace.summary()["calls"] == {"capture": 1, "render": 1, "delay": 1}
        assert not any(trace.summary()["errors"].values())
    finally:
        trace.restore()


def test_render_match_reports_known_echo_without_filtering_double_talk():
    rng = np.random.default_rng(17)
    far = rng.integers(-2000, 2000, 48000 * 2, dtype=np.int16)
    raw = np.concatenate((np.zeros(4800, np.int16), far))
    raw = (raw * 0.5).astype(np.int16)
    near = rng.integers(-1000, 1000, raw.size, dtype=np.int16)
    mixed = raw + near
    frames = {
        "render": [(100.0, far.tobytes())],
        "raw": [(100.0, raw.tobytes())],
        "processed": [(100.0, mixed.tobytes())],
    }
    original = mixed.copy()
    result = render_match(frames)
    assert result["raw"]["lag_ms"] == pytest.approx(100)
    assert result["raw"]["normalized_peak"] > 0.99
    assert result["processed"]["normalized_peak"] < 0.9
    assert np.array_equal(mixed, original)
    assert render_match({"raw": [], "processed": [], "render": []}) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("output_failure", [False, True])
@pytest.mark.parametrize("conversation_check", [False, True])
async def test_collection_uses_shared_apm_and_closes_on_success_or_failure(
    tmp_path, monkeypatch, output_failure, conversation_check
):
    closed = []
    calls = []
    original = lambda _: calls.append("capture")
    apm = SimpleNamespace(
        process_stream=original,
        process_reverse_stream=lambda _: calls.append("render"),
        set_stream_delay_ms=lambda _: calls.append("delay"),
    )

    async def capture_close():
        closed.append("capture")

    async def source_close():
        closed.append("source")

    class Devices:
        def __init__(self, **kwargs):
            assert kwargs["blocksize"] == 480

        def list_input_devices(self):
            return []

        def list_output_devices(self):
            return []

        def open_input(self, **kwargs):
            assert all(
                kwargs[k] is True
                for k in (
                    "enable_aec",
                    "noise_suppression",
                    "high_pass_filter",
                    "auto_gain_control",
                )
            )
            self.apm = apm
            return SimpleNamespace(
                apm=apm,
                aclose=capture_close,
                source=SimpleNamespace(aclose=source_close),
            )

    class Output:
        def __init__(self, devices, **kwargs):
            assert devices.apm is apm

        async def start(self):
            if output_failure:
                raise RuntimeError("output unavailable")

        async def capture_frame(self, value):
            apm.process_reverse_stream(value)
            apm.set_stream_delay_ms(20)
            apm.process_stream(value)

        def flush(self):
            pass

        async def aclose(self):
            closed.append("output")

    async def no_sleep(_):
        pass

    class Protector:
        def seal(self, payload, *, purpose):
            return b"SEALED:" + bytes(payload)

    monkeypatch.setattr(acoustic_probe.rtc, "MediaDevices", Devices)
    monkeypatch.setattr(acoustic_probe, "MediaDevicesAudioOutput", Output)

    def signal(**kwargs):
        assert kwargs == ({"conversation": True} if conversation_check else {})
        return np.ones(960, np.int16)

    monkeypatch.setattr(acoustic_probe, "probe_signal", signal)
    monkeypatch.setattr(acoustic_probe.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(
        acoustic_probe.LocalAudioRuntime, "_attach_host_api_names", lambda x: x
    )
    monkeypatch.setattr(
        acoustic_probe.LocalAudioRuntime, "_resolve_device", lambda *a, **k: 1
    )
    monkeypatch.setattr(
        "jarvis.voice.media_devices_audio.MediaDevicesConversationRuntime._require_48k_output",
        lambda _: None,
    )
    if output_failure:
        with pytest.raises(RuntimeError, match="output unavailable"):
            await acoustic_probe.collect(
                "mic",
                "speaker",
                tmp_path,
                Protector(),
                conversation_check=conversation_check,
            )
    else:
        await acoustic_probe.collect(
            "mic",
            "speaker",
            tmp_path,
            Protector(),
            conversation_check=conversation_check,
        )
        assert calls == ["render", "delay", "capture"] * 2
    assert closed == ["output", "capture", "source"]
    assert apm.process_stream is original
    assert (tmp_path / "summary.json").is_file()
