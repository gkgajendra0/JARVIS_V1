"""Bounded transport receipts for context tools, not permission or model use.

A receipt is created only after the SDK's actual wire send returns, on the
same connection. Queue insertion, a prepared tool result, a generation event
and an audio frame are deliberately not interchangeable with that receipt.
Keep only metadata and digests, not the owner's evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import OrderedDict
from dataclasses import dataclass
from functools import wraps
from weakref import ref

LOGGER = logging.getLogger(__name__)
MAX_RECEIPTS = 64
MAX_ADMISSION_IDS = 1024
CONTEXT_TOOLS = frozenset(
    {
        "read_personal_context_for_question",
        "read_personal_context",
        "personal_context_catalog",
        "prepare_project_turn",
        "search_project_history",
        "resume_conversation_topic",
        "prepare_conversation_topic",
    }
)


def _encoded(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


@dataclass(frozen=True)
class ContextWireReceipt:
    call_id: str
    tool: str
    payload_sha256: str
    wire_sha256: str
    wire_bytes: int
    stage: str = "wire_send_returned"


def capture_context_responses(responses) -> tuple[ContextWireReceipt, ...]:
    """Snapshot exact serialized output before the send can yield.

    LiveKit wraps a tool's JSON result in {"output": "<JSON>"}; other
    supported adapters may already supply the object. Do not infer a
    successful context result from an error, unknown tool or invalid JSON.
    """
    receipts = []
    for response in responses or ():
        try:
            name, call_id = response.name, response.id
            envelope = response.response
            if (
                name not in CONTEXT_TOOLS
                or not isinstance(call_id, str)
                or not call_id
                or not isinstance(envelope, dict)
                or "error" in envelope
                or "output" not in envelope
            ):
                continue
            payload = envelope["output"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict):
                continue
            wire = _encoded(envelope)
            receipts.append(
                ContextWireReceipt(
                    call_id,
                    name,
                    hashlib.sha256(_encoded(payload)).hexdigest(),
                    hashlib.sha256(wire).hexdigest(),
                    len(wire),
                )
            )
        except (AttributeError, TypeError, ValueError, RecursionError):
            # Observability must not change the SDK send's result or failure.
            continue
    return tuple(receipts)


def _context_send_signature(responses):
    """Exact ordered context envelopes, with unique provider call identities."""
    signature = []
    seen = set()
    try:
        for response in responses or ():
            tool = getattr(response, "name", None)
            if tool not in CONTEXT_TOOLS:
                continue
            call_id = response.id
            if not isinstance(call_id, str) or not call_id or call_id in seen:
                return None
            seen.add(call_id)
            digest = hashlib.sha256(_encoded(response.response)).hexdigest()
            signature.append((call_id, tool, digest))
    except (AttributeError, TypeError, ValueError, RecursionError):
        return None
    return tuple(signature)


class ContextWireReceipts:
    """Bounded connection-local receipts and dispatch fences for existing authority."""

    def __init__(self):
        self._connection = None
        self._receipts: OrderedDict[str, ContextWireReceipt | None] = OrderedDict()
        self._changed = asyncio.Event()
        self._content: OrderedDict[str, str | None] = OrderedDict()
        self.content_supported = False
        self._admissions = {}
        self._admission_ids = set()
        self._admission_required = False
        self._content_admissions = {}
        self._content_admission_ids = set()
        self._content_admission_required = False

    def _notify(self):
        self._changed.set()
        self._changed = asyncio.Event()

    def begin(self):
        self._connection = object()
        self._receipts.clear()
        self._content.clear()
        self._admissions.clear()
        self._admission_ids.clear()
        self._content_admissions.clear()
        self._content_admission_ids.clear()
        self.content_supported = False
        self._notify()
        return self._connection

    def end(self, connection):
        if connection is self._connection:
            self._connection = None
            self._receipts.clear()
            self._content.clear()
            self._admissions.clear()
            self._admission_ids.clear()
            self._content_admissions.clear()
            self._content_admission_ids.clear()
            self.content_supported = False
            self._notify()

    def record(self, connection, receipts):
        if connection is None or connection is not self._connection:
            return
        for receipt in receipts:
            call_id = receipt.call_id
            if call_id in self._receipts:
                if self._receipts[call_id] != receipt:
                    # Conflicting reuse cannot attest either result.
                    self._receipts[call_id] = None
            else:
                self._receipts[call_id] = receipt
            self._receipts.move_to_end(call_id)
            while len(self._receipts) > MAX_RECEIPTS:
                self._receipts.popitem(last=False)
        self._notify()

    def require_admission(self):
        # Sticky across socket replacement. An old queued result may not use
        # a fresh empty receipt index as permission.
        self._admission_required = True

    def admit_prepared(self, receipt, current, *, still_current):
        if (
            receipt.book is not self
            or receipt.connection is None
            or receipt.connection is not self._connection
            or receipt.call_id in self._admission_ids
            or len(self._admission_ids) >= MAX_ADMISSION_IDS
            or len(self._admissions) >= MAX_RECEIPTS
        ):
            return False
        self.require_admission()
        self._admission_ids.add(receipt.call_id)
        self._admissions[receipt.call_id] = (receipt, current, still_current)
        return True

    async def authorize_send(self, connection, responses):
        """Recheck prepared context immediately before the actual wire send.

        Direct synthetic transports that never register an authority retain
        their observation-only contract. Once enabled, every non-empty
        context result needs admission, except a minimal no-data refusal.
        A failed or stale check aborts this send rather than widening access.
        """
        if not self._admission_required:
            return True
        if connection is None or connection is not self._connection:
            return False
        signature = _context_send_signature(responses)
        if signature is None:
            return False
        checked = {}
        refusals = set()
        for response in tuple(responses or ()):
            if getattr(response, "name", None) not in CONTEXT_TOOLS:
                continue
            envelope = getattr(response, "response", None)
            if not isinstance(envelope, dict):
                return False
            call_id = getattr(response, "id", None)
            admission = self._admissions.get(call_id)
            if admission is None:
                if call_id in self._admission_ids:
                    return False
                # Only a data-free failure can travel without an admission.
                # Never treat a no_match carrying counts/metadata as empty.
                try:
                    payload = envelope.get("output")
                    if isinstance(payload, str):
                        payload = json.loads(payload)
                except (TypeError, ValueError):
                    return False
                if (
                    not isinstance(payload, dict)
                    or payload.get("status")
                    not in {
                        "denied",
                        "unavailable",
                        "invalid_selection",
                        "invalid_page_token",
                        "no_match",
                    }
                    or set(payload)
                    - {"status", "reason", "facts", "history", "message", "guidance"}
                    or payload.get("facts")
                    or payload.get("history")
                ):
                    return False
                refusals.add(call_id)
                continue
            expected, current, still_current = admission
            observed = capture_context_responses((response,))
            if (
                len(observed) != 1
                or expected.tool != observed[0].tool
                or expected.digest != observed[0].payload_sha256
                or expected.connection is not connection
                or not still_current()
                or not await current()
                or not still_current()
                or self._connection is not connection
                or self._admissions.get(call_id) is not admission
            ):
                return False
            checked[call_id] = admission
        # Recheck after every asynchronous authority check; an admission
        # revoked while another packet was validated cannot be consumed.
        if (
            self._connection is not connection
            or any(
                self._admissions.get(call_id) is not admission or not admission[2]()
                for call_id, admission in checked.items()
            )
            or refusals & self._admission_ids
            or len(self._admission_ids) + len(refusals) > MAX_ADMISSION_IDS
            or _context_send_signature(responses) != signature
        ):
            return False
        # Never evict a consumed identity to make room: that would allow
        # replay on the same connection. Exhaustion requires a new wake.
        self._admission_ids.update(refusals)
        for call_id in checked:
            self._admissions.pop(call_id)
        return True

    def admit_content(self, receipt, current, *, still_current):
        """Bind one exact application message group before SDK enqueue."""
        self._content_admission_required = True
        ids = tuple(sorted(receipt.ids))
        if (
            receipt.book is not self
            or receipt.connection is None
            or receipt.connection is not self._connection
            or not ids
            or len(set(ids)) != len(ids)
            or set(ids) & self._content_admission_ids
            or len(self._content_admission_ids) + len(ids) > MAX_ADMISSION_IDS
            or len(self._content_admissions) >= MAX_RECEIPTS
            or not still_current()
        ):
            return False
        self._content_admission_ids.update(ids)
        self._content_admissions[ids] = (current, still_current)
        return True

    async def authorize_content(self, connection, ids):
        if not self._content_admission_required:
            return True
        if connection is None or connection is not self._connection:
            return False
        if not ids:
            return True  # ordinary non-project native content
        key = tuple(sorted(ids))
        admission = self._content_admissions.get(key)
        if admission is None:
            return False
        current, still_current = admission
        if (
            not still_current()
            or not await current()
            or not still_current()
            or connection is not self._connection
            or self._content_admissions.get(key) is not admission
        ):
            return False
        del self._content_admissions[key]
        return True

    def record_content(self, connection, ids, digest):
        if connection is None or connection is not self._connection:
            return
        for item_id in ids:
            if item_id in self._content and self._content[item_id] != digest:
                self._content[item_id] = None
            else:
                self._content[item_id] = digest
            self._content.move_to_end(item_id)
            while len(self._content) > MAX_RECEIPTS:
                self._content.popitem(last=False)
        self._notify()

    def content_matches(self, ids):
        return bool(
            self._connection is not None
            and ids
            and all(self._content.get(item_id) for item_id in ids)
        )

    @property
    def connection(self):
        return self._connection

    def matches_digest(self, call_id, tool, digest) -> bool:
        receipt = self._receipts.get(call_id)
        return bool(
            self._connection is not None
            and receipt is not None
            and receipt.tool == tool
            and receipt.payload_sha256 == digest
        )

    def matches(self, call_id, tool, payload) -> bool:
        try:
            digest = hashlib.sha256(_encoded(payload)).hexdigest()
        except (TypeError, ValueError, RecursionError):
            return False
        return self.matches_digest(call_id, tool, digest)

    def snapshot(self):
        return tuple(r for r in self._receipts.values() if r is not None)


def context_wire_book(agent_session):
    """Locate the current guarded or native transport's receipt index."""
    try:
        transport = agent_session.current_agent.realtime_llm_session
    except (AttributeError, RuntimeError):
        return None
    for _ in range(5):
        book = getattr(transport, "_jarvis_context_receipts", None)
        if isinstance(book, ContextWireReceipts):
            return book
        transport = getattr(transport, "inner", None)
        if transport is None:
            break
    return None


