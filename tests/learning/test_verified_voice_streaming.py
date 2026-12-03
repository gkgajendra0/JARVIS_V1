"""Prepare canonical input before generating private speech, not after it."""

import asyncio
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
from google.genai import types
from test_project_voice import Wake, settle
from test_project_voice import lab as project_lab
from test_voice_diagnostics import FakeProtector, report
from test_voice_request_lifecycle import OTHER, OWNER, Harness, _until

from jarvis.voice import voice_diagnostics as vd
from jarvis.voice.agent import PROJECT_REQUEST_FIRST_INSTRUCTIONS, JarvisVoiceAgent
from jarvis.voice.project_voice import VoiceProjectTools

lab = project_lab


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider, enforce, expected",
    [("gemini", True, True), ("gemini", False, False), ("openai", True, False)],
)
async def test_request_first_is_session_local_and_does_not_expand_tools(
    lab, provider, enforce, expected
):
    voice = await lab.runtime()
    voice._provider = provider
    wake = Wake(voice)
    wake.turns.bind_speaker_evidence(SimpleNamespace(enforcing=enforce))
    assert wake.turns.request_first is expected
    tools = VoiceProjectTools(wake.turns).tools
    assert {t.id for t in tools} == {
        "prepare_project_turn",
        "search_project_history",
        "forget_saved_history",
    }
    prepare = next(t for t in tools if t.id == "prepare_project_turn")
    assert (
        "every substantive answer" in prepare.info.raw_schema["description"]
    ) is expected
    agent = JarvisVoiceAgent(tools=tools, project_request_first=expected)
    assert (PROJECT_REQUEST_FIRST_INSTRUCTIONS in agent.instructions) is expected
    assert (
        PROJECT_REQUEST_FIRST_INSTRUCTIONS
        not in JarvisVoiceAgent(project_request_first=True).instructions
    )
    wake.close()


@pytest.mark.asyncio
async def test_preparation_does_not_release_an_older_same_activity_request(
    lab, monkeypatch
):
    voice = await lab.runtime()
    wake = Wake(voice)
    await wake.ask("create project called Nepal trip", "Done.")
    await wake.ask("We booked the Yak and Yeti.", "Noted.")
    wake.speech()
    first = wake.transcript("Which hotel did we book?")
    await settle(voice)
    outcome = await wake.turns._outcome_future(first)
    original_outcome = wake.turns._outcome_future
    held = asyncio.get_running_loop().create_future()
    entered = asyncio.Event()

    def wait_for_outcome(turn):
        if turn is first:
            entered.set()
            return held
        return original_outcome(turn)

    monkeypatch.setattr(wake.turns, "_outcome_future", wait_for_outcome)
    task = asyncio.create_task(wake.turns.prepare())
    await asyncio.wait_for(entered.wait(), 2)
    wake.transcript("A different request without another local onset.")
    held.set_result(outcome)
    result = await task
    assert result == {"status": "unavailable", "reason": "request_changed"}
    assert "Yak and Yeti" not in str(result)
    wake.close()


@pytest_asyncio.fixture
async def verified(lab, learning, monkeypatch):
    voice = await lab.runtime()
    seed = Wake(voice)
    await seed.ask("create project called Nepal trip", "Done.")
    await seed.ask("We will take the Jimny.", "Noted.")
    seed.close()
    await settle(voice)
    harness = Harness(voice, monkeypatch, learning.service, real_capture=True)
    try:
        yield harness
    finally:
        await harness.stop()


def prepare_call(harness, question, identity):
    rt = harness.rt
    rt._start_new_generation()
    rt._handle_server_content(
        types.LiveServerContent(input_transcription=types.Transcription(text=question))
    )
    rt._handle_tool_calls(
        types.LiveServerToolCall(
            function_calls=[
                types.FunctionCall(id=identity, name="prepare_project_turn", args={})
            ]
        )
    )


@pytest.mark.asyncio
async def test_verified_tool_path_streams_first_answer_and_follow_up(verified):
    await verified.start()
    project = verified.runtime._project_turns
    assert project.request_first
    prior_tools = project.metrics.tool_path_turns
    for index, question in enumerate(
        ["Which vehicle did we choose?", "What is the capital of Nepal?"], start=1
    ):
        await verified.say(OWNER, 2.0)
        prepare_call(verified, question, f"prepare-{index}")
        assert await _until(
            lambda expected=prior_tools + index: (
                project.metrics.tool_path_turns == expected
            ),
            3.0,
        ), (project.request_first, project.metrics.snapshot(), verified.user_turns())
        started = time.monotonic()
        verified.gemini_answers("", "The verified answer.")
        # The spoken generation has NO turn_complete yet. It must stream on
        # the already-finalized, exact verified request instead of buffering
        # its entire duration or discarding/re-requesting an initial answer.
        assert await _until(lambda at=started: verified.heard_since(at) > 0, 2.0)
        assert project.metrics.repairs == 0
        assert project.metrics.preloads == 0
        verified.gemini_turn_complete()
        assert await _until(lambda: verified.runtime._agent_state == "listening", 3.0)


