"""Request identity with late and multiple final transcripts, using real turns."""

import pytest

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.memory.reply_settlement import ReplySettlement


def _session():
    conversation = ConversationSession()
    conversation.start()
    settlement = ReplySettlement(
        speech_feed=True, activity_epoch=lambda: conversation.user_activity_epoch
    )
    return conversation, settlement


def _accept(conversation, settlement, text, role=ConversationRole.USER):
    turn = conversation.accept_turn(role, text)
    settlement.observe(turn)
    return turn


@pytest.mark.asyncio
async def test_first_late_transcript_binds_without_settling_on_an_interloper():
    c, s = _session()
    c.begin_user_activity()
    s.speech_started()
    s.tool_started()
    request = _accept(c, s, "Correction. My diet preference is vegetarian.")
    c.begin_user_activity()
    interloper = _accept(c, s, "hmm")
    assert s.bind_request() == request.turn_id
    assert not await s.wait(request.turn_id, 0.001)
    _accept(c, s, "Please repeat.", ConversationRole.ASSISTANT)
    s.speech_finished(tool_call=False, interrupted=False)
    assert await s.wait(request.turn_id, 0.01)
    assert not await s.wait(interloper.turn_id, 0.001)
    s.close()


def test_an_already_accepted_request_is_not_replaced_by_a_second_final():
    c, s = _session()
    c.begin_user_activity()
    request = _accept(c, s, "Correction. My diet preference is vegetarian.")
    s.speech_started()
    s.tool_started()
    second = _accept(c, s, "okay")
    assert s.bind_request() == request.turn_id
    # Output authorization follows the latest accepted transcript of the
    # activity, even though mutation tools remain bound to the original one.
    assert s.current_request(c.user_activity_epoch) == second.turn_id
    s.close()


@pytest.mark.asyncio
async def test_final_speech_settles_ordinary_learning_without_assistant_transcript():
    c, s = _session()
    c.begin_user_activity()
    request = _accept(c, s, "I bought a City.")
    s.speech_started()
    assert not await s.wait(request.turn_id, 0.001)
    s.speech_finished(tool_call=False, interrupted=False)
    assert await s.wait(request.turn_id, 0.01)
    s.close()


@pytest.mark.asyncio
async def test_an_interloper_waits_for_its_own_reply_to_end():
    c, s = _session()
    c.begin_user_activity()
    request = _accept(c, s, "I bought a City.")
    s.speech_started()
    s.tool_started()
    c.begin_user_activity()
    interloper = _accept(c, s, "Correction. My diet preference is vegetarian.")
    _accept(c, s, "Finishing the first reply.", ConversationRole.ASSISTANT)
    s.speech_finished(tool_call=False, interrupted=False)
    assert await s.wait(request.turn_id, 0.01)
    assert not await s.wait(interloper.turn_id, 0.001)
    s.speech_started()
    assert s.bind_request() == interloper.turn_id
    s.speech_finished(tool_call=False, interrupted=False)
    assert await s.wait(interloper.turn_id, 0.01)
    s.close()


def test_output_does_not_borrow_a_newer_epochs_request():
    c, s = _session()
    old_epoch = c.begin_user_activity()
    s.speech_started()  # No accepted transcript for this generation's epoch.
    c.begin_user_activity()
    _accept(c, s, "New and unrelated request.")
    assert s.current_request(old_epoch) is None
    s.close()


def test_known_epoch_does_not_rebind_to_an_interloper_before_the_first_tool():
    c, s = _session()
    c.begin_user_activity()
    request = _accept(c, s, "Correction. My diet preference is vegetarian.")
    s.speech_started()
    c.begin_user_activity()
    _accept(c, s, "hmm")
    assert s.bind_request() == request.turn_id
    s.close()


def test_pruning_an_earlier_transcript_preserves_latest_exact_epoch_output():
    c = ConversationSession()
    c.start()
    epoch = c.begin_user_activity()
    s = ReplySettlement(
        limit=2, speech_feed=True, activity_epoch=lambda: c.user_activity_epoch
    )
    _accept(c, s, "first final")
    _accept(c, s, "second final")
    latest = _accept(c, s, "third final")
    assert s.current_request(epoch) == latest.turn_id
    s.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
