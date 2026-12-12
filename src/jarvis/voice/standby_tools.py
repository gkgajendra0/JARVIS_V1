from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from livekit.agents import RunContext, function_tool

from jarvis.conversation import ConversationRole, ConversationSession

StandbyRequestHandler = Callable[[], bool]

# Lifecycle grounding (12 Dec 2026: the accepted transcript "Okay. Andhra Bank"
# ended the conversation; 13 Dec review: "Don't stand by" / "What does standby
# mean?" matched closing KEYWORDS). Standby proceeds only when the owner's whole
# latest utterance IS a closing expression - after removing greetings, the
# assistant's name and politeness - with no negation and no question. Anything
# else makes JARVIS ask once; only a direct, whole-utterance affirmative given as
# the very next owner turn after that question, in the same conversation and
# within the window, confirms it. These are the words of ONE lifecycle action,
# not a Hands command grammar.
_CLOSING_CORE = frozenset(
    {
        "bye",
        "bye bye",
        "goodbye",
        "good bye",
        "goodnight",
        "good night",
        "that's all",
        "thats all",
        "that is all",
        "that will be all",
        "that's it",
        "thats it",
        "i'm done",
        "im done",
        "we're done",
        "done",
        "stand by",
        "standby",
        "go to standby",
        "go on standby",
        "go to sleep",
        "sleep",
        "you can sleep",
        "rest",
        "dismissed",
        "see you",
        "see you later",
        "so jao",
        "soja",
        "sojao",
        "so ja",
        "ab so jao",
        "alvida",
        "bas",
        "bas itna hi",
        "itna hi",
        "baad mein baat karte hain",
        "बाय",
        "अलविदा",
        "सो जाओ",
        "बस",
        "बस इतना ही",
        "इतना ही",
    }
)
# Removed from either end before the closing/affirmative test.
_POLITE = frozenset(
    {
        "thanks",
        "thank you",
        "thank you so much",
        "thanks a lot",
        "shukriya",
        "dhanyavad",
        "dhanyawad",
        "धन्यवाद",
        "शुक्रिया",
        "for now",
        "abhi ke liye",
        "ok",
        "okay",
        "alright",
        "achha",
        "acha",
        "accha",
        "अच्छा",
        "theek hai",
        "thik hai",
        "ठीक है",
        "please",
        "ji",
        "जी",
        "jarvis",
        "जार्विस",
        "जारविस",
        "hey",
        "now",
        "then",
        "so",
        "well",
    }
)
_AFFIRMATIVE_CORE = frozenset(
    {
        "yes",
        "yeah",
        "yep",
        "sure",
        "ok",
        "okay",
        "please do",
        "go ahead",
        "yes please",
        "do it",
        "haan",
        "han",
        "ha",
        "haa",
        "ji haan",
        "haan ji",
        "ji",
        "theek hai",
        "thik hai",
        "haan karo",
        "kar do",
        "हाँ",
        "हां",
        "जी",
        "जी हाँ",
        "हाँ जी",
        "ठीक है",
    }
)
_NEGATION = frozenset(
    {
        "don't",
        "dont",
        "do not",
        "not",
        "no",
        "never",
        "mat",
        "nahi",
        "nahin",
        "na",
        "मत",
        "नहीं",
        "ना",
    }
)
_CONFIRM_WINDOW_S = 30.0


def _tokens(text: str) -> list[str]:
    # Letters, digits, apostrophes and combining marks (Devanagari vowel signs).
    cleaned = "".join(
        character
        if unicodedata.category(character)[0] in "LNM" or character == "'"
        else " "
        for character in unicodedata.normalize("NFC", str(text)).casefold()
    )
    return cleaned.replace("’", "'").split()


def _remainders(tokens: list[str], phrases: frozenset[str]):
    """The utterance with politeness removed from either end, step by step."""

    longest = max(len(phrase.split()) for phrase in phrases)
    result = list(tokens)
    yield result
    changed = True
    while changed and result:
        changed = False
        for size in range(min(longest, len(result)), 0, -1):
            if " ".join(result[:size]) in phrases:
                result = result[size:]
                changed = True
                break
            if " ".join(result[-size:]) in phrases:
                result = result[:-size]
                changed = True
                break
        if changed:
            yield result


def _whole_utterance_is(text: str, core: frozenset[str]) -> bool:
    if "?" in text:
        return False
    tokens = _tokens(text)
    if not tokens or any(token in _NEGATION for token in tokens):
        return False
    for remainder in _remainders(tokens, _POLITE):
        if not remainder:
            # Only thanks/politeness ("Thanks, Jarvis"): a closing for standby,
            # not an affirmative answer.
            return core is _CLOSING_CORE
        if " ".join(remainder) in core:
            return True
    return False


def is_closing_utterance(text: str) -> bool:
    return _whole_utterance_is(text, _CLOSING_CORE)


def is_affirmative_utterance(text: str) -> bool:
    return _whole_utterance_is(text, _AFFIRMATIVE_CORE)


@dataclass(frozen=True, slots=True)
class _PendingConfirmation:
    session_id: str
    after_user_turn_id: str
    asked_at: float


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
        self._pending: _PendingConfirmation | None = None

    @property
    def tools(self) -> list:
        return [self.enter_standby]

    def _user_turns(self) -> list:
        if self._conversation is None:
            return []
        return [t for t in self._conversation.turns if t.role is ConversationRole.USER]

    def _confirmed(self) -> bool:
        """The latest owner turn directly answers THIS conversation's pending
        standby question: it is the first owner turn after the one that raised
        it, JARVIS spoke in between (the question), it is a whole affirmative,
        and the window has not expired. Single use."""

        pending = self._pending
        conversation = self._conversation
        if pending is None or conversation is None:
            return False
        if conversation.session_id != pending.session_id:
            return False
        if self._clock() - pending.asked_at > _CONFIRM_WINDOW_S:
            return False
        turns = list(conversation.turns)
        index = next(
            (
                i
                for i, turn in enumerate(turns)
                if turn.turn_id == pending.after_user_turn_id
            ),
            None,
        )
        if index is None:
            return False
        later = turns[index + 1 :]
        users = [t for t in later if t.role is ConversationRole.USER]
        if len(users) != 1:
            return False
        answer = users[0]
        asked = any(
            t.role is ConversationRole.ASSISTANT for t in later[: later.index(answer)]
        )
        return asked and is_affirmative_utterance(answer.text)

    def _grounded(self) -> bool:
        if self._conversation is None:  # legacy callers without a conversation
            return True
        users = self._user_turns()
        if not users:
            return False
        if is_closing_utterance(users[-1].text):
            return True
        return self._confirmed()

    def _remember_question(self) -> None:
        users = self._user_turns()
        if self._conversation is None or not users:
            self._pending = None
            return
        self._pending = _PendingConfirmation(
            session_id=self._conversation.session_id,
            after_user_turn_id=users[-1].turn_id,
            asked_at=self._clock(),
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
            self._remember_question()
            return (
                "Standby was NOT started: the user's latest words do not clearly say "
                "they are done. Ask one very short question such as 'Shall I stand "
                "by?' and call this tool again only if they confirm."
            )
        self._pending = None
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
