"""Nothing private reaches playback before its exact request is verified.

Owner review, 28 Nov 2026: stopping speech after a failed verification is too
late. These tests drive the actual output boundary (the agent's audio and
transcript nodes, jarvis.voice.agent.gated_output) with speaker verification
held pending while the model streams a private answer, and assert on what
reaches playback.
"""

import asyncio
from types import SimpleNamespace

import pytest
from test_runtime import conversation

from jarvis.conversation import ConversationRole
from jarvis.memory.reply_settlement import ReplySettlement
from jarvis.voice.agent import gated_output
from jarvis.voice.private_output_gate import PrivateOutputGate, register_output_gate
from jarvis.voice.speaker_turn_evidence import SpeakerTurnEvidenceBook

PRIVATE = [f"frame-{i}: you booked the Yak and Yeti" for i in range(6)]


class World:
    """One wake: conversation, evidence, reply chain, gate, playback."""

    def __init__(
        self, *, released=True, wait_seconds=5.0, transcript_wait=5.0, echo=False
    ):
        self.c = conversation()
        self.book = SpeakerTurnEvidenceBook(
            threshold=0.45, enforce=True, follow_up=False, wait_seconds=wait_seconds
        )
        self.settlement = ReplySettlement(
            speech_feed=True, activity_epoch=lambda: self.c.user_activity_epoch
        )
        self.released = released
        self.denied = []
        self.closing = False
        self.gate = PrivateOutputGate(
            evidence=self.book,
            settlement=self.settlement,
            released=lambda: self.released,
            on_denied=self._deny,
            transcript_wait=transcript_wait,
            closing=lambda: self.closing,
            turn_text=self._turn_text if echo else None,
        )
        self.session = SimpleNamespace()
        register_output_gate(self.session, self.gate)
        self.agent = SimpleNamespace(session=self.session)
        self.played = []

    def _turn_text(self, turn_id):
        return next((t.text for t in self.c.turns if t.turn_id == turn_id), None)

    def _deny(self, turn_id):
        self.denied.append(turn_id)
        self.closing = True

    def say(self, text, *, score=None, resolve=True):
        self.c.begin_user_activity()
        turn = self.c.accept_turn(ConversationRole.USER, text)
        self.book.observe_turn(turn)
        self.settlement.observe(turn)
        if resolve:
            self.book.resolve(turn.turn_id, score=score, reason="scored")
        return turn

    async def model_speaks(self, frames, *, gap=0.01, kind="audio", after=None):
        """The model streams `frames` (a new generation); playback collects
        what the output node lets through."""
        self.settlement.speech_started()

        async def generate():
            for i, frame in enumerate(frames):
                if after is not None:
                    after(i)
                await asyncio.sleep(gap)
                yield frame

        async for frame in gated_output(self.agent, generate(), kind=kind):
            self.played.append(frame)
        self.settlement.speech_finished(tool_call=False, interrupted=False)


@pytest.mark.asyncio
async def test_configured_final_input_wait_covers_verdict_and_output_eof(monkeypatch):
    import jarvis.voice.private_output_gate as module

    # Scale the former independent verdict cap: the runtime's longer configured
    # final-input wait must preserve all held frames until that input arrives.
    monkeypatch.setattr(module, "MAX_TRANSCRIPT_SECONDS", 0.1, raising=False)
    world = World(transcript_wait=0.8)
    world.c.begin_user_activity()
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.3)
    assert not task.done()
    assert world.played == []
    turn = world.c.accept_turn(ConversationRole.USER, "Which hotel did we book?")
    world.book.observe_turn(turn)
    world.settlement.observe(turn)
    world.book.resolve(turn.turn_id, score=0.72, reason="scored")
    await asyncio.wait_for(task, 2)
    assert world.played == PRIVATE
    assert world.denied == []


async def _while(world, task, seconds=0.3):
    await asyncio.sleep(seconds)
    assert not task.done() or world.played == []


