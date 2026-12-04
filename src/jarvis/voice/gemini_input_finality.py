"""Honor provider input completion independently of response playback.

Compatibility boundary for the pinned Google LiveKit adapter. No silence or
output event certifies input. Explicit provider finality or opt-in independently
finalized, strictly matching lab transcription can complete a pending input.
The stock end-of-generation path remains the protected fallback.
"""

import logging
import unicodedata
from collections import OrderedDict
from functools import wraps

from livekit.agents import llm, utils

LOGGER = logging.getLogger(__name__)


def enable_lab_input_binding(model, book_provider, activity_epoch):
    """Restricted lab compatibility shim for the pinned Google 1.8.3 adapter.

    A generation-created notification is not independent microphone evidence.
    Suppress ONLY its synthetic speech-start, never the server's interrupt.
    Bind the native input ID before transcription events can be accepted.
    """
    # The routing-enabled Free path wraps the native model/session. Install
    # on the native model, not on GuardedGeminiRealtimeSession's public proxy.
    outer = model
    for _ in range(4):
        inner = getattr(model, "inner", None)
        if inner is None:
            break
        model = inner
    original = model.session
    if getattr(original, "_jarvis_lab_input_binding", False):
        return outer

    @wraps(original)
    def session(*args, **kwargs):
        native = original(*args, **kwargs)
        start = native._start_new_generation
        speech = native._handle_input_speech_started
        content = native._handle_server_content
        synthetic = False
        candidate = None

        def speech_started():
            if not synthetic:
                speech()

        def generation_started():
            nonlocal synthetic, candidate
            book = book_provider()
            epoch = activity_epoch()
            pending = native._pending_generation_fut
            explicit_reply = pending is not None and not pending.done()
            synthetic = book is not None
            try:
                start()
            finally:
                synthetic = False
            generation = native._current_generation
            candidate = (
                (generation, epoch, book)
                if book is not None
                and generation is not None
                and epoch
                and activity_epoch() == epoch
                and not explicit_reply
                else None
            )

        def handle_content(message):
            # A generation alone may be a tool continuation or system reply.
            # Bind only when that generation actually receives input words.
            item = message.input_transcription
            generation = native._current_generation
            if candidate is not None and item is not None and item.text:
                expected, epoch, book = candidate
                if (
                    generation is expected
                    and book_provider() is book
                    and activity_epoch() == epoch
                ):
                    book.bind_input(epoch, generation.input_id)
            return content(message)

        def certify(identity):
            book = book_provider()
            return book is not None and book.certify_consensus(identity)

        native._jarvis_lab_certify_input = certify
        native._handle_input_speech_started = speech_started
        native._start_new_generation = generation_started
        native._handle_server_content = handle_content
        return native

    session._jarvis_lab_input_binding = True
    model.session = session
    return outer


def transcript_key(text):
    """Normalize sentence punctuation, never merge words or change numbers."""
    text = unicodedata.normalize("NFC", text).casefold()
    result = []
    for index, char in enumerate(text):
        numeric_separator = char in ".,:" and (
            (index > 0 and text[index - 1].isdigit())
            or (index + 1 < len(text) and text[index + 1].isdigit())
        )
        if char in ".,!?;:।" and not numeric_separator:
            result.append(" ")
        else:
            result.append(char)
    return " ".join("".join(result).split())


def enable_input_finality(model):
    """Install on each native Free session, including reconnect/handoff sessions."""
    original = getattr(model, "session", None)
    if not callable(original) or getattr(original, "_jarvis_input_finality", False):
        return model

    @wraps(original)
    def session(*args, **kwargs):
        native = original(*args, **kwargs)
        _attach(native)
        model._jarvis_input_boundary = getattr(native, "_jarvis_input_boundary", None)
        return native

    session._jarvis_input_finality = True
    model.session = session
    return model


def _attach(session):
    original = getattr(session, "_handle_server_content", None)
    if not callable(original):
        # Alternate transports retain their own canonical finality contract.
        # Never infer a final or require stock Google internals from them.
        return
    finalized = OrderedDict()
    seen = set()

    def pending():
        generation = session._current_generation
        if (
            generation is None
            or generation._done
            or not generation.input_transcription
            or generation.input_id in finalized
        ):
            return None
        return generation, generation.input_id, generation.input_transcription

    def finish(token, transcript):
        current = pending()
        if (
            current is None
            or current[0] is not token[0]
            or current[1] != token[1]
            or current[1] in finalized
            or not transcript_key(transcript)
            or transcript_key(current[2]) != transcript_key(transcript)
            or transcript_key(token[2]) != transcript_key(transcript)
        ):
            return False
        certify = getattr(session, "_jarvis_lab_certify_input", None)
        if certify is not None and not certify(current[1]):
            return False
        emit_final(current[0], "consensus_finished")
        return True

    def emit_final(generation, event):
        identity = generation.input_id
        finalized[identity] = generation.input_transcription
        while len(finalized) > 128:
            finalized.popitem(last=False)
        LOGGER.info("Gemini input boundary | event=%s input=%s", event, identity)
        session.emit(
            "input_audio_transcription_completed",
            llm.InputTranscriptionCompleted(
                item_id=identity,
                transcript=generation.input_transcription,
                is_final=True,
                turn_started_at=generation._created_timestamp,
            ),
        )

    session._jarvis_input_boundary = (pending, finish)

    @wraps(original)
    def content(message):
        generation = session._current_generation
        item = message.input_transcription
        if generation is not None and item is not None:
            identity = generation.input_id
            if identity not in seen:
                seen.add(identity)
                if len(seen) > 128:
                    seen.clear()
                    seen.add(identity)
                LOGGER.info(
                    "Gemini input boundary | event=input_seen input=%s finished=%s",
                    identity,
                    item.finished,
                )
            previous = finalized.get(identity)
            if previous is not None and item.text:
                if item.finished is True and item.text == previous:
                    message = message.model_copy(update={"input_transcription": None})
                    item = None
                else:
                    # A tail/new utterance after explicit final must have its
                    # own canonical identity, never the prefix's owner verdict.
                    generation.input_id = utils.shortuuid("GI_")
                    generation.input_transcription = ""
                    LOGGER.warning(
                        "Gemini input boundary | event=input_after_final input=%s",
                        identity,
                    )
        original(message)
        generation = session._current_generation
        if (
            item is None
            or item.finished is not True
            or generation is None
            or generation._done
            or not generation.input_transcription
            or generation.input_id in finalized
        ):
            return
        emit_final(generation, "provider_finished")

    session._handle_server_content = content
