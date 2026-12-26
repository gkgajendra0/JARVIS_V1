"""Deterministic recognition of simple voice commands from the canonical transcript.

The realtime model's optional ``operation_hint`` is a latency hint only. This module
derives a small set of single-action commands directly from the accepted canonical
USER transcript, so an obvious request does not depend on that hint or on a cloud
planner round trip.

Design limits (deliberately conservative):

* Normalisation is bounded. Only observed wake-name transcriptions ("Jervis",
  "jueves", "jardín", ...), words that sound like the name and fixed conversational
  fillers ("okay", "achha", "theek hai", "please", ...) are removed, and only at the
  start (or the end) of the utterance. Nothing is ever replaced globally, and a
  command is recognised only if the whole remaining text matches one grammar rule.
* A numeric parameter is taken only from digits or English number words actually
  present in the utterance. Out-of-range values (for example "250 percent") produce a
  clarification, never a clamped or truncated value. A missing number is never
  invented.
* Negation, conjunctions and additional clauses make the utterance unrecognised, so
  the existing planner keeps handling them (except a leading conversational stop,
  which is split off explicitly).

Every recognised command still goes through typed parameter validation, canonical
grounding/entity resolution, Authority, the one-time permit and executor postcondition
verification in :mod:`jarvis.voice.hands_fast_path`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

CommandKind = Literal["action", "stop", "clarify", "contextual_close"]
StopKind = Literal["speech", "cancel"]

# Observed and closely related transcriptions of the wake name. Removed only as a
# leading/trailing vocative and only when the remainder is a complete command.
WAKE_VOCATIVES = frozenset(
    {
        "jarvis",
        "jarvish",
        "jarviss",
        "jarvees",
        "jarvi",
        "jarves",
        "jarwis",
        "jarbis",
        "javis",
        "jervis",
        "jervish",
        "jalves",
        "jalvesh",
        "jalvis",
        "jueves",
        "jardín",
        "jardin",
        "llaves",  # owner PC, 26 Dec 2026: "llaves close FIFA"
        "जार्विस",
        "जारविस",
        "जर्विस",
        "जार्वीस",
    }
)

# New spellings keep coming ("javers close FIFA", "jorvesh", "javes", "jeeves",
# "javed"; owner PC, 26 Dec 2026), so the sound of the name counts too. "Javed"
# is also a person: never alone, only beside other words.
_WAKE_SOUND = re.compile(r"j[aeiou]{1,2}[rl]?[vwb][aeiou]{1,2}r?(?:s|ss|sh|d)")


def sounds_like_wake_name(token: str) -> bool:
    return token in WAKE_VOCATIVES or _WAKE_SOUND.fullmatch(token) is not None


_LEADING_FILLERS = frozenset(
    {
        "okay",
        "ok",
        "okey",
        "hey",
        "hi",
        "alright",
        "so",
        "now",
        "then",  # "Okay, then close FIFA."
        "please",
        "achha",
        "acha",
        "accha",
        "achcha",
        "अच्छा",
        "ओके",
        # "now" in Hindi/Hinglish and the polite subject "aap" (13 Dec Windows
        # transcripts: "Okay. Abhi volume 30% kar do.", "आप क्लोज कर दो।").
        "abhi",
        "ab",
        "अभी",
        "अब",
        "aap",
        "आप",
    }
)
# Two-token fillers ("theek hai").
_LEADING_FILLER_PAIRS = frozenset(
    {("theek", "hai"), ("thik", "hai"), ("ठीक", "है"), ("all", "right")}
)
_TRAILING_PARTICLES = frozenset(
    {"please", "then", "now", "na", "abhi", "jaldi", "प्लीज़", "प्लीज"}
)
_MAX_PREFIX_TOKENS = 4

_NEGATIONS = frozenset(
    {
        "don't",
        "dont",
        "do't",
        "never",
        "not",
        "no",
        "mat",
        "nahi",
        "nahin",
        "nahi.",
        "मत",
        "नहीं",
        "ना",
    }
)
_CONJUNCTIONS = frozenset(
    {
        "and",
        "then",
        "aur",
        "phir",
        "fir",
        "after",
        "before",
        "also",
        "or",
        "plus",
        "&",
        ",",
        ";",
        "और",
        "फिर",
        "या",
    }
)

_SPEECH_STOPS = frozenset(
    {
        "stop",
        "stop it",
        "stop talking",
        "stop speaking",
        "stop there",
        "be quiet",
        "quiet",
        "shut up",
        "enough",
        "that's enough",
        "thats enough",
        "that is enough",
        "hold on",
        "bas",
        "bas karo",
        "bas kar",
        "bas kar do",
        "ruko",
        "ruk jao",
        "chup",
        "chup raho",
        "chup ho jao",
        "रुको",
        "रुक जाओ",
        "बस",
        "बस करो",
        "चुप",
        "चुप रहो",
    }
)
_CANCEL_STOPS = frozenset(
    {
        "cancel",
        "cancel it",
        "cancel that",
        "never mind",
        "nevermind",
        "forget it",
        "rehne do",
        "rahne do",
        "chhodo",
        "chodo",
        "jane do",
        "jaane do",
        "रहने दो",
        "छोड़ो",
        "जाने दो",
        # Cancelling JARVIS's own (remaining) work - never a media "stop".
        "cancel the rest",
        "cancel the rest of it",
        "cancel everything",
        "cancel all",
        "cancel all of it",
        "stop everything",
        "stop all of it",
        "stop the rest",
        "don't do anything",
        "dont do anything",
        "do nothing",
        "don't do that",
        "dont do that",
        "don't do it",
        "dont do it",
        "kuch mat karo",
        "mat karo",
        "baaki rehne do",
        "baki rehne do",
        "कुछ मत करो",
        "मत करो",
        "बाकी रहने दो",
    }
)
# Spoken retractions that only introduce a cancellation ("actually no, cancel that").
_RETRACTION_MARKERS = frozenset(
    {
        "actually",
        "actually no",
        "no",
        "wait",
        "no wait",
        "oh no",
        "nahi",
        "nahin",
        "नहीं",
        "अरे नहीं",
    }
)
_STOP_CONNECTORS = frozenset({"and", "then", "aur", "phir", "fir", ",", "और", "फिर"})

_REFERENCE_TARGETS = frozenset(
    {
        "it",
        "this",
        "that",
        "this app",
        "that app",
        "the app",
        "this one",
        "that one",
        "isko",
        "isse",
        "ise",
        "isey",
        "usko",
        "use",
        "usse",
        "isko bhi",
        "yeh",
        "ye",
        "woh",
        "wo",
        "इसे",
        "इसको",
        "उसे",
        "उसको",
    }
)

# Exact whole-goal phrases for the remaining read-only/reversible fast operations.
SIMPLE_GOALS: dict[str, frozenset[str]] = {
    "system_status": frozenset({"system status", "show system status"}),
    "list_processes": frozenset({"list processes", "show running processes"}),
    "get_master_volume": frozenset(
        {"what is my volume", "what is the volume", "get volume", "what's the volume"}
    ),
    "mute_master_volume": frozenset(
        {
            "mute",
            "mute volume",
            "mute my volume",
            "mute the volume",
            "mute audio",
            "mute the audio",
            "mute sound",
            "mute the sound",
            "mute karo",
            "mute kar do",
            "mute kardo",
            "volume mute karo",
            "volume mute kar do",
            "awaaz mute karo",
            "mute करो",
            "म्यूट करो",
            "म्यूट कर दो",
        }
    ),
    "unmute_master_volume": frozenset(
        {
            "unmute",
            "unmute volume",
            "unmute my volume",
            "unmute the volume",
            "unmute audio",
            "unmute the audio",
            "unmute sound",
            "unmute the sound",
            "unmute karo",
            "unmute kar do",
            "unmute kardo",
            "volume unmute karo",
            "अनम्यूट करो",
        }
    ),
    "get_current_media": frozenset({"what is playing", "what is currently playing"}),
    "play_media": frozenset({"play music", "resume music", "resume playback"}),
    "pause_media": frozenset(
        {"pause music", "pause the music", "pause playback", "pause"}
    ),
    "toggle_media_playback": frozenset({"toggle playback"}),
    "next_media": frozenset({"next song", "next track"}),
    "previous_media": frozenset({"previous song", "previous track"}),
    "stop_media": frozenset(
        {
            "stop music",
            "stop the music",
            "stop playback",
            "stop the song",
            "stop the video",
            "music band karo",
            "gaana band karo",
            "gana band karo",
            "song band karo",
        }
    ),
    "get_clipboard_text": frozenset({"read clipboard", "what is on my clipboard"}),
    "clear_clipboard": frozenset({"clear clipboard", "clear my clipboard"}),
    "list_windows": frozenset({"list windows", "show open windows"}),
    "list_displays": frozenset({"list displays", "list monitors"}),
    "get_display_brightness": frozenset({"get brightness", "what is the brightness"}),
    "list_bluetooth_devices": frozenset({"list bluetooth devices"}),
    "list_installed_software": frozenset(
        {"list installed software", "list installed apps"}
    ),
}
_SIMPLE_LOOKUP = {
    phrase: operation
    for operation, phrases in SIMPLE_GOALS.items()
    for phrase in phrases
}

_VOLUME_WORDS = (
    r"(?:(?:the|my)\s+)?(?:(?:master|system|computer|pc|laptop|speaker)\s+)?"
    r"(?:volume|audio|sound|awaaz|aawaz|awaz|आवाज़|आवाज|वॉल्यूम|वॉल्युम)"
)
_BRIGHTNESS_WORDS = (
    r"(?:(?:the|my)\s+)?(?:(?:display|screen|monitor)\s+)?"
    r"(?:brightness|ब्राइटनेस)"
)
_UNIT = r"(?:\s*(?:%|percent|per\s+cent|pratishat|प्रतिशत))?"
_NUMBER = r"(?P<num>\d{1,4}(?:\.\d{1,2})?)"
_SET_VERB = r"(?:set|change|make|turn|put|adjust)"
_LEVEL_VERB = r"(?:reduce|lower|decrease|drop|increase|raise|boost)"
_HINGLISH_DO = (
    r"(?:pe|par|pr|tak|पर|पे|तक)?\s*"
    r"(?:set\s+)?(?:kar\s+do|kardo|karo|kar|kar\s+dijiye|karna|करो|कर\s+दो|कर)"
)
_OPEN_PREFIX = r"(?:open|launch)"
# Devanagari spellings of the same verbs: Gemini Live transcribes Hinglish
# loanwords in either script ("क्लोज कर दो" = "close kar do").
_OPEN_SUFFIX = (
    r"(?:kholo|khol\s+do|khol|open\s+karo|open\s+kar\s+do|open\s+kardo|"
    r"chalu\s+karo|chalu\s+kar\s+do|खोलो|खोल\s+दो|ओपन\s+करो|ओपन\s+कर\s+दो|"
    r"चालू\s+करो|चालू\s+कर\s+दो)"
)
_CLOSE_PREFIX = r"(?:close|quit|exit)"
_CLOSE_SUFFIX = (
    r"(?:band\s+karo|band\s+kar\s+do|band\s+kardo|bandh\s+karo|bandh\s+kar\s+do|"
    r"close\s+karo|close\s+kar\s+do|close\s+kardo|बंद\s+करो|बंद\s+कर\s+दो|बन्द\s+करो|"
    r"बन्द\s+कर\s+दो|क्लोज़?\s+करो|क्लोज़?\s+कर\s+दो)"
)

_WINDOW_VERBS = tuple(
    (
        operation,
        rf"(?:{verb})",
        rf"(?:{verb})\s+(?:karo|kar\s+do|kardo|करो|कर\s+दो)",
    )
    for operation, verb in (
        ("maximize_window", r"maximi[sz]e|मैक्सिमाइज़?"),
        ("minimize_window", r"minimi[sz]e|मिनिमाइज़?"),
        ("restore_window", r"restore"),
    )
)

_NUMBER_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}


@dataclass(frozen=True, slots=True)
class CanonicalCommand:
    """One deterministic interpretation of a whole canonical USER utterance."""

    kind: CommandKind
    operation: str = ""
    parameters: dict[str, object] = field(default_factory=dict)
    stop_kind: StopKind | None = None
    question: str = ""
    preceded_by_stop: bool = False
    normalized: str = ""


# Speech recognition often writes Hindi-English command words in Devanagari
# ("क्लोज Chrome", "Chrome बंद करो"). Whole command/particle words only are
# spelled the way the grammar already reads them; every other word, including
# app names, stays exactly as heard.
_DEVANAGARI_COMMAND_WORDS = {
    "क्लोज": "close",
    "ओपन": "open",
    "बंद": "band",
    "खोलो": "kholo",
    "खोल": "khol",
    "करो": "karo",
    "कर": "kar",
    "दो": "do",
    "दीजिए": "dijiye",
    "कीजिए": "kijiye",
    "प्लीज": "please",
    "प्लीज़": "please",
}


def _normalise(text: str) -> str:
    value = unicodedata.normalize("NFC", str(text)).casefold()
    value = value.replace("’", "'").replace("‘", "'")
    value = re.sub(r"(\d)\s*%", r"\1 %", value)
    value = re.sub(r"([,;])", r" \1 ", value)
    return " ".join(value.split())


def _command_words(normalized: str) -> str:
    """Grammar-only spelling of Devanagari command words (see the table)."""

    words = []
    for word in normalized.split():
        bare = word.rstrip("।.!?")
        mapped = _DEVANAGARI_COMMAND_WORDS.get(bare)
        words.append(mapped + word[len(bare) :] if mapped else word)
    return " ".join(words)


def _clauses(text: str) -> list[list[str]]:
    clauses = []
    # A period inside a number ("2.5") is not a clause boundary.
    for part in re.split(r"[!?।]+|\.+(?!\d)", text):
        tokens = part.split()
        if tokens:
            clauses.append(tokens)
    return clauses


def _strip_prefix(tokens: list[str]) -> list[str]:
    stripped = 0
    index = 0
    while index < len(tokens) and stripped < _MAX_PREFIX_TOKENS:
        token = tokens[index]
        if token == ",":
            index += 1
            continue
        pair = tuple(tokens[index : index + 2])
        if pair in _LEADING_FILLER_PAIRS:
            index += 2
            stripped += 1
            continue
        if (
            token in WAKE_VOCATIVES
            or token in _LEADING_FILLERS
            or (index + 1 < len(tokens) and sounds_like_wake_name(token))
        ):
            index += 1
            stripped += 1
            continue
        break
    return tokens[index:]


def _strip_suffix(tokens: list[str]) -> list[str]:
    result = list(tokens)
    for _ in range(3):
        while result and result[-1] == ",":
            result.pop()
        if result and (
            result[-1] in _TRAILING_PARTICLES
            or result[-1] in WAKE_VOCATIVES
            # "open Javed" names something: the name needs a command before it.
            or (len(result) > 2 and sounds_like_wake_name(result[-1]))
        ):
            result.pop()
            continue
        break
    while result and result[-1] == ",":
        result.pop()
    return result


def _core(tokens: list[str]) -> list[str]:
    return _strip_suffix(_strip_prefix(tokens))


def _is_prefix_only(tokens: list[str]) -> bool:
    return not _core(tokens)


def _words_to_number(tokens: list[str]) -> int | None:
    """Parse a bounded English cardinal (0-9999) made only of number words."""

    if not tokens:
        return None
    total = 0
    current = 0
    seen = False
    for raw in tokens:
        for token in raw.split("-"):
            if token == "a" and not seen:
                current = 1
                continue
            if token == "and" and seen:
                continue
            if token in _NUMBER_WORDS:
                current += _NUMBER_WORDS[token]
                seen = True
            elif token == "hundred":
                current = max(current, 1) * 100
                seen = True
            elif token == "thousand":
                total += max(current, 1) * 1000
                current = 0
                seen = True
            else:
                return None
    return total + current if seen else None


def _replace_number_words(text: str) -> str:
    tokens = text.split()
    result: list[str] = []
    index = 0
    word_like = set(_NUMBER_WORDS) | {"hundred", "thousand"}
    while index < len(tokens):
        if tokens[index].split("-")[0] in word_like or (
            tokens[index] == "a"
            and index + 1 < len(tokens)
            and tokens[index + 1] == "hundred"
        ):
            end = index
            while end < len(tokens) and (
                all(part in word_like for part in tokens[end].split("-"))
                or (tokens[end] in {"a", "and"} and end + 1 < len(tokens))
            ):
                end += 1
            value = _words_to_number(tokens[index:end])
            if value is not None:
                result.append(str(value))
                index = end
                continue
        result.append(tokens[index])
        index += 1
    return " ".join(result)


def _range_question(target: str) -> str:
    return (
        f"{target.capitalize()} can only be set between 0 and 100 percent. "
        f"What {target} level would you like?"
    )


def _missing_question(target: str) -> str:
    return f"What {target} level would you like, from 0 to 100 percent?"


def _match_level(text: str, operation: str) -> CanonicalCommand | None:
    words = _VOLUME_WORDS if operation == "set_master_volume" else _BRIGHTNESS_WORDS
    target = "volume" if operation == "set_master_volume" else "brightness"
    if not re.search(words, text):
        return None
    numeric = _replace_number_words(text)
    patterns = (
        rf"{_SET_VERB}\s+{words}\s+(?:to\s+|at\s+|on\s+)?{_NUMBER}{_UNIT}",
        rf"{words}\s+(?:to\s+|at\s+)?{_NUMBER}{_UNIT}",
        # A direction with an end point ("bring it down TO 50"); "by 10" is not.
        rf"(?:bring|turn|take|put)\s+(?:down|up)\s+{words}\s+to\s+{_NUMBER}{_UNIT}",
        rf"(?:(?:bring|turn|take|put)\s+)?{words}\s+(?:down|up)\s+to\s+{_NUMBER}{_UNIT}",
        rf"{_LEVEL_VERB}\s+{words}\s+to\s+{_NUMBER}{_UNIT}",
        rf"{words}\s+(?:ko\s+)?{_NUMBER}{_UNIT}\s+{_HINGLISH_DO}",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, numeric)
        if match is None:
            continue
        value = float(match.group("num"))
        if not 0 <= value <= 100:
            return CanonicalCommand(
                kind="clarify",
                operation=operation,
                question=_range_question(target),
                normalized=text,
            )
        if operation == "set_display_brightness":
            if value != int(value):
                return None
            return CanonicalCommand(
                kind="action",
                operation=operation,
                parameters={"percent": int(value)},
                normalized=text,
            )
        return CanonicalCommand(
            kind="action",
            operation=operation,
            parameters={"percent": value},
            normalized=text,
        )
    if re.fullmatch(rf"{_SET_VERB}\s+{words}(?:\s+to)?", numeric):
        return CanonicalCommand(
            kind="clarify",
            operation=operation,
            question=_missing_question(target),
            normalized=text,
        )
    return None


def _clean_app(raw: str) -> str | None:
    app = " ".join(raw.split())
    app = re.sub(r"^(?:the|my)\s+", "", app)
    if app in _REFERENCE_TARGETS:
        return app
    app = re.sub(r"\s+(?:app|application|window|browser|program|software)$", "", app)
    tokens = app.split()
    if not 1 <= len(tokens) <= 4:
        return None
    if any(
        token in _CONJUNCTIONS or token in _NEGATIONS or token in WAKE_VOCATIVES
        for token in tokens
    ):
        return None
    if not all(re.fullmatch(r"[\w+.\-'ऀ-ॿ]+", token) for token in tokens):
        return None
    return app


def _match_app(text: str) -> CanonicalCommand | None:
    for operation, prefix, suffix in (
        ("open_app", _OPEN_PREFIX, _OPEN_SUFFIX),
        ("close_app", _CLOSE_PREFIX, _CLOSE_SUFFIX),
        *_WINDOW_VERBS,
    ):
        match = re.fullmatch(rf"{prefix}\s+(?P<app>.+)", text) or re.fullmatch(
            rf"(?P<app>.+?)\s+(?:ko\s+)?{suffix}", text
        )
        if match is None:
            continue
        app = _clean_app(match.group("app"))
        if app is None:
            return None
        if app in _REFERENCE_TARGETS:
            if operation == "close_app":
                return CanonicalCommand(
                    kind="contextual_close", operation="close_app", normalized=text
                )
            return None
        return CanonicalCommand(
            kind="action",
            operation=operation,
            parameters={"app": app},
            normalized=text,
        )
    return None


def _stop_kind(tokens: list[str]) -> StopKind | None:
    text = " ".join(_core(tokens))
    if text in _SPEECH_STOPS:
        return "speech"
    if text in _CANCEL_STOPS:
        return "cancel"
    return None


def _parse_single(tokens: list[str]) -> CanonicalCommand | None:
    core = _core(tokens)
    if not core:
        return None
    text = " ".join(core)
    simple = _SIMPLE_LOOKUP.get(text)
    if simple is not None:
        return CanonicalCommand(kind="action", operation=simple, normalized=text)
    if any(token in _NEGATIONS for token in core) or "do not" in text:
        return None
    if any(token in _CONJUNCTIONS for token in core):
        return None
    for operation in ("set_master_volume", "set_display_brightness"):
        level = _match_level(text, operation)
        if level is not None:
            return level
    return _match_app(text)


def _segments(clauses: list[list[str]]) -> list[list[str]]:
    segments: list[list[str]] = []
    for clause in clauses:
        current: list[str] = []
        for token in clause:
            if token == ",":
                if current:
                    segments.append(current)
                current = []
            else:
                current.append(token)
        if current:
            segments.append(current)
    return segments


def _cancellation_kind(clauses: list[list[str]]) -> StopKind | None:
    """Whole-utterance cancellation: every segment is a stop/cancel phrase or a
    retraction marker ("Stop, cancel the rest of it"), or the utterance ends with
    a cancellation of what was just said ("Open X. Actually no, cancel that").
    Such an utterance must never reach planning (it was mapped to stop_media)."""

    segments = [
        core for core in (_core(segment) for segment in _segments(clauses)) if core
    ]
    if not segments:
        return None
    kinds = []
    for segment in segments:
        text = " ".join(segment)
        if text in _RETRACTION_MARKERS:
            kinds.append("retraction")
            continue
        kind = _stop_kind(segment)
        kinds.append(kind)
    if all(kind is not None for kind in kinds) and any(
        kind in {"speech", "cancel"} for kind in kinds
    ):
        return "cancel" if "cancel" in kinds else "speech"
    if len(kinds) >= 2 and kinds[-1] == "cancel":
        return "cancel"
    return None


def _split_leading_stop(
    clauses: list[list[str]],
) -> tuple[StopKind | None, list[list[str]]]:
    """Split ``stop. open X`` / ``stop and open X`` into a stop and its remainder."""

    first = _strip_prefix(clauses[0])
    if len(clauses) > 1:
        kind = _stop_kind(first)
        if kind is not None:
            return kind, clauses[1:]
    for end in range(1, min(len(first), 4) + 1):
        kind = _stop_kind(first[:end])
        if kind is None:
            continue
        rest = first[end:]
        if rest and rest[0] in _STOP_CONNECTORS:
            rest = rest[1:]
            while rest and rest[0] == ",":
                rest = rest[1:]
            if rest:
                return kind, [rest, *clauses[1:]]
    return None, clauses


_OUT_OF_RANGE_PERCENT = re.compile(
    r"(?<![\d.])(?P<num>\d{1,4}(?:\.\d{1,2})?)\s*(?:%|percent|per\s+cent|pratishat|प्रतिशत)"
)


def parse_canonical_command(text: str) -> CanonicalCommand | None:
    """Return the deterministic command for a whole utterance, or ``None``."""

    command = _parse(text)
    if command is not None:
        return command
    command = _parse_devanagari_command_words(text)
    if command is not None:
        return command
    # An unrecognised utterance that names an impossible percentage (for example
    # "... 250%") is never planned into a clamped or truncated value.
    numeric = _replace_number_words(_normalise(text))
    for match in _OUT_OF_RANGE_PERCENT.finditer(numeric):
        if float(match.group("num")) > 100:
            return CanonicalCommand(
                kind="clarify",
                question=(
                    f"I heard {match.group('num')} percent. Volume and brightness can "
                    "only be set between 0 and 100 percent. What would you like me "
                    "to set, and to what level?"
                ),
                normalized=numeric,
            )
    return None


_PARTICLE_TARGET_WORDS = frozenset(
    {"kar", "karo", "do", "de", "dijiye", "kijiye", "please", "आप", "तुम", "इसे", "उसे"}
)


def _parse_devanagari_command_words(text: str) -> CanonicalCommand | None:
    """Second reading with Devanagari command words spelled as the grammar
    expects; only when the text has one, and never with a particle such as
    "kar do" or "आप" taken for the application."""

    normalized = _normalise(text)
    mapped = _command_words(normalized)
    if mapped == normalized:
        return None
    command = _parse(mapped)
    if command is None or command.kind != "action":
        return None
    target = command.parameters.get("app")
    if isinstance(target, str) and all(
        word in _PARTICLE_TARGET_WORDS for word in target.split()
    ):
        return None
    return command


def _parse(text: str) -> CanonicalCommand | None:
    normalized = _normalise(text)
    clauses = _clauses(normalized)
    # "Okay. Close it." / "Jarvis. Open Notepad." - leading clauses that are only
    # fillers or vocatives carry no command.
    while len(clauses) > 1 and _is_prefix_only(clauses[0]):
        clauses = clauses[1:]
    if not clauses:
        return None

    if len(clauses) == 1:
        kind = _stop_kind(clauses[0])
        if kind is not None:
            return CanonicalCommand(kind="stop", stop_kind=kind, normalized=normalized)

    cancellation = _cancellation_kind(clauses)
    if cancellation is not None:
        return CanonicalCommand(
            kind="stop", stop_kind=cancellation, normalized=normalized
        )

    stop, remainder = _split_leading_stop(clauses)
    if stop is not None:
        if len(remainder) != 1:
            return None
        command = _parse_single(remainder[0])
        if command is None or command.kind == "stop":
            return None
        return CanonicalCommand(
            kind=command.kind,
            operation=command.operation,
            parameters=dict(command.parameters),
            question=command.question,
            preceded_by_stop=True,
            normalized=normalized,
        )

    if len(clauses) != 1:
        return None
    return _parse_single(clauses[0])


def command_agrees(
    command: CanonicalCommand | None, operation: str, parameters: dict[str, object]
) -> bool:
    """True when a provider hint exactly agrees with the transcript-derived command."""

    if command is None or command.kind != "action" or command.operation != operation:
        return False
    expected = dict(command.parameters)
    actual = {
        key: value for key, value in parameters.items() if value not in (None, "")
    }
    if set(expected) != set(actual):
        return False
    for key, value in expected.items():
        other = actual[key]
        if isinstance(value, str):
            if str(other).casefold().strip() != value:
                return False
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            if not isinstance(other, (int, float)) or float(other) != float(value):
                return False
        elif other != value:
            return False
    return True


def is_single_request(text: str) -> bool:
    """True when the utterance is one clause with no conjunction or negation.

    Used only to decide whether the realtime model's operation hint may stand in for
    a separate semantic routing call; it never admits execution by itself.
    """

    clauses = _clauses(_normalise(text))
    while len(clauses) > 1 and _is_prefix_only(clauses[0]):
        clauses = clauses[1:]
    if clauses:
        stop, remainder = _split_leading_stop(clauses)
        if stop is not None:
            clauses = remainder
    if len(clauses) != 1:
        return False
    core = _core(clauses[0])
    if not core:
        return False
    text_core = " ".join(core)
    return not (
        any(token in _CONJUNCTIONS or token in _NEGATIONS for token in core)
        or "do not" in text_core
    )


_INCOMPLETE_VERBS = {
    "open": "What would you like me to open?",
    "launch": "What would you like me to open?",
    "kholo": "What would you like me to open?",
    "खोलो": "What would you like me to open?",
    "close": "Which app would you like me to close?",
    "band karo": "Which app would you like me to close?",
    "बंद करो": "Which app would you like me to close?",
    "set": "What would you like me to set, and to what level?",
    "set volume": "What volume level would you like, from 0 to 100 percent?",
    "set brightness": "What brightness level would you like, from 0 to 100 percent?",
    "volume": "What volume level would you like, from 0 to 100 percent?",
    "brightness": "What brightness level would you like, from 0 to 100 percent?",
}
INCOMPLETE_GENERIC_QUESTION = "Sorry, I didn't catch the request. What should I do?"


def incomplete_request_question(text: str) -> str | None:
    """A clarification for an utterance that is only a name/filler or a bare verb.

    Such fragments ("jueves", "jardín", "Jarvis, open") cannot be planned into a
    safe action, so the cloud planner is not called for them.
    """

    clauses = [clause for clause in _clauses(_normalise(text)) if clause]
    if not clauses:
        return INCOMPLETE_GENERIC_QUESTION
    if all(_is_prefix_only(clause) for clause in clauses):
        return INCOMPLETE_GENERIC_QUESTION
    if len(clauses) == 1:
        core = " ".join(_core(clauses[0]))
        return _INCOMPLETE_VERBS.get(core)
    return None
