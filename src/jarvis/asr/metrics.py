"""Script-agnostic accuracy metrics for English, Hindi and Hinglish ASR.

Hinglish may be transcribed in Latin or Devanagari script for the same audio, so
character error rate is computed on a romanized, punctuation-free form (uroman via
:func:`jarvis.hands.multilingual.romanize`). The metric that decides practical
usefulness is *intent agreement*: whether the local hypothesis and the reference
yield the same deterministic Hands command (operation + parameters, or the same
"not a simple command" verdict).
"""

from __future__ import annotations

from jarvis.hands.multilingual import romanize
from jarvis.voice.hands_canonical_commands import parse_canonical_command


def comparable(text: str) -> str:
    return " ".join(romanize(str(text or "")).split())


def _edit_distance(left: str, right: str) -> int:
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b))
            )
        previous = current
    return previous[-1]


def cer(reference: str, hypothesis: str) -> float:
    ref, hyp = comparable(reference), comparable(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return _edit_distance(ref, hyp) / len(ref)


def wer(reference: str, hypothesis: str) -> float:
    ref, hyp = comparable(reference).split(), comparable(hypothesis).split()
    if not ref:
        return 0.0 if not hyp else 1.0
    return _edit_distance_tokens(ref, hyp) / len(ref)


def _edit_distance_tokens(left: list[str], right: list[str]) -> int:
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b))
            )
        previous = current
    return previous[-1]


def intent_signature(text: str) -> tuple[str, str, tuple]:
    command = parse_canonical_command(text)
    if command is None:
        return ("none", "", ())
    params = tuple(
        sorted(
            (key, comparable(str(value))) for key, value in command.parameters.items()
        )
    )
    return (command.kind, command.operation, params)


def intent_agrees(reference: str, hypothesis: str) -> bool:
    return intent_signature(reference) == intent_signature(hypothesis)
