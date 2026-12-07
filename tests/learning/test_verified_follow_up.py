"""An omitted tool need not discard an exact verified same-context answer."""

import asyncio
import time
from datetime import timedelta

import pytest
import pytest_asyncio
from google.genai import types
from test_project_voice import Wake, settle
from test_project_voice import lab as project_lab
from test_voice_request_lifecycle import OTHER, OWNER, Harness, _prepared, _until

from jarvis.voice.gemini_input_finality import enable_input_finality
from jarvis.voice.speaker_turn_evidence import SpeakerTurnEvidenceBook

lab = project_lab


@pytest.mark.asyncio
@pytest.mark.parametrize("speaker", [OWNER, OTHER])
async def test_parallel_final_transcript_runs_through_real_owner_and_output_gates(
    follow_up, speaker
):
    from livekit import rtc

    from jarvis.voice.parallel_input_finalizer import ParallelInputFinalizer

    wake = follow_up
    started, release = asyncio.Event(), asyncio.Event()

    async def transcribe(wav, latin):
        assert wav.startswith(b"RIFF")
        started.set()
        await release.wait()
        return "Which places can I visit?"

    finalizer = ParallelInputFinalizer(wake.bridge, transcribe, quiet_seconds=0.03)

    async def frames():
        while True:
            finalizer.observe_frame(
                rtc.AudioFrame(b"\x01\x00" * 480, 48000, 1, 480), time.monotonic()
            )
            await asyncio.sleep(0.01)

    pump = asyncio.create_task(frames())
    try:
        await wake.say(speaker, 2)
        before = time.monotonic()
        wake.gemini_answers("Which places can I visit?", "Kathmandu and Pokhara.")
        assert await _until(started.is_set, 2), {
            "group": finalizer._group,
            "epoch": wake.conversation.user_activity_epoch,
            "binding": wake.bridge.user_turn_activity(),
            "closed": finalizer._closed,
            "frames": len(finalizer._frames),
            "boundary": finalizer._boundary(),
            "closing": getattr(wake.session, "_jarvis_private_wake_closing", False),
        }
        assert wake.heard_since(before) == 0
        release.set()
        if speaker == OWNER:
            assert await _until(lambda: wake.heard_since(before) > 0, 3)
            assert wake.runtime._project_turns.metrics.repairs == 0
            assert not wake.rt._current_generation._done
        else:
            assert await _until(lambda: wake.ended, 3)
            assert wake.heard_since(before) == 0
    finally:
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await finalizer.aclose()


@pytest_asyncio.fixture
async def follow_up(lab, learning, monkeypatch, request):
    voice = await lab.runtime()
    seed = Wake(voice)
    await seed.ask("create project called Home errands", "Done.")
    await seed.ask("The plumber comes on Friday.", "Noted.")
    await seed.ask("create project called Nepal trip", "Done.")
    await seed.ask("We will take the Jimny.", "Noted.")
    seed.close()
    await settle(voice)
    harness = Harness(
        voice,
        monkeypatch,
        learning.service,
        real_capture=True,
        model_adapter=enable_input_finality,
    )
    try:
        await harness.start(loop_sessions=getattr(request, "param", False))
        await harness.say(OWNER, 2)
        await _prepared(harness, "Which vehicle did we choose?")
        harness.gemini_answers("", "You chose the Jimny.")
        harness.gemini_turn_complete()
        assert await _until(lambda: harness.runtime._agent_state == "listening", 3)
        yield harness
    finally:
        await harness.stop()


@pytest.mark.asyncio
async def test_verified_follow_up_streams_without_tool_or_regeneration(follow_up):
    wake = follow_up
    project = wake.runtime._project_turns
    previous = project.metrics.tool_path_turns
    await wake.say(OWNER, 2)
    started = time.monotonic()
    wake.gemini_answers(
        "Which places can I visit?", "Kathmandu and Pokhara.", input_finished=True
    )
    heard = await _until(lambda: wake.heard_since(started) > 0, 2)
    assert heard, project.metrics.snapshot()
    assert not wake.rt._current_generation._done
    assert "Which places can I visit?" in wake.user_turns()
    assert project.metrics.repairs == 0
    assert project.metrics.tool_path_turns == previous
    assert project.metrics.fast_path_turns == 1
    wake.gemini_turn_complete()


@pytest.mark.asyncio
async def test_finished_transcript_does_not_authorize_a_non_owner(follow_up):
    wake = follow_up
    await wake.say(OTHER, 2)
    started = time.monotonic()
    wake.gemini_answers(
        "Which hotel did we book?", "The private hotel.", input_finished=True
    )
    assert await _until(lambda: wake.ended, 4)
    assert wake.heard_since(started) == 0


@pytest.mark.asyncio
async def test_other_project_still_requires_context_delivery(follow_up):
    wake = follow_up
    await wake.say(OWNER, 2)
    started = time.monotonic()
    wake.gemini_answers(
        "When is the plumber coming for Home errands?", "Friday.", input_finished=True
    )
    await asyncio.sleep(0.5)
    assert wake.heard_since(started) == 0
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.runtime._project_turns.metrics.repairs == 1, 6)


@pytest.mark.asyncio
async def test_absent_provider_final_still_holds_until_turn_completion(follow_up):
    wake = follow_up
    await wake.say(OWNER, 2)
    started = time.monotonic()
    wake.gemini_answers("Which places can I visit?", "Kathmandu and Pokhara.")
    await asyncio.sleep(0.3)
    assert wake.heard_since(started) == 0
    assert "Which places can I visit?" not in wake.user_turns()
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.heard_since(started) > 0, 3)
    assert wake.runtime._project_turns.metrics.repairs == 0


