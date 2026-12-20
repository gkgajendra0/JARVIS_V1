"""Deterministic scoring of one answer against a question's gold requirements.

No model judges another model here: an answer passes when every required item
is present (any listed alternative), no forbidden phrase appears, and the
expected behaviour holds (answer, abstain, or ask which one). Scripts are
compared after NFKC case folding with commas and Devanagari nuqta-free forms
normalised, so "60,000" matches "60000" and "कॉफ़ी" matches "कॉफी".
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


def normalise(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    value = value.replace("\u093c", "")  # nuqta: कॉफ़ी == कॉफी
    value = value.replace(",", "").replace("’", "'")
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
