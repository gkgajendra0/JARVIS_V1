"""When the reply to an owner turn is over, and which owner turn it acts for.

Automatic learning holds its write for an owner turn until Jarvis's reply to
that turn is over, so an explicit memory request made in that reply
(remember / correct / forget, with its consent prompt) is known first and
claims the turn (live voice 27 Nov, turn d6e0274b).

A reply is a chain: one or more generations (speech handles), with tool calls
between them. Personal-context corrections read the catalog first and call
correct_memory in the next generation; with realtime models LiveKit reports
the agent as "listening" between those generations, so the agent state is no
signal. The chain is tracked from speech handles instead:

- the first speech handle starts the chain and binds the latest accepted
  owner turn as its request;
- a handle that finished with a tool call continues the chain (its follow-up
  generation comes next); a handle that finished without one, or was
  interrupted, ends it once no handle is open;
- if the triggering activity has no accepted transcript when the chain
  starts, its first accepted transcript becomes the request, even if a tool
  already ran; later transcripts and other activities never replace it.
  Without activity epochs, one late transcript before the first tool may
  replace the earlier request;
- a chain idle for longer than CHAIN_IDLE_SECONDS (a tool with no follow-up)
  expires.

A turn is settled when the chain that answered it ended, or, outside any
chain, when a newer owner turn or an assistant turn is accepted, or the
conversation ends. A latest interloper still awaits its own reply when an
earlier chain ends. Without a speech feed (text harnesses) every tool acts for
the latest owner turn and an accepted assistant turn settles it. A turn this
tracker never saw is never settled (learning drops rather than guesses).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from time import monotonic

from jarvis.conversation import ConversationRole

MAX_TURNS = 256
CHAIN_IDLE_SECONDS = 30.0


class ReplySettlement:
    def __init__(
        self,
        limit: int = MAX_TURNS,
        *,
        speech_feed: bool = False,
        clock=monotonic,
        activity_epoch=None,
        speech_owner=None,
    ):
        self._limit = limit
        self._events: OrderedDict[str, asyncio.Event] = OrderedDict()
        self._waiting: set[str] = set()  # replied or superseded, chain running
        self._closed = False
        self._speech_feed = speech_feed
        self._clock = clock
        self._latest_user: str | None = None
        self._latest_epoch: int | None = None
        self._turn_epochs: dict[str, int] = {}
        self._epoch_turns: dict[int, str] = {}
        self._speech_epoch = None
        # Native speech handles own their chain through their own completion.
        self._speech_owner = speech_owner or (lambda: None)
        self._chain_serial = 0
        self._speech_handles = {}
        self._provider_input = None
        # A reply can start before the first transcript of a wake exists.
        # Missing request identity is not the absence of an active chain.
        self._chain_active = False
        self._chain_request: str | None = None
        self._chain_tool = False
        self._open = 0
        self._last_activity = 0.0
        # The user activity the chain answers (conversation epoch when its
        # first generation started): an accepted turn of that same activity is
        # the chain's request even if a tool already ran (tools can run before
        # the transcript is accepted).
        self._activity_epoch = activity_epoch or (lambda: None)
        self._chain_epoch = None
        self._chain_pre_turn = False
        # An explicit tool can be rejected before its canonical transcript
        # arrives. The learning exclusion still belongs to that activity,
        # even if its reply has already ended or its chain has expired.
        self._pending_claims: OrderedDict[int, object] = OrderedDict()
        self._expiry = None

    # --- conversation ------------------------------------------------------

    def observe(self, turn) -> None:
        self._expire()
        if turn.role is ConversationRole.USER:
            self._latest_user = turn.turn_id
            self._latest_epoch = getattr(turn, "user_activity_epoch", None)
            if self._latest_epoch is not None:
                self._turn_epochs[turn.turn_id] = self._latest_epoch
                self._epoch_turns[self._latest_epoch] = turn.turn_id
                while len(self._turn_epochs) > self._limit:
                    old_turn = next(iter(self._turn_epochs))
                    old_epoch = self._turn_epochs.pop(old_turn)
                    if self._epoch_turns.get(old_epoch) == old_turn:
                        self._epoch_turns.pop(old_epoch, None)
            self._accept_provider_request(turn)
            pending = [t for t, e in self._events.items() if not e.is_set()]
            if self._chain_active:
                self._waiting.update(pending)
                epoch = getattr(turn, "user_activity_epoch", None)
                if self._chain_pre_turn and (
                    # Once: only while the request is still the turn from
                    # before the chain started (a second final transcript of
                    # the same speech never takes the binding over).
                    (self._chain_epoch is not None and epoch == self._chain_epoch)
                    or (self._chain_epoch is None and not self._chain_tool)
                ):
                    self._chain_request = turn.turn_id
                    self._chain_pre_turn = False
            else:
                self._settle(pending)
            event = asyncio.Event()
            if self._closed:
                event.set()
            self._events[turn.turn_id] = event
            while len(self._events) > self._limit:
                turn_id, old = self._events.popitem(last=False)
                old.set()
                self._waiting.discard(turn_id)
            claim = self._pending_claims.pop(self._latest_epoch, None)
            if claim is not None:
                # This observer runs before automatic learning's observer.
                # Claim only the first canonical turn of the exact activity;
                # subsequent final transcripts never inherit the callback.
                claim(turn.turn_id)
        elif turn.role is ConversationRole.ASSISTANT:
            pending = [t for t, e in self._events.items() if not e.is_set()]
            if self._chain_active:
                self._waiting.update(pending)
            else:
                self._settle(pending)

    # --- reply chain (speech handles and tools) ---------------------------

    def speech_started(self, *, handle=None, provider_input_id=None) -> None:
        if not self._speech_feed or self._closed:
            return
        self._expire()
        if not self._chain_active:
            self._start_chain()
            self._chain_tool = False
        try:
            self._speech_epoch = self._activity_epoch()
        except Exception:  # noqa: BLE001 - no epoch: per-generation binding off
            self._speech_epoch = None
        self._open += 1
        if handle is not None:
            self._speech_handles[id(handle)] = (handle, self._chain_serial)
            if (
                provider_input_id
                and self._chain_epoch is not None
                and self._speech_epoch is not None
                and self._speech_epoch > self._chain_epoch
            ):
                # Generation creation alone proves nothing about its input.
                self._provider_input = (handle, self._speech_epoch, provider_input_id)
        self._last_activity = self._clock()

    def speech_finished(
        self, *, tool_call: bool, interrupted: bool, handle=None
    ) -> None:
        if not self._speech_feed or self._closed:
            return
        if handle is not None:
            owner = self._speech_handles.pop(id(handle), None)
            if owner is None or owner[1] != self._chain_serial:
                return  # completion from an older, retired chain
        self._open = max(0, self._open - 1)
        self._last_activity = self._clock()
        if (interrupted or not tool_call) and self._open == 0:
            self._end_chain()
        elif self._open == 0:
            self._arm_expiry()

    def _owns_current_chain(self) -> bool:
        handle = self._speech_owner()
        if handle is None:
            return True  # callers outside an SDK speech task
        owner = self._speech_handles.get(id(handle))
        return (
            owner is not None
            and owner[1] == self._chain_serial
            and self._chain_active
            and not handle.interrupted
        )

    def _accept_provider_request(self, turn) -> None:
        """A fresh native input can replace an interrupted/finished chain.

        Require its exact provider input identity, a newer current activity,
        and no unrelated live speech handle. A continuation, raw VAD onset,
        or arbitrary newer canonical turn cannot transfer authority.
        """
        candidate = self._provider_input
        if candidate is None or not self._chain_active:
            return
        handle, epoch, identity = candidate
        if (
            getattr(turn, "external_item_id", None) != identity
            or self._latest_epoch != epoch
            or self.activity_epoch() != epoch
            or self._chain_epoch is None
            or epoch <= self._chain_epoch
            or handle.interrupted
        ):
            return
        handles = [
            speech
            for speech, serial in self._speech_handles.values()
            if serial == self._chain_serial
        ]
        if len(handles) != self._open or not any(h is handle for h in handles):
            return
        if any(h is not handle and not (h.interrupted or h.done()) for h in handles):
            return
        # Retire only the previous chain. Its late completions are still
        # tagged with the old serial and cannot settle the new request.
        self._end_chain()
        self._start_chain()
        self._open = 1
        self._speech_handles[id(handle)] = (handle, self._chain_serial)

    def tool_started(self, *, existing_only=False) -> None:
        if not self._speech_feed or self._closed or not self._owns_current_chain():
            return
        self._expire()
        if not self._chain_active:
            if existing_only:
                return  # a late tool-completion event cannot start a chain
            self._start_chain()
        self._chain_tool = True
        self._last_activity = self._clock()

    def bind_request(self) -> str | None:
        """The owner turn a memory, personal-context or project tool call acts
        for: the request of the reply chain it runs in (see the module
        docstring), never simply whichever turn is latest now."""
        if not self._speech_feed:
            return self._latest_user
        if not self._owns_current_chain():
            return None
        self.tool_started()
        return self._chain_request

    def bind_current_request(self) -> str | None:
        """Fresh private tool access must act for the current accepted turn.

        A continuation retains the original chain identity, not an
        interloper. A chain waiting for its first transcript has no readable
        request yet. This does not revoke an already-issued read or certify
        speaker identity; existing authorization/currentness checks still run.
        """
        if self._closed:
            return None
        request = self.bind_request()
        if request is None or request != self._latest_user:
            return None
        if (
            self._speech_feed
            and self._chain_epoch is not None
            and (self._chain_pre_turn or self.activity_epoch() != self._chain_epoch)
        ):
            return None
        return request

    def latest_user(self) -> str | None:
        return self._latest_user

    def claim_request(self, callback) -> str | None:
        """Exclude the originating explicit request from automatic learning.

        Invoke ``callback(turn_id)`` now if the request is canonical. Otherwise
        retain one exclusion callback for its activity until the first matching
        transcript arrives, independently of reply lifetime. This grants no
        mutation authority: callers must reject while the result is None.
        A missing activity identity cannot safely exclude a later utterance.
        """
        if not callable(callback):
            raise TypeError("request claim callback must be callable")
        if self._closed or not self._owns_current_chain():
            return None
        if not self._speech_feed:
            request = self._latest_user
            if request is not None:
                callback(request)
            return request
        self.tool_started()
        if self._chain_request is not None and not (
            self._chain_pre_turn and self._chain_epoch is not None
        ):
            callback(self._chain_request)
            return self._chain_request
        if self._chain_epoch is not None:
            # Repeated calls before the transcript share one exclusion sink.
            self._pending_claims.setdefault(self._chain_epoch, callback)
            while len(self._pending_claims) > self._limit:
                self._pending_claims.popitem(last=False)
        return None

    def activity_epoch(self):
        """The conversation's user activity epoch now."""
        try:
            return self._activity_epoch()
        except Exception:  # noqa: BLE001
            return None

    def speech_epoch(self):
        """The user activity epoch when the latest generation started."""
        return self._speech_epoch

    def current_request(self, speech_epoch=None) -> str | None:
        """The owner turn the generation that started at ``speech_epoch`` (user
        activity epoch at its start) answers, or None while that activity's
        transcript has not been accepted yet.

        A generation that starts after newer user activity than its chain's
        request (someone spoke after the request: a barge-in, an interloper
        before a tool follow-up) answers that newer activity, never the
        earlier, possibly verified, request."""
        if not self._speech_feed:
            return self._latest_user
        epoch = speech_epoch if speech_epoch is not None else self._speech_epoch
        request = self._chain_request or self._latest_user
        if epoch is None:
            return request
        # Output follows the latest accepted transcript of this exact activity,
        # whereas mutations retain the chain's original request. A later
        # transcript/epoch cannot authorize output for an untranscribed one.
        return self._epoch_turns.get(epoch)

    def newer_turn(self, epoch, skip=None) -> tuple[int, str] | None:
        """(epoch, turn_id) of the newest accepted user turn of an activity
        later than ``epoch``, passing over turns ``skip(turn_id)`` rejects (the
        assistant's own echoed words)."""
        if epoch is None:
            return None
        newest = None
        for turn_id, turn_epoch in self._turn_epochs.items():
            if turn_epoch is None or turn_epoch <= epoch:
                continue
            if newest is not None and turn_epoch < newest[0]:
                continue
            if skip is not None and skip(turn_id):
                continue
            newest = (turn_epoch, turn_id)
        return newest

    def _start_chain(self) -> None:
        self._chain_serial += 1
        self._chain_active = True
        self._chain_request = self._latest_user
        try:
            self._chain_epoch = self._activity_epoch()
        except Exception:  # noqa: BLE001 - no epoch: rebinding by epoch off
            self._chain_epoch = None
        self._chain_pre_turn = (
            self._chain_epoch is None or self._chain_epoch not in self._epoch_turns
        )

    def _end_chain(self) -> None:
        settled = set(self._waiting)
        if self._chain_request is not None:
            settled.add(self._chain_request)
        # A newer request still needs its own reply. An assistant transcript
        # from this chain may have added it to _waiting in the meantime.
        if self._latest_user != self._chain_request:
            settled.discard(self._latest_user)
            self._waiting.discard(self._latest_user)
        self._provider_input = None
        self._chain_active = False
        self._chain_request = None
        self._chain_tool = False
        self._chain_epoch = None
        self._chain_pre_turn = False
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        self._settle(settled)

    def _arm_expiry(self) -> None:
        """A tool step with no follow-up generation (a stopped response, a
        follow-up that never came) ends the chain after CHAIN_IDLE_SECONDS
        even if nothing else happens."""
        if self._expiry is not None:
            self._expiry.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._expiry = loop.call_later(CHAIN_IDLE_SECONDS + 0.1, self._expire)

    def _expire(self) -> None:
        if (
            self._chain_active
            and self._open == 0
            and self._clock() - self._last_activity > CHAIN_IDLE_SECONDS
        ):
            self._end_chain()

    # --- settlement ----------------------------------------------------------

    def _settle(self, turn_ids) -> None:
        for turn_id in tuple(turn_ids):
            event = self._events.get(turn_id)
            if event is not None:
                event.set()
            self._waiting.discard(turn_id)

    def close(self) -> None:
        self._closed = True
        self._pending_claims.clear()
        self._speech_handles.clear()
        self._provider_input = None
        self._chain_active = False
        self._chain_request = None
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        self._settle(tuple(self._events))

    async def wait(self, turn_id: str, timeout: float) -> bool:
        event = self._events.get(turn_id)
        if event is None or timeout <= 0:
            return False
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except TimeoutError:
            return False
        return True
