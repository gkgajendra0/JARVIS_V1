import asyncio
from types import SimpleNamespace

import pytest
from livekit import rtc
from livekit.agents import utils

from jarvis.voice.parallel_input_finalizer import ParallelInputFinalizer


class Session(utils.EventEmitter):
    def __init__(self, model):
        super().__init__()
        self.llm = model


def environment(transcribe):
    token = (object(), "input-one", "Which places are good?")
    finished = []
    model = SimpleNamespace(
        _jarvis_input_boundary=(
            lambda: token,
            lambda given, text: finished.append((given, text)) or True,
        )
    )
    session = Session(model)
    close = []
    bridge = SimpleNamespace(
        livekit_session=session,
        conversation=SimpleNamespace(user_activity_epoch=1),
        user_turn_activity=lambda: bridge.conversation.user_activity_epoch,
        add_close_observer=close.append,
    )
    finalizer = ParallelInputFinalizer(bridge, transcribe, quiet_seconds=0.01)
    return bridge, finalizer, finished, close


def utterance(bridge, finalizer):
    loop = asyncio.get_running_loop()
    bridge.livekit_session.emit(
        "user_state_changed", SimpleNamespace(new_state="speaking")
    )
    finalizer.observe_frame(
        rtc.AudioFrame(b"\x01\x00" * 480, 48000, 1, 480), loop.time()
    )
    bridge.livekit_session.emit(
        "user_state_changed", SimpleNamespace(new_state="listening")
    )


@pytest.mark.asyncio
async def test_parallel_input_is_bound_to_exact_audio_and_request():
    requests = []

    async def transcribe(wav, latin):
        requests.append((wav, latin))
        return "Which places are good?"

    bridge, finalizer, finished, close = environment(transcribe)
    utterance(bridge, finalizer)
    await asyncio.sleep(0.04)
    assert len(requests) == 1 and requests[0][0].startswith(b"RIFF")
    assert requests[0][1] is True
    assert len(finished) == 1 and finished[0][0][1] == "input-one"
    close[0]()
    await finalizer.aclose()


@pytest.mark.asyncio
async def test_integrated_transcription_uses_verification_snapshot_not_latest_frames():
    import io
    import wave

    import numpy as np

    from jarvis.identity.speaker_turn import SpeakerTurnAudio

    received = []

    async def transcribe(wav, latin):
        with wave.open(io.BytesIO(wav), "rb") as reader:
            received.append(reader.readframes(reader.getnframes()))
        return "Which places are good?"

    bridge, finalizer, _finished, close = environment(transcribe)
    pcm = np.full(4800, 1234, np.int16)
    bridge._jarvis_request_audio = SimpleNamespace(
        frozen=True,
        epoch_for_input=lambda i: 1,
        audio_for_input=lambda i: SpeakerTurnAudio(pcm, 48000, 100, 100.1),
    )
    utterance(bridge, finalizer)
    await asyncio.sleep(0.04)
    assert received == [pcm.tobytes()]
    close[0]()
    await finalizer.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["new_speech", "close", "transport", "request"])
async def test_late_parallel_result_cannot_finalize_another_request(action):
    started, release = asyncio.Event(), asyncio.Event()

    async def transcribe(wav, latin):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()  # A provider may finish despite cancellation.
        return "Which places are good?"

    bridge, finalizer, finished, close = environment(transcribe)
    utterance(bridge, finalizer)
    await asyncio.wait_for(started.wait(), 1)
    if action == "new_speech":
        bridge.conversation.user_activity_epoch = 2
        bridge.livekit_session.emit(
            "user_state_changed", SimpleNamespace(new_state="speaking")
        )
    elif action == "close":
        close[0]()
    elif action == "transport":
        bridge.livekit_session.llm = SimpleNamespace(
            _jarvis_input_boundary=(lambda: None, lambda *_: True)
        )
    else:
        bridge.user_turn_activity = lambda: 0
    release.set()
    await asyncio.sleep(0.03)
    assert finished == []
    await finalizer.aclose()


@pytest.mark.asyncio
async def test_native_final_cancels_parallel_work_and_no_provider_error_releases():
    async def transcribe(wav, latin):
        raise RuntimeError("offline simulated provider error")

    bridge, finalizer, finished, _ = environment(transcribe)
    utterance(bridge, finalizer)
    bridge.livekit_session.emit(
        "user_input_transcribed", SimpleNamespace(is_final=True, item_id="input-one")
    )
    await asyncio.sleep(0.04)
    assert not finished
    await finalizer.aclose()
    bridge, finalizer, finished, _ = environment(transcribe)
    utterance(bridge, finalizer)
    await asyncio.sleep(0.04)
    assert not finished
    await finalizer.aclose()


@pytest.mark.asyncio
async def test_old_native_final_does_not_cancel_new_unbound_utterance():
    requests = []

    async def transcribe(wav, latin):
        requests.append(True)
        return "Which places are good?"

    bridge, finalizer, finished, _ = environment(transcribe)
    utterance(bridge, finalizer)
    # During an SDK generation switch, the old input is still current while
    # its final event is emitted. It has not been bound to this new utterance.
    bridge.livekit_session.emit(
        "user_input_transcribed", SimpleNamespace(is_final=True, item_id="input-one")
    )
    await asyncio.sleep(0.04)
    assert requests == [True]
    assert len(finished) == 1
    await finalizer.aclose()


@pytest.mark.asyncio
async def test_listener_order_reads_epoch_after_other_handlers_finish():
    async def transcribe(wav, latin):
        return "Which places are good?"

    bridge, finalizer, finished, _ = environment(transcribe)
    utterance(bridge, finalizer)
    # The runtime's activity listener may run after our listener in the SDK set.
    bridge.conversation.user_activity_epoch = 2
    await asyncio.sleep(0.04)
    assert len(finished) == 1
    await finalizer.aclose()


@pytest.mark.asyncio
async def test_native_request_binding_can_become_ready_after_quiet_timer():
    async def transcribe(wav, latin):
        return "Which places are good?"

    bridge, finalizer, finished, _ = environment(transcribe)
    bridge.user_turn_activity = lambda: None
    utterance(bridge, finalizer)
    await asyncio.sleep(0.03)
    bridge.user_turn_activity = lambda: 1
    await asyncio.sleep(0.15)
    assert len(finished) == 1
    await finalizer.aclose()