@dataclass(frozen=True)
class PreparedContextWire:
    """Exact SDK tool call and result, bound to its connection at preparation."""

    book: ContextWireReceipts
    connection: object
    call_id: str
    tool: str
    digest: str

    def confirmed(self, agent_session) -> bool:
        return (
            self.connection is not None
            and self.book is context_wire_book(agent_session)
            and self.book.connection is self.connection
            and self.book.matches_digest(self.call_id, self.tool, self.digest)
        )


@dataclass(frozen=True)
class PreparedContextMessages:
    book: ContextWireReceipts
    connection: object
    ids: tuple[str, ...]

    def confirmed(self, agent_session) -> bool:
        return (
            self.connection is not None
            and self.book is context_wire_book(agent_session)
            and self.book.connection is self.connection
            and self.book.content_matches(self.ids)
        )


def _project_item_ids(event):
    return tuple(
        sorted(
            item_id
            for item_id in getattr(event, "item_ids", ())
            if item_id.startswith(
                (
                    "jarvis:project-context:",
                    "jarvis:project-context-ack:",
                    "jarvis:project-request:",
                )
            )
        )
    )


def _content_digest(turns, turn_complete):
    return hashlib.sha256(
        _encoded(
            {
                "turns": [turn.model_dump(mode="json") for turn in turns],
                "turn_complete": turn_complete,
            }
        )
    ).hexdigest()