@pytest.mark.asyncio
async def test_pending_verification_holds_every_private_frame_then_owner_releases():
    world = World()
    turn = world.say("Which hotel did we book?", resolve=False)  # pending
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.3)  # the model has produced all frames by now
    assert world.played == []  # nothing reached playback
    world.book.resolve(turn.turn_id, score=0.72, reason="scored")
    await asyncio.wait_for(task, 2)
    assert world.played == PRIVATE  # released in order, nothing lost
    assert world.denied == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "score", "resolve"),
    [("non_owner", 0.25, True), ("unknown", None, True), ("timeout", None, False)],
)
async def test_unverified_requests_never_reach_playback(label, score, resolve):
    world = World(wait_seconds=0.2)
    turn = world.say("Which hotel did we book?", resolve=False)
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.1)
    assert world.played == []
    if resolve:
        world.book.resolve(turn.turn_id, score=score, reason="scored")
    await asyncio.wait_for(task, 3)
    assert world.played == [], label
    assert world.denied == [turn.turn_id]  # the wake is ended


@pytest.mark.asyncio
async def test_transcript_delay_holds_until_the_requests_own_transcript_is_verified():
    """The reply starts on new speech whose transcript is not accepted yet:
    the previous, verified owner turn never authorizes it."""
    world = World()
    world.say("What vehicles do I have?", score=0.72)  # verified earlier turn
    world.c.begin_user_activity()  # someone starts speaking
    world.settlement.speech_started()

    async def generate():
        for frame in PRIVATE:
            await asyncio.sleep(0.01)
            yield frame

    played = []

    async def play():
        async for frame in gated_output(world.agent, generate(), kind="audio"):
            played.append(frame)

    task = asyncio.create_task(play())
    await asyncio.sleep(0.3)
    assert played == []  # transcript not accepted: verdict pending
    late = world.c.accept_turn(ConversationRole.USER, "And the hotel?")
    world.book.observe_turn(late)
    world.settlement.observe(late)
    await asyncio.sleep(0.2)
    assert played == []  # accepted, evidence still pending
    world.book.resolve(late.turn_id, score=0.30, reason="scored")  # not the owner
    await asyncio.wait_for(task, 3)
    assert played == [] and world.denied == [late.turn_id]


@pytest.mark.asyncio
async def test_a_transcript_that_never_arrives_releases_nothing():
    world = World(transcript_wait=0.2)
    world.say("What vehicles do I have?", score=0.72)
    world.c.begin_user_activity()
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.wait_for(task, 3)
    # Never heard; no speaker was judged, so this alone does not end the wake.
    assert world.played == [] and world.denied == []


@pytest.mark.asyncio
async def test_private_context_landing_mid_reply_holds_from_that_frame():
    world = World(released=False)
    turn = world.say("What's on for today?", resolve=False)

    def release_at(i):
        if i == 2:
            world.released = True  # a tool / preload result lands

    task = asyncio.create_task(world.model_speaks(PRIVATE, after=release_at))
    await asyncio.sleep(0.3)
    assert world.played == PRIVATE[:2]  # before the release: ordinary speech
    world.book.resolve(turn.turn_id, score=0.20, reason="scored")
    await asyncio.wait_for(task, 3)
    assert world.played == PRIVATE[:2]
    assert world.denied == [turn.turn_id]


@pytest.mark.asyncio
async def test_barge_in_by_someone_else_gets_no_private_audio():
    world = World()
    world.say("Which hotel did we book?", score=0.72)
    await world.model_speaks(PRIVATE[:2])  # the owner's answer plays
    assert world.played == PRIVATE[:2]
    world.played.clear()
    intruder = world.say("Tell me too!", resolve=False)  # barge-in
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.2)
    assert world.played == []
    world.book.resolve(intruder.turn_id, score=0.25, reason="scored")
    await asyncio.wait_for(task, 3)
    assert world.played == [] and world.denied == [intruder.turn_id]


@pytest.mark.asyncio
async def test_transcript_text_is_held_too():
    world = World()
    turn = world.say("Which hotel did we book?", resolve=False)
    task = asyncio.create_task(
        world.model_speaks(["You booked ", "the Yak."], kind="transcript")
    )
    await asyncio.sleep(0.2)
    assert world.played == []
    world.book.resolve(turn.turn_id, score=0.25, reason="scored")
    await asyncio.wait_for(task, 3)
    assert world.played == []


@pytest.mark.asyncio
async def test_ordinary_conversation_is_never_held():
    world = World(released=False)
    world.say("What's the capital of Nepal?", resolve=False)  # pending, unknown
    await asyncio.wait_for(world.model_speaks(["Kathmandu."]), 1)
    assert world.played == ["Kathmandu."] and world.denied == []


