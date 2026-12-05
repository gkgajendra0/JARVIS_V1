from types import SimpleNamespace

from livekit import rtc

from jarvis.voice.acoustic_probe import ApmTrace


def test_rolling_evidence_keeps_recent_aligned_frames_without_changing_apm():
    apm = SimpleNamespace(
        process_stream=lambda f: None,
        process_reverse_stream=lambda f: None,
        set_stream_delay_ms=lambda v: None,
    )
    trace = ApmTrace(max_frames=2, rolling=True)
    trace.install(apm)
    try:
        for value in (1, 2, 3):
            frame = rtc.AudioFrame(value.to_bytes(2, "little") * 480, 48000, 1, 480)
            apm.process_stream(frame)
            apm.process_reverse_stream(frame)
            apm.set_stream_delay_ms(value)
        snapshot = trace.snapshot()
        assert [pcm[:2] for _, pcm in snapshot.frames["raw"]] == [
            b"\x02\x00",
            b"\x03\x00",
        ]
        assert snapshot.frames["raw"] == snapshot.frames["processed"]
        assert len(snapshot.frames["render"]) == 2
        assert snapshot.calls == {"capture": 3, "render": 3, "delay": 3}
        assert snapshot.truncated
        assert list(snapshot.delays) == [2, 3]
    finally:
        trace.restore()


def test_recording_snapshot_is_detached_from_continuing_capture():
    trace = ApmTrace(max_frames=1, rolling=True)
    frame = rtc.AudioFrame(bytes(960), 48000, 1, 480)
    trace._record("raw", frame, 1)
    snapshot = trace.snapshot()
    trace._record("raw", frame, 2)
    assert snapshot.frames["raw"][0][0] == 1
    assert trace.frames["raw"][0][0] == 2


def test_gated_trace_excludes_standby_and_cannot_reuse_previous_wake():
    apm = SimpleNamespace(
        process_stream=lambda f: None,
        process_reverse_stream=lambda f: None,
        set_stream_delay_ms=lambda v: None,
    )
    trace = ApmTrace(max_frames=3, rolling=True, gated=True)
    trace.install(apm)

    def record(value):
        frame = rtc.AudioFrame(value.to_bytes(2, "little") * 480, 48000, 1, 480)
        apm.process_stream(frame)
        apm.process_reverse_stream(frame)

    try:
        record(1)
        assert not trace.frames["raw"]
        first = trace.start_scope()
        record(2)
        snapshot = trace.finish_scope(first)
        assert snapshot.frames["raw"][0][1][:2] == (2).to_bytes(2, "little")
        record(3)
        assert not trace.frames["raw"]
        second = trace.start_scope()
        record(4)
        assert trace.finish_scope(first) is None
        current = trace.finish_scope(second)
        assert current.frames["raw"][0][1][:2] == (4).to_bytes(2, "little")
        assert current.calls["capture"] == 1
    finally:
        trace.restore()


def test_capture_finishing_after_scope_change_is_not_recorded():
    trace = ApmTrace(max_frames=3, rolling=True, gated=True)
    first = trace.start_scope()
    snapshots = []

    def process(frame):
        snapshots.append(trace.finish_scope(first))
        trace.start_scope()

    apm = SimpleNamespace(
        process_stream=process,
        process_reverse_stream=lambda f: None,
        set_stream_delay_ms=lambda v: None,
    )
    trace.install(apm)
    try:
        apm.process_stream(rtc.AudioFrame(bytes(960), 48000, 1, 480))
        assert not snapshots[0].frames["raw"]
        assert not trace.frames["processed"]
        assert trace.calls["capture"] == 0
    finally:
        trace.restore()