def current_context_call_id(tool):
    from livekit.agents.voice.agent import _get_activity_task_info

    task = asyncio.current_task()
    info = _get_activity_task_info(task) if task is not None else None
    call = getattr(info, "function_call", None)
    if call is None or call.name != tool:
        return None
    return call.call_id or None


async def wait_for_context_wire(
    agent_session, receipts, *, timeout=0.5, require_all=True
):
    """Bound a send/receive scheduling race; never infer delivery on timeout.

    The receipt set belongs to one exact transport. A close, reconnect or
    conflicting result must not let an earlier connection certify this one.
    """
    if not receipts:
        return True
    book = receipts[0].book
    connection = receipts[0].connection
    try:
        async with asyncio.timeout(timeout):
            while (
                book is context_wire_book(agent_session)
                and connection is not None
                and book.connection is connection
                and all(
                    receipt.book is book and receipt.connection is connection
                    for receipt in receipts
                )
            ):
                satisfied = all if require_all else any
                if satisfied(receipt.confirmed(agent_session) for receipt in receipts):
                    return True
                changed = book._changed
                await changed.wait()
    except TimeoutError:
        pass
    return False


def bind_prepared_context(agent_session, tool, payload):
    """Bind a result to the pinned SDK task, never to the latest speech event.

    Non-SDK callers (controlled text/direct test harnesses) and unsupported
    transports have no wire proof; they retain their existing separate contract.
    """
    call_id = current_context_call_id(tool)
    book = context_wire_book(agent_session)
    if book is None or call_id is None:
        return None
    return PreparedContextWire(
        book,
        book.connection,
        call_id,
        tool,
        hashlib.sha256(_encoded(payload)).hexdigest(),
    )


