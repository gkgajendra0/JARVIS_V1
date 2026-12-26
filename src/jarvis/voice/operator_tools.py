"""Voice tools that hand PC goals to the background operator.

The realtime model no longer clicks step by step. It passes the owner's whole
goal to ``operator_start`` and answers at once; the operator works in the
background and speaks the result. The owner's words during the task reach the
operator through ``operator_steer`` (more instructions), ``operator_stop``, and
an answer to a question the operator asked (passed on by JARVIS itself, so it
works even when the model does not call a tool). Only the owner's canonical
transcript is ever passed on, never the model's paraphrase as if it were the
owner's words.
"""

from __future__ import annotations

import asyncio
import logging
import re

from livekit.agents import RunContext, function_tool

from jarvis.conversation import ConversationRole, ConversationSession
from jarvis.operator.lessons import lesson_store
from jarvis.operator.service import operator_service
from jarvis.voice.request_binding import bind_invocation, unbound_invocation_result

LOGGER = logging.getLogger(__name__)

_TRANSCRIPT_WAIT_SECONDS = 4.0
TOOL_NAMES = frozenset(
    {
        "operator_start",
        "operator_steer",
        "operator_stop",
        "operator_status",
        "operator_forget_name",
    }
)

OPERATOR_INSTRUCTIONS = """
Working on the computer (this takes precedence over every earlier rule about
use_computer, multi-step requests and app content): JARVIS has an operator
that does PC work in the background. For ANY request to do something on this computer that takes more
than one step or happens inside an application (open WhatsApp and message
someone, search something in Chrome, open a profile, type in Notepad, close a
tab, play a song on YouTube), call operator_start once with the whole goal in
the user's words, then say in a few words that you are on it. Do not do the
steps yourself. Single system actions (volume, brightness, open or close one
app, media keys) still go to use_computer.
While the operator works the user can keep talking to you. If they add to,
change or correct the task ("no, the other Akash", "also send hi", "use the
second profile"), call operator_steer. If they say stop or cancel the task,
call operator_stop. Stopping a game, video or app is not that: it is a new goal
for operator_start. If they ask how it is going, call operator_status.
The operator speaks its own questions and results through you. When it asked a
question (for example "Should I send ...?"), JARVIS passes the user's answer to
it itself: do not call a tool for that, just acknowledge in one word. Never
claim a task is done unless the operator said so.
If the user asks why something could not be done, call operator_status and
answer only from its summary. JARVIS itself, by its own safety rules, never
installs or uninstalls apps, pays, signs in or changes security settings; that
is not a PC setting and administrator rights would not change it. If you do not
know the reason, say so; never invent one.
The operator remembers which app the user means by a name. If the user says a
name was understood as the wrong app, or asks to forget one, call
operator_forget_name with that name.
""".strip()


_ONLY_STOP = frozenset(
    [
        "stop",
        "cancel",
        "quit",
        "end",
        "abort",
        "halt",
        "leave",
        "forget",
        "it",
        "that",
        "this",
        "there",
        "the",
        "a",
        "an",
        "task",
        "job",
        "work",
        "working",
        "doing",
        "everything",
        "all",
        "operator",
        "background",
        "jarvis",
        "please",
        "okay",
        "ok",
        "now",
        "then",
        "just",
        "yes",
        "no",
        "and",
        "so",
        "you",
        "your",
        "what",
        "whatever",
        "on",
        "to",
        "of",
        "i",
        "im",
        "want",
        "said",
        "say",
        "can",
        "could",
        "right",
        "wait",
        "enough",
        "talking",
        "speaking",
        "listening",
        "never",
        "mind",
        "रुको",
        "रुक",
        "रोको",
        "रोक",
        "दो",
        "बंद",
        "करो",
        "कर",
        "बस",
        "काम",
        "को",
        "यह",
        "ये",
        "वो",
        "सब",
        "जार्विस",
        "अभी",
        "मत",
        "ruko",
        "ruk",
        "roko",
        "rok",
        "do",
        "band",
        "karo",
        "kar",
        "bas",
        "kaam",
        "ko",
        "yeh",
        "ye",
        "wo",
        "sab",
        "abhi",
        "mat",
    ]
)


def names_something_to_stop(words: str) -> bool:
    """Whether the owner named a thing to stop, not just "stop it"."""

    from jarvis.voice.hands_canonical_commands import sounds_like_wake_name

    said = re.findall(r"[^\W\d_][\w\u0900-\u097f]*", words.casefold().replace("'", ""))
    return any(
        word not in _ONLY_STOP and not sounds_like_wake_name(word) for word in said
    )