@pytest.mark.asyncio
async def test_preparation_denies_non_owner_before_private_speech(verified):
    await verified.start()
    await verified.say(OTHER, 2.0)
    started = time.monotonic()
    prepare_call(verified, "Which vehicle did we choose?", "non-owner")
    assert await _until(
        lambda: verified.runtime._project_turns.metrics.delivered > 0, 3
    )
    project = verified.runtime._project_turns
    assert not project.private_released
    verified.gemini_answers("", "The private Jimny.")
    verified.gemini_turn_complete()
    await asyncio.sleep(0.5)
    assert verified.heard_since(started) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("voice, seconds", [(OTHER, 2.0), (OWNER, 0.2)])
async def test_new_speaker_cannot_reuse_prepared_owner_context(
    verified, voice, seconds
):
    await verified.start()
    project = verified.runtime._project_turns
    prior = project.metrics.tool_path_turns
    await verified.say(OWNER, 2.0)
    prepare_call(verified, "Which vehicle did we choose?", "owner-context")
    assert await _until(lambda: project.metrics.tool_path_turns == prior + 1, 3)
    assert project.private_released
    verified.gemini_answers("", "You chose the Jimny.")
    verified.gemini_turn_complete()
    assert await _until(lambda: verified.runtime._agent_state == "listening", 3)
    await verified.say(voice, seconds)
    started = time.monotonic()
    prepare_call(verified, "Which hotel did we book?", "unverified-follow-up")
    assert await _until(lambda: "Which hotel did we book?" in verified.user_turns(), 3)
    # Even a model that ignores the denied preparation cannot speak the
    # private context already present from the owner's previous request.
    verified.gemini_answers("", "The private booking.")
    verified.gemini_turn_complete()
    assert await _until(lambda: verified.ended, 4)
    assert verified.heard_since(started) == 0


@pytest.mark.asyncio
async def test_tool_without_input_cannot_inherit_the_last_owner_request(verified):
    await verified.start()
    project = verified.runtime._project_turns
    prior = project.metrics.tool_path_turns
    await verified.say(OWNER, 2.0)
    prepare_call(verified, "Which vehicle did we choose?", "owner-context")
    assert await _until(lambda: project.metrics.tool_path_turns == prior + 1, 3)
    verified.gemini_answers("", "You chose the Jimny.")
    verified.gemini_turn_complete()
    assert await _until(lambda: verified.runtime._agent_state == "listening", 3)
    await verified.say(OTHER, 2.0)
    started = time.monotonic()
    prepare_call(verified, "", "no-input")
    verified.gemini_answers("", "The private booking.")
    verified.gemini_turn_complete()
    await asyncio.sleep(0.5)
    assert project.metrics.tool_path_turns == prior + 1
    assert verified.heard_since(started) == 0


@pytest.mark.asyncio
async def test_tool_boundary_does_not_certify_complete_transcript_capture(
    verified, tmp_path
):
    """Native tool finality can split one utterance; never grade it as capture success."""
    diagnostics = vd.VoiceDiagnostics(tmp_path, protector=FakeProtector())
    verified.runtime._project_memory.diagnostics = diagnostics
    await verified.start()
    diagnostics.attach(verified.session, verified.bridge)
    project = verified.runtime._project_turns
    prior = project.metrics.tool_path_turns
    await verified.say(OWNER, 2.0)
    prepare_call(verified, "We will take", "prefix-only")
    assert await _until(lambda: project.metrics.tool_path_turns == prior + 1, 3)
    started = time.monotonic()
    verified.gemini_answers(" the Jimny.", "You will take the Jimny.")
    assert await _until(lambda: verified.heard_since(started) > 0, 2)
    assert verified.user_turns() == ["We will take"]
    # Record/report before the delayed final: the spoken name has not been
    # captured in canonical history yet, even though preparation succeeded.
    await asyncio.sleep(0.1)
    data, _ = await report(diagnostics, tmp_path)
    verdict = vd.assess(data)
    assert verdict["capture_verified_automatically"] is False
    assert verdict["capture_anomalies"] > 0
    verified.gemini_turn_complete()
    assert await _until(lambda: "the Jimny." in verified.user_turns(), 2)