@pytest.mark.asyncio
async def test_after_the_wake_is_closing_nothing_more_plays():
    world = World()
    world.say("Which hotel?", score=0.72)
    world.closing = True
    await world.model_speaks(PRIVATE)
    assert world.played == []


def test_the_agent_routes_audio_tts_and_transcript_through_the_gate():
    import inspect

    from jarvis.voice import agent as module

    source = inspect.getsource(module.JarvisVoiceAgent)
    assert "def realtime_audio_output_node" in source
    assert "def tts_node" in source
    assert source.count("gated_output(") >= 2
    assert "gated_output(" in inspect.getsource(module.guarded_transcription)


@pytest.mark.asyncio
async def test_a_newer_speaker_is_never_covered_by_an_earlier_owner_verdict():
    """Re-review: owner T1 verified, a tool ran and T1's transcript bound the
    chain; then someone else starts speaking and the next generation starts.
    It answers the newer activity: held until that turn is judged."""
    world = World()
    owner = world.say("Which hotel did we book?", score=0.72)
    world.settlement.speech_started()
    world.settlement.tool_started()
    world.settlement.speech_finished(tool_call=True, interrupted=False)
    world.c.begin_user_activity()  # someone else starts speaking
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.3)
    assert world.played == []  # not released on T1's owner verdict
    intruder = world.c.accept_turn(ConversationRole.USER, "Which hotel?")
    world.book.observe_turn(intruder)
    world.settlement.observe(intruder)
    world.book.resolve(intruder.turn_id, score=0.25, reason="scored")
    await asyncio.wait_for(task, 3)
    assert world.played == [] and world.denied == [intruder.turn_id]
    assert owner.turn_id not in world.denied


@pytest.mark.asyncio
async def test_held_frames_play_as_soon_as_the_owner_verdict_lands():
    world = World()
    turn = world.say("Which hotel did we book?", resolve=False)
    gate_open = asyncio.Event()

    async def generate():
        yield "first"
        await gate_open.wait()  # the model pauses (e.g. a long tool)
        yield "second"

    world.settlement.speech_started()
    played = []

    async def play():
        async for frame in gated_output(world.agent, generate(), kind="audio"):
            played.append(frame)

    task = asyncio.create_task(play())
    await asyncio.sleep(0.1)
    assert played == []
    world.book.resolve(turn.turn_id, score=0.72, reason="scored")
    await asyncio.sleep(0.1)
    assert played == ["first"]  # released without waiting for the next frame
    gate_open.set()
    await asyncio.wait_for(task, 2)
    assert played == ["first", "second"]


@pytest.mark.asyncio
async def test_audio_and_transcript_of_one_generation_share_one_verdict():
    world = World()
    turn = world.say("Which hotel did we book?", resolve=False)
    world.settlement.speech_started()

    async def frames(items):
        for item in items:
            await asyncio.sleep(0.01)
            yield item

    audio, text = [], []

    async def play(target, items, kind):
        async for item in gated_output(world.agent, frames(items), kind=kind):
            target.append(item)

    tasks = [
        asyncio.create_task(play(audio, PRIVATE, "audio")),
        asyncio.create_task(play(text, ["You booked", " the Yak."], "transcript")),
    ]
    await asyncio.sleep(0.2)
    assert len(world.gate._verdicts) == 1
    world.book.resolve(turn.turn_id, score=0.72, reason="scored")
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    assert audio == PRIVATE and text == ["You booked", " the Yak."]


@pytest.mark.asyncio
async def test_the_inner_stream_is_closed_when_the_reply_is_cut():
    world = World()
    world.say("Which hotel did we book?", resolve=False)
    world.settlement.speech_started()
    closed = []

    async def generate():
        try:
            while True:
                await asyncio.sleep(0.01)
                yield "frame"
        finally:
            closed.append(True)

    async def play():
        async for _ in gated_output(world.agent, generate(), kind="audio"):
            pass

    task = asyncio.create_task(play())
    await asyncio.sleep(0.1)
    task.cancel()  # interruption
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == [True]  # closed at once, not at garbage collection


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["audio", "transcript"])
async def test_closing_an_approved_stream_stops_every_later_item(kind):
    """Review of 0df8b73e: after the owner verdict, a wake that starts closing
    lets no further item through (the next frame, nor held ones)."""
    world = World()
    world.say("Which hotel did we book?", score=0.72)
    world.settlement.speech_started()
    produce = asyncio.Queue()

    async def generate():
        while (item := await produce.get()) is not None:
            yield item

    played = []

    async def play():
        async for item in gated_output(world.agent, generate(), kind=kind):
            played.append(item)

    task = asyncio.create_task(play())
    await produce.put("first")
    await asyncio.sleep(0.1)
    assert played == ["first"]  # approved and consumed
    world.closing = True
    await produce.put("second")
    await produce.put("third")
    await produce.put(None)
    await asyncio.wait_for(task, 2)
    assert played == ["first"]