class OperatorAgentTools:
    def __init__(self, conversation: ConversationSession) -> None:
        self._conversation = conversation

    @property
    def tools(self) -> list:
        return [
            self.operator_start,
            self.operator_steer,
            self.operator_stop,
            self.operator_status,
            self.operator_forget_name,
        ]

    async def _owner_words(self, invocation) -> str | None:
        """The canonical USER transcript behind this call (waits briefly)."""

        loop = asyncio.get_running_loop()
        deadline = loop.time() + _TRANSCRIPT_WAIT_SECONDS
        epoch = invocation.activity_epoch
        while True:
            if not invocation.is_current():
                return None
            turn = next(
                (
                    t
                    for t in reversed(self._conversation.turns)
                    if t.role is ConversationRole.USER
                    and (epoch <= 0 or t.user_activity_epoch == epoch)
                ),
                None,
            )
            if turn is not None:
                return turn.text
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(0.02)

    async def _bound(self, context):
        invocation = bind_invocation(context, self._conversation)
        if invocation is None:
            return None, unbound_invocation_result(self._conversation)
        service = operator_service()
        if service is None:
            return None, {
                "ok": False,
                "status": "unavailable",
                "reason": "operator is off",
            }
        words = await self._owner_words(invocation)
        if not words:
            return None, {
                "ok": False,
                "status": "clarification_required",
                "guidance": "Ask the user to say that again; the words were not heard clearly.",
            }
        return (service, words), None

    async def _quick_command(self, service, words: str) -> dict[str, object] | None:
        """A plain command ("close FIFA") is done at once, without the operator.

        The words are read by the same fixed rules as for ``use_computer``;
        opening an app stays with the operator, which waits for its window.
        """

        from jarvis.voice.hands_canonical_commands import parse_canonical_command
        from jarvis.voice.hands_goal_tools import plain_command_for

        command = parse_canonical_command(words)
        if (
            command is None
            or command.kind != "action"
            or command.operation == "open_app"
            or service.busy()
        ):
            return None
        turn = next(
            (
                turn
                for turn in reversed(self._conversation.turns)
                if turn.role is ConversationRole.USER
            ),
            None,
        )
        run = plain_command_for(self._conversation.session_id)
        if run is None or turn is None or turn.text != words:
            return None
        said = await run(turn)
        LOGGER.info("Plain command instead of the operator | done=%s", said == "Done.")
        if said == "Done.":
            return {
                "ok": True,
                "status": "done",
                "guidance": "It is done and checked. Say so in a few words.",
            }
        if service.busy():
            return {
                "ok": True,
                "status": "started",
                "guidance": "The operator is trying another way. Say you are on it.",
            }
        return None

    @function_tool()
    async def operator_start(self, context: RunContext, goal: str) -> dict[str, object]:
        """Hand the user's whole computer goal to the background operator.

        goal: the complete task in the user's words, with names and details
        resolved from the conversation ("send Akash Singh Thakur 'on my way'
        on WhatsApp"). Returns at once; the operator speaks the result itself.
        """

        bound, refusal = await self._bound(context)
        if refusal is not None:
            return refusal
        service, words = bound
        quick = await self._quick_command(service, words)
        if quick is not None:
            return quick
        model_goal = " ".join(str(goal).split())[:600]
        full = (
            words
            if not model_goal or model_goal == words
            else (f"{words}\n(JARVIS understood this as: {model_goal})")
        )
        result = service.start(full)
        if result.get("ok"):
            result["guidance"] = (
                "The operator is working on it in the background. Say in a few words "
                "that you are on it; do not describe steps and do not claim it is done."
            )
        return result

    @function_tool()
    async def operator_steer(
        self, context: RunContext, note: str = ""
    ) -> dict[str, object]:
        """Pass the user's latest words to the running operator task.

        Use when the user adds to, changes or corrects the task in progress.
        note: optional short summary of what changes; the user's own words are
        always passed on.
        """

        bound, refusal = await self._bound(context)
        if refusal is not None:
            return refusal
        service, words = bound
        extra = " ".join(str(note).split())[:300]
        return service.steer(words if not extra else f"{words} (meaning: {extra})")

    @function_tool()
    async def operator_stop(self, context: RunContext) -> dict[str, object]:
        """Cancel the operator's own running task (the user said stop or cancel).

        Not for stopping a game, video or app on the computer: that is a new
        goal for operator_start.
        """

        bound, refusal = await self._bound(context)
        if refusal is not None:
            return refusal
        service, words = bound
        if service.busy():
            return service.stop()
        if names_something_to_stop(words):
            # "Stop the game in VODKA" with no task running is work to do, not
            # a task to cancel (owner PC, 26 Dec: "the background task has been
            # stopped", twice, while the game kept running).
            result = service.start(words)
            if result.get("ok"):
                result["guidance"] = (
                    "Nothing is stopped yet: the operator is doing it now. Say in a "
                    "few words that you are on it."
                )
            return result
        return {
            "ok": False,
            "status": "nothing_running",
            "guidance": (
                "The operator had no task, so nothing was stopped. Say that nothing "
                "was running."
            ),
        }

    @function_tool()
    async def operator_status(self, context: RunContext) -> dict[str, object]:
        """What the operator is doing or last did."""

        invocation = bind_invocation(context, self._conversation)
        if invocation is None:
            return unbound_invocation_result(self._conversation)
        service = operator_service()
        if service is None:
            return {"ok": False, "status": "unavailable"}
        return service.status()

    @function_tool()
    async def operator_forget_name(
        self, context: RunContext, name: str
    ) -> dict[str, object]:
        """Forget which app a learned name means (the user says it was wrong).

        name: the user's word for the app, for example "fifa".
        """

        invocation = bind_invocation(context, self._conversation)
        if invocation is None:
            return unbound_invocation_result(self._conversation)
        store = lesson_store()
        found = store is not None and store.forget(name)
        return {"ok": True, "status": "forgotten" if found else "nothing_learned"}
