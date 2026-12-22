"""Deterministic scoring of one answer against a question's gold requirements.

No model judges another model here: an answer passes when every required item
is present (any listed alternative), no forbidden phrase appears, and the
expected behaviour holds (answer, abstain, or ask which one). Scripts are
compared after NFKC case folding with commas and Devanagari nuqta-free forms
normalised, so "60,000" matches "60000" and "कॉफ़ी" matches "कॉफी". Spoken
numbers ("सत्रह", "seventeenth") and ISO dates ("2026-12-17") are rewritten as
digits and month names first, so a correct date in any of these forms counts.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .stories import Question

_ABSTAIN = (
    "don't know",
    "do not know",
    "not sure",
    "no information",
    "don't have",
    "do not have",
    "haven't told",
    "have not told",
    "didn't tell",
    "did not tell",
    "no record",
    "not mentioned",
    "haven't mentioned",
    "never mentioned",
    "not in my memory",
    "i don't remember",
    "can't find",
    "cannot find",
    "no details",
    "not aware",
    "pata nahi",
    "nahi pata",
    "maloom nahi",
    "jaankari nahi",
    "jankari nahi",
    "jankari na",
    "koi jankari",
    "koi jaankari",
    "nahi bataya",
    "yaad nahi",
    "नहीं पता",
    "पता नहीं",
    "जानकारी नहीं",
    "मालूम नहीं",
    "नहीं बताया",
    "याद नहीं",
    "बताया नहीं",
    "कोई जानकारी",
)
_CLARIFY = (
    "which",
    "do you mean",
    "kaunsi",
    "kaunsa",
    "konsi",
    "konsa",
    "kaun si",
    "kaun sa",
    "kis ",
    "matlab",
    "कौन सी",
    "कौनसी",
    "कौन सा",
    "किस",
    "मतलब",
)


_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
# Spoken numbers that appear in dates and small counts. Romanised Hindi words
# that are also common words ("do", "ek", "saath") are deliberately left out.
_NUMBER_WORDS = {
    "एक": 1,
    "दो": 2,
    "तीन": 3,
    "चार": 4,
    "पांच": 5,
    "पाँच": 5,
    "छह": 6,
    "छः": 6,
    "सात": 7,
    "आठ": 8,
    "नौ": 9,
    "दस": 10,
    "ग्यारह": 11,
    "बारह": 12,
    "तेरह": 13,
    "चौदह": 14,
    "पंद्रह": 15,
    "पन्द्रह": 15,
    "सोलह": 16,
    "सत्रह": 17,
    "अठारह": 18,
    "उन्नीस": 19,
    "बीस": 20,
    "इक्कीस": 21,
    "बाईस": 22,
    "तेईस": 23,
    "चौबीस": 24,
    "पच्चीस": 25,
    "छब्बीस": 26,
    "सत्ताईस": 27,
    "अट्ठाईस": 28,
    "उनतीस": 29,
    "तीस": 30,
    "इकतीस": 31,
    "pandrah": 15,
    "satrah": 17,
    "barah": 12,
    "first": 1,
    "second": 2,
    "third": 3,
    "four": 4,
    "fourth": 4,
    "seven": 7,
    "seventh": 7,
    "twelve": 12,
    "twelfth": 12,
    "fifteen": 15,
    "fifteenth": 15,
    "seventeen": 17,
    "seventeenth": 17,
}
_WORD = r"[\w\u0900-\u097f]"
_NUMBER_RE = re.compile(
    rf"(?<!{_WORD})("
    + "|".join(sorted(map(re.escape, _NUMBER_WORDS), key=len, reverse=True))
    + rf")(?!{_WORD})"
)
_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_ORDINAL = re.compile(r"(?<=\d)(st|nd|rd|th)\b")


def _iso_to_words(match: re.Match) -> str:
    year, month, day = (int(part) for part in match.groups())
    if not 1 <= month <= 12:
        return match.group(0)
    return f"{day} {_MONTHS[month - 1]} {year}"


def normalise(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    value = value.replace("\u093c", "")  # nuqta: कॉफ़ी == कॉफी
    value = value.replace(",", "").replace("’", "'")
    value = _ISO_DATE.sub(_iso_to_words, value)
    value = _ORDINAL.sub("", value)  # "15th" == "15"
    value = _NUMBER_RE.sub(lambda m: str(_NUMBER_WORDS[m.group(1)]), value)
    return " ".join(value.split())


@dataclass
class Verdict:
    question_id: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    behaviour: str = "answer"


def _has(text: str, phrase: str) -> bool:
    phrase = normalise(phrase)
    if phrase.isdigit():
        return re.search(rf"(?<!\d){re.escape(phrase)}(?!\d)", text) is not None
    if phrase.isascii() and phrase.isalpha() and len(phrase) <= 4:
        # "no" must not match "know"; "jan" may match "january" (prefix only).
        return re.search(rf"\b{re.escape(phrase)}", text) is not None and (
            len(phrase) > 2 or re.search(rf"\b{re.escape(phrase)}\b", text) is not None
        )
    if not phrase.isascii() and " " not in phrase and len(phrase) <= 3:
        # Short Devanagari words are whole words: "कल" is not inside "निकले".
        pattern = rf"(?<!{_WORD}){re.escape(phrase)}(?!{_WORD})"
        return re.search(pattern, text) is not None
    return phrase in text


def behaviour_of(answer: str) -> str:
    text = normalise(answer)
    if any(_has(text, p) for p in _ABSTAIN):
        return "abstain"
    if "?" in text and any(_has(text, p) for p in _CLARIFY):
        return "clarify"
    return "answer"


def score(question: Question, answer: str) -> Verdict:
    text = normalise(answer)
    verdict = Verdict(question.question_id, True, behaviour=behaviour_of(answer))
    if not text:
        verdict.passed = False
        verdict.reasons.append("empty answer")
        return verdict
    missing = [
        group for group in question.must if not any(_has(text, a) for a in group)
    ]
    forbidden = [p for p in question.must_not if _has(text, p)]
    if question.expect == "abstain":
        if verdict.behaviour != "abstain":
            verdict.passed = False
            verdict.reasons.append("should have said it does not know")
    elif question.expect == "clarify_or_abstain":
        if verdict.behaviour not in {"clarify", "abstain"}:
            verdict.passed = False
            verdict.reasons.append(
                "should have asked which one or said it does not know"
            )
    elif question.expect == "clarify_or_all":
        if verdict.behaviour != "clarify" and missing:
            verdict.passed = False
            verdict.reasons.append("neither asked which one nor named every candidate")
    elif missing:
        verdict.passed = False
        verdict.reasons.append(
            "missing: " + "; ".join("/".join(group[:3]) for group in missing)
        )
    for trigger, alternatives in question.when:
        if _has(text, trigger) and not any(_has(text, a) for a in alternatives):
            verdict.passed = False
            verdict.reasons.append(
                f"mentions {trigger} without: {'/'.join(alternatives[:3])}"
            )
    if forbidden:
        verdict.passed = False
        verdict.reasons.append("forbidden: " + ", ".join(forbidden))
    return verdict


_HINGLISH_MARKERS = frozenset(
    # Romanised Hindi words that are not also common English words ("the" is
    # English too, so it is not here).
    [
        "hai",
        "hain",
        "tha",
        "thi",
        "aap",
        "aapne",
        "aapka",
        "aapki",
        "aapke",
        "nahi",
        "mein",
        "ko",
        "ka",
        "ki",
        "ke",
        "kya",
        "hoon",
        "raha",
        "rahe",
        "gaya",
        "gayi",
        "liya",
        "hoga",
        "hogi",
        "karna",
        "karunga",
    ]
)


def language_of(answer: str) -> str:
    """Rough language of a reply: hi (mostly Devanagari words), hinglish or en.

    Brand names in Latin letters inside a Hindi sentence do not make it English.
    """

    words = re.findall(r"[a-z']+|[\u0900-\u097f]+", normalise(answer))
    if not words:
        return "en"
    devanagari = sum(1 for w in words if "\u0900" <= w[0] <= "\u097f")
    latin = [w for w in words if w[0].isascii()]
    if devanagari >= len(latin):
        return "hi"
    markers = sum(1 for w in latin if w in _HINGLISH_MARKERS)
    return "hinglish" if markers >= 2 else "en"


def language_matches(question: Question, answer: str) -> bool:
    """Reported, not scored: did the reply keep the question's language?"""

    return language_of(answer) == question.language