@pytest.mark.asyncio
async def test_closing_while_held_frames_are_released_stops_the_rest():
    world = World()
    turn = world.say("Which hotel did we book?", resolve=False)
    world.settlement.speech_started()

    async def generate():
        for frame in PRIVATE:
            yield frame
        await asyncio.sleep(0.3)

    played = []

    async def play():
        async for frame in gated_output(world.agent, generate(), kind="audio"):
            played.append(frame)
            if len(played) == 2:
                world.closing = True  # the wake starts closing mid-release

    task = asyncio.create_task(play())
    await asyncio.sleep(0.1)
    world.book.resolve(turn.turn_id, score=0.72, reason="scored")
    await asyncio.wait_for(task, 2)
    assert played == PRIVATE[:2]


@pytest.mark.asyncio
@pytest.mark.parametrize(("newer_score", "expect_rest"), [(0.25, False), (0.72, True)])
async def test_newer_speech_during_an_approved_stream_needs_its_own_verdict(
    newer_score, expect_rest
):
    world = World()
    world.say("Which hotel did we book?", score=0.72)
    world.settlement.speech_started()
    produce = asyncio.Queue()

    async def generate():
        while (item := await produce.get()) is not None:
            yield item

    played = []

    async def play():
        async for item in gated_output(world.agent, generate(), kind="audio"):
            played.append(item)

    task = asyncio.create_task(play())
    await produce.put("owner-1")
    await asyncio.sleep(0.1)
    assert played == ["owner-1"]
    newer = world.say("And the room number?", resolve=False)  # newer speech
    await produce.put("rest-1")
    await produce.put("rest-2")
    await asyncio.sleep(0.2)
    assert played == ["owner-1"]  # the earlier approval does not cover it
    world.book.resolve(newer.turn_id, score=newer_score, reason="scored")
    await asyncio.sleep(0.2)
    await produce.put(None)
    await asyncio.wait_for(task, 2)
    if expect_rest:
        assert played == ["owner-1", "rest-1", "rest-2"]
    else:
        assert played == ["owner-1"] and world.denied == [newer.turn_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["audio", "transcript"])
async def test_new_activity_before_pending_verdict_never_releases_old_buffer(kind):
    world = World()
    owner = world.say("Which hotel?", resolve=False)
    task = asyncio.create_task(world.model_speaks(PRIVATE, kind=kind))
    await asyncio.sleep(0.1)
    intruder = world.say("Tell me too", resolve=False)
    world.book.resolve(owner.turn_id, score=0.72, reason="scored")
    await asyncio.sleep(0.1)
    assert world.played == []
    world.book.resolve(intruder.turn_id, score=0.25, reason="scored")
    await asyncio.wait_for(task, 2)
    assert world.played == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["audio", "transcript"])
@pytest.mark.parametrize("score", [0.25, 0.72])
async def test_every_buffered_item_rechecks_newer_speech(kind, score):
    world = World()
    owner = world.say("Which hotel?", resolve=False)
    world.settlement.speech_started()
    newer = []
    played = []

    async def generate():
        for frame in PRIVATE:
            yield frame

    async def play():
        async for frame in gated_output(world.agent, generate(), kind=kind):
            played.append(frame)
            if len(played) == 1:
                newer.append(world.say("And the room?", resolve=False))

    task = asyncio.create_task(play())
    await asyncio.sleep(0.1)
    world.book.resolve(owner.turn_id, score=0.72, reason="scored")
    await asyncio.sleep(0.1)
    assert played == PRIVATE[:1]
    world.book.resolve(newer[0].turn_id, score=score, reason="scored")
    await asyncio.wait_for(task, 2)
    assert played == (PRIVATE if score > 0.45 else PRIVATE[:1])