async def test_real_learning_waits_for_final_speech_and_respects_first_wake_claim(
    learning, explicit
):
    from test_explicit_request_learning_isolation import GatedFacts, _runtime, _until

    r = _runtime(learning, GatedFacts())
    c, s = _session()
    observe = r.bind(c, learning.grant, reply_settlement=s)
    try:
        c.begin_user_activity()
        s.speech_started()
        s.tool_started()
        request = _accept(c, s, "I own a City")
        observe(request)
        await _until(lambda: r._stage == "reply_settlement")
        assert await learning.count() == 0
        if explicit:
            c.begin_user_activity()
            _accept(c, s, "hmm")
            bound = s.bind_request()
            assert bound == request.turn_id
            learning.service.claim_explicit_request(
                session_id=c.session_id, turn_id=bound
            )
        # No accepted assistant transcript: the completed speech handle is
        # enough to release ordinary learning, while an explicit claim vetoes it.
        s.speech_finished(tool_call=False, interrupted=False)
        await r.drain()
        assert await learning.count() == (0 if explicit else 1)
    finally:
        s.close()
        await r.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True])
async def test_explicit_request_before_first_transcript_excludes_late_learning(
    learning, ended
):
    from test_explicit_request_learning_isolation import GatedFacts, _runtime

    r = _runtime(learning, GatedFacts())
    c, s = _session()
    observe = r.bind(c, learning.grant, reply_settlement=s)
    claims = []

    def claim(turn_id):
        claims.append(turn_id)
        learning.service.claim_explicit_request(
            session_id=c.session_id, turn_id=turn_id
        )

    try:
        c.begin_user_activity()
        s.speech_started()
        # The explicit tool will reject because there is no canonical source.
        assert s.claim_request(claim) is None
        assert not claims
        if ended:
            s.speech_finished(tool_call=False, interrupted=False)
        request = _accept(c, s, "I own a City")
        assert claims == [request.turn_id]
        # Canonical observer order: settlement exclusions precede learning.
        observe(request)
        if not ended:
            s.speech_finished(tool_call=False, interrupted=False)
        await r.drain()
        assert await learning.count() == 0
    finally:
        s.close()
        await r.close()


def test_pending_explicit_exclusion_never_claims_an_interlopers_epoch():
    c, s = _session()
    c.begin_user_activity()
    old = _accept(c, s, "earlier")
    c.begin_user_activity()
    s.speech_started()
    claims = []
    assert s.claim_request(claims.append) is None
    assert not claims  # The earlier accepted turn is not this request.
    c.begin_user_activity()
    _accept(c, s, "unrelated interloper")
    assert not claims
    assert old.turn_id not in claims
    s.close()


def test_known_request_is_claimed_immediately_and_late_binding_claims_once():
    c, s = _session()
    c.begin_user_activity()
    request = _accept(c, s, "accepted request")
    s.speech_started()
    claims = []
    assert s.claim_request(claims.append) == request.turn_id
    assert claims == [request.turn_id]
    s.close()

    c, s = _session()
    c.begin_user_activity()
    assert s.claim_request(claims.append) is None
    late = _accept(c, s, "first final")
    _accept(c, s, "second final")
    assert claims == [request.turn_id, late.turn_id]
    s.close()


def test_pending_exclusion_survives_chain_expiry_but_not_conversation_close():
    c = ConversationSession()
    c.start()
    c.begin_user_activity()
    clock = [0.0]
    s = ReplySettlement(
        speech_feed=True,
        clock=lambda: clock[0],
        activity_epoch=lambda: c.user_activity_epoch,
    )
    claims = []
    assert s.claim_request(claims.append) is None
    clock[0] = 100.0
    request = _accept(c, s, "late after expiry")
    assert claims == [request.turn_id]
    c.begin_user_activity()
    assert s.claim_request(claims.append) is None
    s.close()
    _accept(c, s, "late after close")
    assert claims == [request.turn_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["remember", "correct", "forget"])
