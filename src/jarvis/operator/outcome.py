"""The operator's execution contract: what was requested, authorized,
attempted, delivered, verified - or is unknown.

Review 25 Dec 2026 (second round): completion and retries must rest on
JARVIS's own record of what it did, not on words the planning model chooses.
Generic for every application: nothing here knows an app or a workflow.

Each step that can change something is an ``Effect``:

    requested -> authorized -> attempted -> delivered | unknown | not_done
    (invalidated: the owner corrected the task before it was carried out)

An effect's identity is what it does, not how it was addressed: the action,
the app, the control's NAME (never its short-lived ref), and its payload
(text, keys). The same effect addressed through another ref is the same
effect.

Completion (``verify_completion``):
- The evidence must be a phrase on one readable line, with no negation on
  that line, new since the task began, and about the task (it shares a
  meaningful word with the goal or with what JARVIS typed).
- OCR tolerance is a misread letter in a long word, never a different word
  (so "sent to Meena" is never "sent to Arjun").
- A task that touched a window with a send/submit control, or carried out a
  consequential step, is complete only through its delivery record: a
  consequential step the owner authorized was delivered after the last text
  entry, that text is gone from every input box, and it now shows on a new
  line that is not editable. Text in an editable box never proves delivery,
  whatever language the goal was given in.

Unknown outcomes: a consequential effect (one the owner had to approve) whose
outcome is unknown is never repeated by JARVIS - an unchanged screen does not
prove that a message or order did not reach a server; the task ends
"unconfirmed" and the owner decides. Only a non-consequential (local) effect
is repeated, and only if JARVIS itself observed no change on the screen since
just before it (``retry_allowed``); the planning model's word is not evidence.

Recipient: the screen cannot reliably tell which chat or account a message
went to in every application, so the owner's approval is the recipient
check: the confirmation question names the window JARVIS read, and a
delivery is reported as "sent in <that window>", never as "sent to <name>".
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

STATES = (
    "requested",
    "authorized",
    "attempted",
    "delivered",
    "verified",
    "unknown",
    "not_done",
    "invalidated",
)
EFFECT_ACTIONS = frozenset(
    {"type", "replace_text", "press_keys", "click", "click_point", "select_text"}
)
# Controls that make a window's text box a message to be delivered.
SUBMIT_CONTROL_TERMS = (
    "send",
    "submit",
    "post",
    "reply",
    "comment",
    "publish",
    "tweet",
    "share",
)
_NEGATIONS = frozenset(
    [
        "not",
        "no",
        "never",
        "failed",
        "fail",
        "failure",
        "error",
        "unable",
        "cannot",
        "couldn",
        "couldnt",
        "didn",
        "didnt",
        "wasn",
        "wasnt",
        "isn",
        "isnt",
        "unsuccessful",
        "undelivered",
        "pending",
        "retry",
        "draft",
        "नहीं",
        "nahi",
    ]
)
# Too common to tie evidence to a task.
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "it",
        "this",
        "that",
        "my",
        "me",
        "your",
        "you",
        "i",
        "we",
        "he",
        "she",
        "they",
        "them",
        "with",
        "from",
        "by",
        "as",
        "up",
        "down",
        "open",
        "click",
        "please",
        "now",
        "then",
        "done",
        "ok",
        "okay",
        "yes",
        "jarvis",
    ]
)


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(text).casefold()).split())


@dataclass(frozen=True, slots=True)
class ScreenLine:
    text: str
    editable: bool = False


@dataclass(slots=True)
class Effect:
    action: str
    app: str
    target: str  # the control's name or the picture-click label, normalized
    payload: str  # text or keys, normalized
    revision: int
    consequential: bool = False
    state: str = "requested"
    before: frozenset[str] = frozenset()  # screen lines just before it ran
    window: str = ""  # the window title JARVIS read when it ran

    @property
    def identity(self) -> tuple[str, str, str, str]:
        return (self.action, norm(self.app), norm(self.target), norm(self.payload))

    def move(self, state: str) -> None:
        if state not in STATES:
            raise ValueError(f"unknown effect state {state!r}")
        self.state = state


@dataclass(slots=True)
class EffectLog:
    effects: list[Effect] = field(default_factory=list)

    def add(self, effect: Effect) -> Effect:
        self.effects.append(effect)
        return effect

    def unresolved_unknown(self, identity: tuple[str, str, str, str]) -> Effect | None:
        for effect in reversed(self.effects):
            if effect.identity == identity:
                return effect if effect.state == "unknown" else None
        return None

    def any_unknown(self) -> bool:
        return any(e.state == "unknown" for e in self.effects)

    def consequential_requested(self) -> bool:
        return any(e.consequential for e in self.effects)

    def delivery(self) -> tuple[Effect | None, str]:
        """The last delivered consequential effect and the text entered before it."""

        last: Effect | None = None
        payload = ""
        typed = ""
        for effect in self.effects:
            if (
                effect.action in {"type", "replace_text"}
                and effect.state == "delivered"
            ):
                typed = effect.payload
            if effect.consequential and effect.state == "delivered":
                last, payload = effect, typed
        return last, payload

    def typed(self) -> list[str]:
        return [
            e.payload
            for e in self.effects
            if e.action in {"type", "replace_text"} and e.state == "delivered"
        ]


_OCR_FOLD = str.maketrans({"0": "o", "1": "l", "5": "s", "8": "b"})


def _fold(token: str) -> str:
    """OCR letter/digit confusions inside a word that mixes both ("h0" -> "ho")."""

    has_digit = any(c.isdigit() for c in token)
    has_letter = any(c.isalpha() for c in token)
    return token.translate(_OCR_FOLD) if has_digit and has_letter else token


def _close(word: str, seen: str) -> bool:
    """The same word (after OCR letter/digit confusions), or one misread letter
    in a word of 5+ letters; numbers must match exactly; never another word."""

    if word == seen or _fold(word) == _fold(seen):
        return True
    if len(word) < 5 or len(word) != len(seen) or any(c.isdigit() for c in word + seen):
        return False
    return sum(a != b for a, b in zip(word, seen, strict=True)) <= 1


def phrase_on_line(evidence: str, line: str) -> bool:
    """``evidence`` in order on ``line`` (letter-level OCR tolerance only), and
    no negation on that line that the evidence lacks."""

    words, tokens = evidence.split(), line.split()
    if not words:
        return False
    if (_NEGATIONS & set(tokens)) - set(words):
        return False
    size = len(words)
    for start in range(len(tokens) - size + 1):
        if all(
            _close(w, t)
            for w, t in zip(words, tokens[start : start + size], strict=True)
        ):
            return True
    return False


def _content(text: str) -> set[str]:
    return {w for w in norm(text).split() if len(w) >= 2 and w not in _STOPWORDS}


def screen_fingerprint(lines: Iterable[ScreenLine]) -> frozenset[str]:
    return frozenset(norm(line.text) for line in lines if norm(line.text))


def verify_completion(
    *,
    goal: str,
    evidence: str,
    lines: tuple[ScreenLine, ...],
    baseline: dict[str, int],
    log: EffectLog,
    submit_window: bool,
) -> tuple[bool, str]:
    """(accepted, why not). See the module docstring."""

    evidence = norm(evidence)
    if not evidence:
        return False, "no evidence given"
    if log.any_unknown():
        return False, "a step's outcome is still unknown; check it before finishing"
    delivery_needed = submit_window or log.consequential_requested()
    typed = [norm(t) for t in log.typed()]
    about_task = any(t and (t in evidence or evidence in t) for t in typed) or bool(
        _content(evidence) & (_content(goal) | _content(" ".join(typed)))
    )
    if not about_task:
        return False, "that text is not about this task"

    def new_lines_with(phrase: str) -> list[str]:
        counts: dict[str, int] = {}
        for line in lines:
            text = norm(line.text)
            if line.editable and delivery_needed:
                continue
            if phrase_on_line(phrase, text):
                counts[text] = counts.get(text, 0) + 1
        return [t for t, n in counts.items() if n > baseline.get(t, 0)]

    if delivery_needed:
        delivered, payload = log.delivery()
        if delivered is None:
            return (
                False,
                "nothing was sent or submitted with the owner's yes in this task",
            )
        if payload:
            if any(
                line.editable and phrase_on_line(payload, norm(line.text))
                for line in lines
            ):
                return False, "the text is still in a box waiting to be sent"
            if not new_lines_with(payload):
                return (
                    False,
                    "the sent text does not show as a new message on the screen",
                )
            if payload not in evidence and evidence not in payload:
                return False, "the evidence must be the text that was sent"
            return True, ""
    if not new_lines_with(evidence):
        return False, (
            "JARVIS could not find that as one new line on the screen without a 'not' "
            "(text that was already there proves nothing new)"
        )
    return True, ""


def retry_allowed(effect: Effect, now: Iterable[ScreenLine]) -> bool:
    """An unknown effect may be repeated only if the screen shows no change
    since just before it ran (observed by JARVIS, not claimed by the model)."""

    return bool(effect.before) and screen_fingerprint(now) == effect.before