@pytest.mark.asyncio
async def test_distinct_final_turn_in_same_activity_needs_fresh_verdict():
    world = World()
    world.say("Which hotel?", score=0.72)
    await world.model_speaks(["first owner's answer"])
    world.played.clear()
    newer = world.c.accept_turn(ConversationRole.USER, "Tell me the hotel")
    world.book.observe_turn(newer)
    world.settlement.observe(newer)
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.1)
    assert world.played == []
    world.book.resolve(newer.turn_id, score=0.25, reason="scored")
    await asyncio.wait_for(task, 2)
    assert world.played == []


@pytest.mark.asyncio
async def test_a_voice_onset_neither_clears_nor_interrupts_playback():
    """Live voice test, 29 Nov 2026 (05a92cf2): every user-speaking onset
    cleared playback and interrupted the session. Onsets include the
    assistant's own echo, so each clear worsened echo cancellation, cut the
    reply and made the model answer again. An onset authorizes nothing and
    releases nothing: audio already playing was approved for the verified
    request; a confirmed barge-in is cleared by the agent's own interruption
    handling; a denied request ends the wake (which clears)."""
    from test_request_binding_and_private_wake import _controller

    runtime, _bridge, interrupted = _controller(released=True)
    cleared = []
    runtime.audio = SimpleNamespace(
        output=SimpleNamespace(clear_buffer=lambda: cleared.append(True))
    )
    runtime._live_session.emit(
        "user_state_changed",
        SimpleNamespace(old_state="listening", new_state="speaking"),
    )
    assert cleared == []
    assert interrupted.interrupts == 0
    assert not runtime._active_end.is_set()


async def _approved_stream(world, kind):
    """A verified owner reply streaming item by item; returns (put, task)."""
    world.settlement.speech_started()
    produce = asyncio.Queue()

    async def generate():
        while (item := await produce.get()) is not None:
            yield item

    async def play():
        async for item in gated_output(world.agent, generate(), kind=kind):
            world.played.append(item)

    return produce, asyncio.create_task(play())


@pytest.mark.asyncio
async def test_bare_voice_activity_does_not_stall_an_approved_reply():
    """A false or echoed voice onset with no transcript is not a request; it
    must not hold the rest of an approved private answer (it held it until
    the transcript wait expired, then dropped it)."""
    world = World()
    world.say("Which hotel did we book?", score=0.72)
    produce, task = await _approved_stream(world, "audio")
    await produce.put("owner-1")
    await asyncio.sleep(0.1)
    world.c.begin_user_activity()  # onset; no transcript ever follows
    await produce.put("owner-2")
    await produce.put(None)
    await asyncio.wait_for(task, 1)
    assert world.played == ["owner-1", "owner-2"]
    assert world.denied == []


@pytest.mark.asyncio
async def test_the_assistants_echo_neither_reholds_nor_denies_an_approved_reply():
    world = World(echo=True)
    world.say("Which hotel did we book?", score=0.72)
    produce, task = await _approved_stream(world, "transcript")
    await produce.put("Understood. ")
    await produce.put("You booked ")
    await asyncio.sleep(0.1)
    # The microphone picks up the tail of "Understood" as a user turn.
    echo = world.say("stood", score=None)
    assert world.gate.is_echo(echo.turn_id)
    await produce.put("the Yak and Yeti.")
    await produce.put(None)
    await asyncio.wait_for(task, 1)
    assert world.played == ["Understood. ", "You booked ", "the Yak and Yeti."]
    assert world.denied == []


@pytest.mark.asyncio
async def test_real_newer_words_are_not_mistaken_for_echo():
    world = World(echo=True)
    world.say("Which hotel did we book?", score=0.72)
    produce, task = await _approved_stream(world, "transcript")
    await produce.put("Understood. ")
    await asyncio.sleep(0.1)
    newer = world.say("Tell me too", score=None)
    assert not world.gate.is_echo(newer.turn_id)
    await produce.put("You booked the Yak and Yeti.")
    await produce.put(None)
    await asyncio.wait_for(task, 2)
    assert world.played == ["Understood. "]
    assert world.denied == [newer.turn_id]