async def test_real_memory_tool_rejection_before_transcript_vetoes_late_learning(
    learning, operation
):
    from test_explicit_request_learning_isolation import GatedFacts, _runtime

    from jarvis.voice.memory_tools import (
        ExplicitMemoryAuthorizationError,
        MemoryAgentTools,
    )

    r = _runtime(learning, GatedFacts())
    c, settlement = _session()
    observe = r.bind(c, learning.grant, reply_settlement=settlement)
    c.begin_user_activity()
    settlement.speech_started()
    tools = MemoryAgentTools(learning.service, c, request_binding=settlement)
    try:
        kwargs = {"predicate": "vehicle"}
        if operation != "forget":
            kwargs["value"] = "City"
        with pytest.raises(
            ExplicitMemoryAuthorizationError, match="transcript is not available"
        ):
            await getattr(tools, operation)(**kwargs)
        settlement.speech_finished(tool_call=False, interrupted=False)
        turn = _accept(c, settlement, "I own a City")
        observe(turn)
        await r.drain()
        from types import SimpleNamespace

        assert learning.authority.explicitly_claimed(
            SimpleNamespace(turn_id=turn.turn_id, turns=())
        )
        assert await learning.count() == 0
    finally:
        settlement.close()
        await r.close()


class _Handle:
    def __init__(self):
        self.interrupted = False

    def done(self):
        return False


@pytest.mark.asyncio
async def test_new_native_input_retires_interrupted_chain_not_its_late_callbacks():
    c = ConversationSession()
    c.start()
    owner = [None]
    s = ReplySettlement(
        speech_feed=True,
        activity_epoch=lambda: c.user_activity_epoch,
        speech_owner=lambda: owner[0],
    )
    c.begin_user_activity()
    old = _accept(c, s, "Earlier request")
    old_handle = _Handle()
    s.speech_started(handle=old_handle, provider_input_id="old-input")
    owner[0] = old_handle
    assert s.bind_current_request() == old.turn_id
    c.begin_user_activity()
    old_handle.interrupted = True
    new_handle = _Handle()
    s.speech_started(handle=new_handle, provider_input_id="new-input")
    owner[0] = new_handle
    assert s.bind_current_request() is None
    current = c.accept_turn(
        ConversationRole.USER, "New request", external_item_id="new-input"
    )
    s.observe(current)
    assert s.bind_current_request() == current.turn_id
    assert await s.wait(old.turn_id, 0.01)
    assert not await s.wait(current.turn_id, 0.001)
    owner[0] = old_handle
    assert s.bind_current_request() is None
    claims = []
    assert s.claim_request(claims.append) is None
    assert not claims
    s.speech_finished(handle=old_handle, tool_call=True, interrupted=True)
    s.tool_started(existing_only=True)
    owner[0] = new_handle
    assert s.bind_current_request() == current.turn_id
    assert not await s.wait(current.turn_id, 0.001)
    s.speech_finished(handle=new_handle, tool_call=False, interrupted=False)
    assert await s.wait(current.turn_id, 0.01)
    s.close()


@pytest.mark.parametrize(
    ("identity", "interrupted"),
    [("different-input", True), ("new-input", False), (None, True)],
)
def test_new_activity_without_exact_safe_provider_boundary_does_not_rebind(
    identity, interrupted
):
    c, s = _session()
    c.begin_user_activity()
    original = _accept(c, s, "Original request")
    previous = _Handle()
    s.speech_started(handle=previous, provider_input_id="original-input")
    s.tool_started()
    c.begin_user_activity()
    previous.interrupted = interrupted
    s.speech_started(handle=_Handle(), provider_input_id="new-input")
    newer = c.accept_turn(
        ConversationRole.USER, "Another turn", external_item_id=identity
    )
    s.observe(newer)
    assert s.bind_request() == original.turn_id
    assert s.bind_current_request() is None
    s.close()


def test_late_tool_completion_cannot_open_a_new_reply_chain():
    c, s = _session()
    c.begin_user_activity()
    _accept(c, s, "Original request")
    s.speech_started()
    s.speech_finished(tool_call=False, interrupted=False)
    s.tool_started(existing_only=True)
    assert not s._chain_active
    s.close()
