"""Bind governed voice invocations to the SDK response that originated them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jarvis.conversation import ConversationSession, ResponseRequest


@dataclass(frozen=True, slots=True)
class VoiceInvocation:
    conversation: ConversationSession
    request: ResponseRequest
    speech_handle: Any

    @property
    def activity_epoch(self) -> int:
        return self.request.activity_epoch

    def is_current(self) -> bool:
        return (
            not self.speech_handle.interrupted
            and self.conversation.response_request_current(self.request)
        )


def bind_invocation(
    context, conversation: ConversationSession
) -> VoiceInvocation | None:
    """Unknown, interrupted or superseded handles grant no tool authority."""
    handle = getattr(context, "speech_handle", None)
    speech_id = getattr(handle, "id", None)
    if not isinstance(speech_id, str):
        return None
    request = conversation.response_request(speech_id)
    if request is None:
        return None
    invocation = VoiceInvocation(conversation, request, handle)
    return invocation if invocation.is_current() else None


UNVERIFIED_REQUEST_GUIDANCE = (
    "Nothing was run. A newer request arrived while an earlier automatic "
    "follow-up could still be delivered, and the provider gives no way to tell "
    "them apart, so tool use is paused for the rest of this conversation. Say "
    "briefly that you could not confirm which request this was and ask the user "
    "to wake JARVIS again and repeat it."
)


def unbound_invocation_result(conversation: ConversationSession) -> dict[str, object]:
    """Model-facing result for a tool call that holds no request authority."""
    if conversation.contested:
        return {
            "ok": False,
            "status": "request_unverified",
            "execution_outcome": "not_started",
            "reason": "response ownership could not be verified",
            "guidance": UNVERIFIED_REQUEST_GUIDANCE,
        }
    return {
        "ok": False,
        "status": "superseded",
        "execution_outcome": "not_started",
        "reason": "unbound or superseded response",
    }