@pytest.mark.asyncio
async def test_unseen_archive_row_cannot_use_known_context(follow_up):
    wake = follow_up
    other = Wake(wake.runtime._project_memory)
    await other.ask("We booked the Yak and Yeti.", "Noted.")
    other.close()
    await settle(wake.runtime._project_memory)
    await wake.say(OWNER, 2)
    started = time.monotonic()
    wake.gemini_answers(
        "Which hotel did we book?", "The Yak and Yeti.", input_finished=True
    )
    await asyncio.sleep(0.3)
    assert wake.heard_since(started) == 0
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.runtime._project_turns.metrics.repairs == 1, 6)


@pytest.mark.asyncio
async def test_same_activity_tail_does_not_inherit_verified_context_delivery(lab):
    voice = await lab.runtime()
    seed = Wake(voice)
    await seed.ask("create project called Home errands", "Done.")
    await seed.ask("The plumber comes on Friday.", "Noted.")
    await seed.ask("create project called Nepal trip", "Done.")
    await seed.ask("We will take the Jimny.", "Noted.")
    seed.close()
    await settle(voice)
    wake = Wake(voice)
    book = SpeakerTurnEvidenceBook(threshold=0.45, enforce=True, follow_up=False)
    wake.turns.bind_speaker_evidence(book)

    def accept(text):
        turn = wake.transcript(text)
        book.observe_turn(turn)
        book.resolve(turn.turn_id, score=0.8, reason="offline-owner")
        return turn

    wake.speech()
    accept("Which vehicle did we choose?")
    await wake.turns.prepare()
    assert wake.response()[0]
    wake.reply("You chose the Jimny.")
    await settle(voice)
    wake.speech()
    accept("Which places can I visit?")
    await settle(voice)
    assert wake.response()[0]
    wake.reply("Kathmandu.")
    await settle(voice)
    # Separate accepted input, same activity (missed VAD onset / provider tail).
    # Even independent owner evidence must not lend it another turn's context.
    tail = accept("When is the plumber coming for Home errands?")
    assert tail.turn_id not in wake.turns._delivered_turns
    assert wake.response()[0] is False
    wake.close()


@pytest.mark.asyncio
async def test_repair_does_not_expire_a_transcript_that_just_arrived(lab, monkeypatch):
    import jarvis.voice.project_voice as module

    voice = await lab.runtime()
    wake = Wake(voice)
    wake.speech()
    accepted = []

    def provider_deadline(epoch):
        # Canonical input synchronously clears the provider wait before its
        # Event waiter has had an event-loop turn to observe it.
        accepted.append(wake.transcript("Which vehicle did we choose?"))

    monkeypatch.setattr(module, "_SOURCE_WAIT_SECONDS", 0)
    wake.turns.final_input_deadline = provider_deadline
    result = await wake.turns._wait_source_while_expected(
        wake.conversation.user_activity_epoch
    )
    assert result is accepted[0]
    wake.close()


@pytest.mark.asyncio
async def test_context_from_old_transport_is_not_assumed_replayed(follow_up):
    wake = follow_up
    project = wake.runtime._project_turns
    # A handoff restores a bounded canonical tail, not all historical live
    # turns. Simulate a prior live row omitted from that bounded replay.
    await wake.say(OWNER, 2)
    spoken = time.monotonic()
    wake.gemini_answers("The permits are ready.", "Understood.", input_finished=True)
    assert await _until(lambda: wake.heard_since(spoken) > 0, 3)
    wake.gemini_turn_complete()
    assert await _until(lambda: wake.runtime._agent_state == "listening", 3)
    await settle(wake.runtime._project_memory)
    project.observe_transport_switch([])
    # No restored private context is asserted by this callback. A later
    # packet containing the old live row needs explicit delivery again.
    await wake.say(OWNER, 2)
    wake.rt._start_new_generation()
    wake.rt._handle_server_content(
        types.LiveServerContent(
            input_transcription=types.Transcription(
                text="What did I say about the permits?", finished=True
            )
        )
    )
    source = project._latest_user()
    assert source.text == "What did I say about the permits?"
    assert await _until(lambda: project._outcome_if_done(source) is not None, 3)
    assert project._outcome_if_done(source).status == "ready"
    assert project._owner.coordinator.validate_current(
        project._outcome_if_done(source).packet
    )
    assert (
        project._verified_context_allows(wake.conversation.user_activity_epoch) is False
    )
    wake.gemini_turn_complete()


@pytest.mark.asyncio
async def test_verified_follow_up_requires_fresh_calendar_after_rollover(follow_up):
    wake = follow_up
    project = wake.runtime._project_turns
    day, offset = project._fast_calendar
    # Model context was last prepared on the preceding local calendar day.
    project._fast_calendar = (day - timedelta(days=1), offset)
    await wake.say(OWNER, 2)
    started = time.monotonic()
    wake.gemini_answers(
        "Which places can I visit?", "Kathmandu and Pokhara.", input_finished=True
    )
    await asyncio.sleep(0.3)
    assert wake.heard_since(started) == 0
    wake.gemini_turn_complete()
    assert await _until(lambda: project.metrics.repairs == 1, 6)