def enable_native_context_receipts(model):
    """Observe the pinned LiveKit Google adapter's actual tool-response send.

    The native sender owns the queue, connection, error handling and retry.
    Wrap only its existing wire method for that sender's lifetime. A failure
    to attach is unsupported observation, never a fabricated receipt. No
    private SDK sender is copied, and no response is sent twice.
    """
    original = getattr(model, "session", None)
    if not callable(original) or getattr(original, "_jarvis_context_receipts", False):
        return model

    @wraps(original)
    def session(*args, **kwargs):
        native = original(*args, **kwargs)
        sender = getattr(native, "_send_task", None)
        if not callable(sender):
            return native
        book = ContextWireReceipts()
        native._jarvis_context_receipts = book
        queue = getattr(native, "_send_client_event", None)
        # Weak event identity preserves the SDK's actual item IDs without
        # retaining another copy of the owner's injected text.
        queued = OrderedDict()

        if callable(queue):

            def observe_queue(event):
                ids = _project_item_ids(event)
                turns = getattr(event, "turns", None)
                if turns is not None and book.content_supported:
                    try:
                        if len(queued) >= MAX_RECEIPTS:
                            raise PermissionError(
                                "Native content queue observation full"
                            )
                        queued[id(turns)] = (
                            ref(event),
                            book.connection,
                            ids,
                            _content_digest(
                                turns, getattr(event, "turn_complete", True)
                            ),
                        )
                    except (TypeError, ValueError, AttributeError):
                        if ids and book._content_admission_required:
                            raise PermissionError(
                                "Native project content cannot be bound"
                            ) from None
                return queue(event)

            native._send_client_event = observe_queue

        async def send_task(wire):
            connection = book.begin()
            queued.clear()
            send_tool = getattr(wire, "send_tool_response", None)
            if not callable(send_tool):
                book.end(connection)
                return await sender(wire)

            async def observed_send(*args, **kwargs):
                responses = kwargs.get("function_responses")
                if responses is None and args:
                    responses = args[0]
                receipts = capture_context_responses(responses)
                if not await book.authorize_send(connection, responses):
                    raise PermissionError("Context result no longer authorized")
                if (
                    getattr(native, "_active_session", None) is not wire
                    or native._session_should_close.is_set()
                ):
                    raise PermissionError("Context transport no longer current")
                result = await send_tool(*args, **kwargs)
                if (
                    getattr(native, "_active_session", None) is wire
                    and not native._session_should_close.is_set()
                ):
                    book.record(connection, receipts)
                return result

            send_content = getattr(wire, "send_client_content", None)

            async def observed_content(*args, **kwargs):
                turns = kwargs.get("turns")
                candidate = queued.pop(id(turns), None)
                digest = None
                valid = False
                if candidate is not None:
                    event = candidate[0]()
                    if (
                        event is not None
                        and event.turns is turns
                        and candidate[1] is connection
                    ):
                        try:
                            digest = _content_digest(
                                turns, kwargs.get("turn_complete", True)
                            )
                            valid = digest == candidate[3]
                        except (AttributeError, TypeError, ValueError):
                            pass
                if book._content_admission_required and (
                    not valid
                    or not await book.authorize_content(connection, candidate[2])
                    or _content_digest(turns, kwargs.get("turn_complete", True))
                    != digest
                    or getattr(native, "_active_session", None) is not wire
                    or native._session_should_close.is_set()
                ):
                    raise PermissionError("Project content no longer authorized")
                result = await send_content(*args, **kwargs)
                if (
                    valid
                    and getattr(native, "_active_session", None) is wire
                    and not native._session_should_close.is_set()
                ):
                    book.record_content(connection, candidate[2], digest)
                return result

            try:
                wire.send_tool_response = observed_send
            except (AttributeError, TypeError):
                book.end(connection)
                LOGGER.warning("Native context wire observation unavailable")
                return await sender(wire)
            # Non-mutable Gemini variants and the controlled adapter cannot
            # certify chat-context injection through this native sender.
            mutable = getattr(
                getattr(getattr(native, "_realtime_model", None), "capabilities", None),
                "mutable_chat_context",
                False,
            )
            if callable(queue) and callable(send_content) and mutable:
                try:
                    wire.send_client_content = observed_content
                    book.content_supported = True
                except (AttributeError, TypeError):
                    LOGGER.warning("Native project content observation unavailable")
            try:
                return await sender(wire)
            finally:
                book.end(connection)
                queued.clear()
                if send_content is not None:
                    try:
                        if wire.send_client_content is observed_content:
                            wire.send_client_content = send_content
                    except (AttributeError, TypeError):
                        LOGGER.warning("Native content observer could not detach")
                try:
                    if wire.send_tool_response is observed_send:
                        wire.send_tool_response = send_tool
                except (AttributeError, TypeError):
                    LOGGER.warning("Native context wire observer could not detach")

        native._send_task = send_task
        return native

    session._jarvis_context_receipts = True
    model.session = session
    return model
