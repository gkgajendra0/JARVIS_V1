"""Honor provider input completion independently of response playback.

Compatibility boundary for the pinned Google LiveKit adapter. No silence or
output event certifies input: only the provider's explicit finished flag does.
The stock end-of-generation path remains the fallback for older messages.
"""

import logging
from collections import OrderedDict
from functools import wraps

from livekit.agents import llm, utils

LOGGER = logging.getLogger(__name__)


def enable_input_finality(model):
    """Install on each native Free session, including reconnect/handoff sessions."""
    original = getattr(model, "session", None)
    if not callable(original) or getattr(original, "_jarvis_input_finality", False):
        return model

    @wraps(original)
    def session(*args, **kwargs):
        native = original(*args, **kwargs)
        _attach(native)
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
        identity = generation.input_id
        finalized[identity] = generation.input_transcription
        while len(finalized) > 128:
            finalized.popitem(last=False)
        LOGGER.info(
            "Gemini input boundary | event=provider_finished input=%s", identity
        )
        session.emit(
            "input_audio_transcription_completed",
            llm.InputTranscriptionCompleted(
                item_id=identity,
                transcript=generation.input_transcription,
                is_final=True,
                turn_started_at=generation._created_timestamp,
            ),
        )

    session._handle_server_content = content
