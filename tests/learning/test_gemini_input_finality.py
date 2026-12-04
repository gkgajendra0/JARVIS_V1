"""Provider input finality must not wait for the spoken answer to finish."""

import asyncio
from types import SimpleNamespace

import pytest
from google.genai import types
from livekit.plugins.google.realtime import realtime_api

from jarvis.config import JarvisConfig
from jarvis.voice.gemini_input_finality import enable_input_finality, transcript_key
from jarvis.voice.livekit_session import _create_realtime_model


@pytest.mark.asyncio
async def test_lab_generation_start_is_not_a_human_interruption(model):
    from jarvis.voice.gemini_input_finality import enable_lab_input_binding

    bindings = []
    book = SimpleNamespace(
        open=lambda e: None, bind_input=lambda e, i: bindings.append((e, i))
    )
    enable_lab_input_binding(model, lambda: book, lambda: 7)
    rt = model.session()
    starts = []
    rt.on("input_speech_started", starts.append)
    try:
        rt._start_new_generation()
        assert starts == []
        assert bindings == []  # generation alone has no request authority
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="Hello", finished=False)
            )
        )
        assert bindings == [(7, rt._current_generation.input_id)]
        rt._handle_input_speech_started()
        assert len(starts) == 1  # genuine server signal is still forwarded
    finally:
        await rt.aclose()


def test_alternate_session_keeps_its_existing_finality_contract():
    native = SimpleNamespace()
    model = SimpleNamespace(session=lambda **kwargs: native)
    assert enable_input_finality(model).session() is native
    assert vars(native) == {}


def test_consensus_preserves_numbers_negation_word_boundaries_and_hindi_marks():
    for first, second in (
        ("save 1.5", "save 15"),
        ("save .5 mg", "save 5 mg"),
        ("save ,5 mg", "save 5 mg"),
        ("save -5", "save 5"),
        ("no save", "nosave"),
        ("करना", "करन"),
        ("don't save", "do save"),
    ):
        assert transcript_key(first) != transcript_key(second)
    assert transcript_key("Which city?") == transcript_key("which city.")


@pytest.fixture
def model(monkeypatch):
    async def offline(_session):
        await asyncio.Event().wait()

    monkeypatch.setattr(realtime_api.RealtimeSession, "_main_task", offline)
    monkeypatch.setenv("GOOGLE_API_KEY", "offline-test-only")
    return _create_realtime_model(JarvisConfig(ai_provider="gemini"))


@pytest.mark.asyncio
async def test_explicit_finished_input_is_final_before_answer_completion(model):
    rt = model.session()
    events = []
    rt.on("input_audio_transcription_completed", events.append)
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text="Which places?", finished=True
                )
            )
        )
        assert [(e.transcript, e.is_final) for e in events][-1] == (
            "Which places?",
            True,
        )
        assert not rt._current_generation._done
        assert not rt._current_generation.audio_ch.closed
        input_id = events[-1].item_id
        rt._handle_server_content(types.LiveServerContent(turn_complete=True))
        assert {e.item_id for e in events if e.is_final} == {input_id}
    finally:
        await rt.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [None, False])
async def test_unfinished_input_is_not_promoted_by_output_completion(model, finished):
    rt = model.session()
    events = []
    rt.on("input_audio_transcription_completed", events.append)
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text="Which places", finished=finished
                ),
                generation_complete=True,
            )
        )
        assert not any(e.is_final for e in events)
        rt._handle_server_content(types.LiveServerContent(turn_complete=True))
        assert events[-1].is_final
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_finished_flag_can_arrive_without_another_text_delta(model):
    rt = model.session()
    events = []
    rt.on("input_audio_transcription_completed", events.append)
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="Which places?")
            )
        )
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(finished=True)
            )
        )
        assert events[-1].is_final
        assert events[-1].transcript == "Which places?"
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_tail_after_explicit_final_gets_distinct_identity(model):
    rt = model.session()
    events = []
    rt.on("input_audio_transcription_completed", events.append)
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text="We will take", finished=True
                )
            )
        )
        first = events[-1].item_id
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text=" the Jimny.", finished=True
                )
            )
        )
        assert events[-1].is_final
        assert events[-1].item_id != first
        assert events[-1].transcript == "the Jimny."
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_empty_final_does_not_invent_a_request(model):
    rt = model.session()
    events = []
    rt.on("input_audio_transcription_completed", events.append)
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(finished=True)
            )
        )
        assert events == []
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_complete_matching_parallel_transcript_can_finalize_pending_input(model):
    rt = model.session()
    events = []
    rt.on("input_audio_transcription_completed", events.append)
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="वहां कौन सी जगह अच्छी है?")
            )
        )
        pending, finish = model._jarvis_input_boundary
        token = pending()
        assert finish(token, "वहां कौन सी जगह अच्छी है।")
        assert events[-1].is_final
        assert not rt._current_generation._done
        assert not rt._current_generation.audio_ch.closed
        assert not finish(token, token[2])
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text=" लेकिन होटल नहीं", finished=True
                )
            )
        )
        assert events[-1].item_id != token[1]
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_parallel_completion_rejects_changed_request_or_negation(model):
    rt = model.session()
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="Save my city")
            )
        )
        pending, finish = model._jarvis_input_boundary
        token = pending()
        assert not finish(token, "Do not save my city")
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text=" tomorrow")
            )
        )
        assert not finish(token, "Save my city")
        rt._handle_server_content(types.LiveServerContent(turn_complete=True))
        assert not finish(token, "Save my city tomorrow")
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_explicit_native_final_is_not_pending_for_parallel_request(model):
    rt = model.session()
    try:
        rt._start_new_generation()
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text="Which places?", finished=True
                )
            )
        )
        pending, _ = model._jarvis_input_boundary
        assert not rt._current_generation._done
        assert pending() is None
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_lab_binding_installs_on_native_model_under_guard_wrapper(model):
    from jarvis.voice.gemini_input_finality import enable_lab_input_binding

    wrapper = SimpleNamespace(inner=model)
    bound = []
    book = SimpleNamespace(
        open=lambda epoch: None,
        bind_input=lambda epoch, identity: bound.append((epoch, identity)),
    )
    assert enable_lab_input_binding(wrapper, lambda: book, lambda: 9) is wrapper
    installed = model.session
    enable_lab_input_binding(wrapper, lambda: book, lambda: 9)
    assert model.session is installed
    rt = model.session()
    try:
        rt._start_new_generation()
        assert bound == []
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(text="Hello", finished=False)
            )
        )
        assert bound == [(9, rt._current_generation.input_id)]
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_delayed_native_input_never_binds_to_new_activity(model):
    from jarvis.voice.gemini_input_finality import enable_lab_input_binding

    epoch = [1]
    bound = []
    book = SimpleNamespace(bind_input=lambda e, i: bound.append((e, i)))
    enable_lab_input_binding(model, lambda: book, lambda: epoch[0])
    rt = model.session()
    try:
        rt._start_new_generation()
        epoch[0] = 2
        rt._handle_server_content(
            types.LiveServerContent(
                input_transcription=types.Transcription(
                    text="old speech", finished=False
                )
            )
        )
        assert bound == []
    finally:
        await rt.aclose()