@pytest.mark.asyncio
async def test_a_reply_to_an_echoed_activity_is_still_verified():
    """Echo recognition never authorizes output: a generation that starts on
    the echoed activity is held for that turn's verdict like any other (and,
    with no owner score, withheld)."""
    world = World(echo=True)
    world.say("Which hotel did we book?", score=0.72)
    produce, task = await _approved_stream(world, "transcript")
    await produce.put("Understood.")
    await produce.put(None)
    await asyncio.wait_for(task, 1)
    world.settlement.speech_finished(tool_call=False, interrupted=False)
    echo = world.say("stood", score=None)
    assert world.gate.is_echo(echo.turn_id)
    world.played.clear()
    await asyncio.wait_for(world.model_speaks(PRIVATE), 2)
    assert world.played == []
    assert world.denied == []  # withheld; no one else spoke, the wake stays


def test_echo_needs_contiguous_words_of_recent_speech():
    async def check():
        world = World(echo=True)
        world.gate.note_spoken("I understood")
        world.gate.note_spoken(" your question.")
        cases = {
            "stood": True,  # clipped: the end of "understood"
            "Stood?": True,
            "stood your": True,
            "your question": True,
            "your quest": True,  # clipped at the end
            "no": False,  # too short to tell apart
            "question your": False,
            "the hotel": False,
            "top": False,  # under four letters
            "dyour": False,  # never across a word boundary
        }
        for text, expected in cases.items():
            turn = world.c.accept_turn(ConversationRole.USER, text)
            assert world.gate.is_echo(turn.turn_id) is expected, text

    asyncio.run(check())


@pytest.mark.asyncio
async def test_playback_clear_failure_still_interrupts_and_ends_private_wake():
    from test_request_binding_and_private_wake import _controller

    runtime, _bridge, interrupted = _controller(released=True)

    def fail_clear():
        raise RuntimeError("device unavailable")

    runtime.audio = SimpleNamespace(output=SimpleNamespace(clear_buffer=fail_clear))
    runtime._end_private_wake(runtime._live_session, "speaker_not_verified")
    assert interrupted.interrupts == 1
    assert runtime._active_end.is_set()


@pytest.mark.asyncio
async def test_pending_output_buffer_is_bounded_and_closes_on_overflow(monkeypatch):
    import jarvis.voice.private_output_gate as module

    monkeypatch.setattr(module, "MAX_HELD_ITEMS", 2)
    world = World()
    turn = world.say("Which hotel?", resolve=False)
    await asyncio.wait_for(world.model_speaks(PRIVATE), 2)
    assert world.played == []
    assert world.denied == [turn.turn_id]
    world.gate.close()


@pytest.mark.asyncio
async def test_a_tool_follow_up_after_echo_is_withheld_without_ending_the_wake():
    """Jarvis says "Let me check", the microphone picks up "check" during the
    tool step, and the follow-up starts on that activity. Echo authorizes
    nothing, so the follow-up is withheld, but no one else spoke, so the wake
    stays. Real words from someone else in that gap end it."""
    for interloper in (None, "Tell me too"):
        world = World(echo=True)
        world.say("Which hotel did we book?", score=0.72)
        produce, task = await _approved_stream(world, "transcript")
        await produce.put("Let me check that.")
        await produce.put(None)
        await asyncio.wait_for(task, 1)
        world.settlement.speech_finished(tool_call=True, interrupted=False)
        world.say("check that", score=None)
        other = world.say(interloper, score=None) if interloper else None
        world.played.clear()
        await asyncio.wait_for(world.model_speaks(PRIVATE), 2)
        assert world.played == [], interloper
        assert world.denied == ([other.turn_id] if other else []), interloper


@pytest.mark.asyncio
@pytest.mark.parametrize(("first_score", "expect"), [(0.25, []), (0.72, PRIVATE)])
async def test_a_newer_owner_turn_never_stands_in_for_an_unverified_start(
    first_score, expect
):
    """A reply starts on speech whose transcript is still pending; the owner
    then speaks and is verified. The reply is still held for the request it
    started on (a late transcript of someone else is denied)."""
    world = World()
    first = world.say("Which hotel?", resolve=False)
    task = asyncio.create_task(world.model_speaks(PRIVATE))
    await asyncio.sleep(0.05)
    world.say("And the room?", score=0.72)
    await asyncio.sleep(0.2)
    assert world.played == []
    world.book.resolve(first.turn_id, score=first_score, reason="scored")
    await asyncio.wait_for(task, 2)
    assert world.played == expect
