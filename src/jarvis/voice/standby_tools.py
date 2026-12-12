from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable

from livekit.agents import RunContext, function_tool

from jarvis.conversation import ConversationRole, ConversationSession

StandbyRequestHandler = Callable[[], bool]

# Lifecycle grounding (12 Dec 2026: the accepted transcript "Okay. Andhra Bank"
# ended the conversation). Standby only proceeds when the owner's own accepted
# words contain a closing intent; otherwise JARVIS asks once and a short
# affirmative answer to that question confirms it. These are the words of ONE
# lifecycle action, not a Hands command grammar.
_CLOSING = frozenset(
    {
        "bye",
        "goodbye",
        "good bye",
        "goodnight",
        "good night",
        "sleep",
        "standby",
        "stand by",
        "rest",
        "that's all",
        "thats all",
        "that is all",
        "thanks",
        "thank you",
        "done",
        "dismissed",
        "so jao",
        "soja",
        "sojao",
        "so ja",
        "band ho jao",
        "chup ho jao",
        "baad mein",
        "bas itna hi",
        "bas",
        "alvida",
        "बाय",
        "अलविदा",
        "सो जाओ",
        "बस",
        "धन्यवाद",
        "शुक्रिया",
        "shukriya",
        "dhanyavad",
    }
)
_AFFIRMATIVE = frozenset(
    {
        "yes",
        "yeah",
        "yep",
        "sure",
        "ok",
        "okay",
        "please do",
        "go ahead",
        "haan",
        "han",
        "ha",
        "ji",
        "ji haan",
        "theek hai",
        "thik hai",
        "हाँ",
        "हां",
        "जी",
        "जी हाँ",
        "ठीक है",
    }
)
_CONFIRM_WINDOW_S = 30.0


def _words(text: str) -> str:
    # Letters, digits and combining marks (Devanagari vowel signs) stay.
    cleaned = "".join(
        character
        if unicodedata.category(character)[0] in "LNM" or character in " '"
        else " "
        for character in str(text).casefold()
    )
    return f" {' '.join(cleaned.split())} "


def _has_any(text: str, phrases: frozenset[str]) -> bool:
    padded = _words(text)
    return any(f" {phrase} " in padded for phrase in phrases)


class StandbyAgentTools:
    """Expose conversational standby without granting lifecycle ownership to the LLM."""

    def __init__(
        self,
        request_standby: StandbyRequestHandler,
        conversation: ConversationSession | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._request_standby = request_standby
        self._conversation = conversation
        self._clock = clock
        self._confirmation_asked_at: float | None = None

    @property
    def tools(self) -> list:
        return [self.enter_standby]

    def _latest_user_text(self) -> str:
        if self._conversation is None:
            return ""
        for turn in reversed(self._conversation.turns):
            if turn.role is ConversationRole.USER:
                return turn.text
        return ""

    def _grounded(self) -> bool:
        if self._conversation is None:  # legacy callers without a conversation
            return True
        latest = self._latest_user_text()
        if not latest:
            return False
        if _has_any(latest, _CLOSING):
            return True
        asked = self._confirmation_asked_at
        return (
            asked is not None
            and self._clock() - asked <= _CONFIRM_WINDOW_S
            and _has_any(latest, _AFFIRMATIVE)
        )

    @function_tool()
    async def enter_standby(self, context: RunContext) -> str:
        """Return JARVIS to wake-word standby when the conversation is clearly over.

        Use this only when the user clearly means they are finished talking to JARVIS
        for now and want JARVIS itself to stand by, go back to sleep, end the current
        JARVIS conversation, or wait for the next wake word while remaining running.

        Never use this for sleeping, restarting, shutting down, locking, or signing
        out of the Windows PC/computer. Those are computer power/session operations.
        Do not use this merely because the user says they are sleepy, discusses sleep,
        quotes a standby phrase, negates it, or otherwise mentions sleep ambiguously.
        If the user's words were unclear, the result may ask you to confirm first.
        """
        del context
        if not self._grounded():
            self._confirmation_asked_at = self._clock()
            return (
                "Standby was NOT started: the user's latest words do not clearly say "
                "they are done. Ask one very short question such as 'Shall I stand "
                "by?' and call this tool again only if they confirm."
            )
        self._confirmation_asked_at = None
        accepted = self._request_standby()
        if not accepted:
            return (
                "Standby transition is already in progress. Do not add another spoken "
                "acknowledgement."
            )
        return (
            "Standby transition accepted. Give exactly one brief, natural acknowledgement "
            "of at most three words in your established JARVIS voice and style, then "
            "say nothing else. Do not resume the interrupted answer. Vary the "
            "wording naturally; do not mention tools, transitions, policies, or internal "
            "state."
        )
