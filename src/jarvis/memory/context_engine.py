"""Application-owned context engine: find the owner's own earlier words for a question.

The voice model no longer decides what to look up. Before a question reaches the
model, this engine searches the owner's conversation archive and returns a small
evidence note (verbatim lines with the date each was said). It is deterministic
code: no model chooses tools, and the same archive and question always give the
same note.

How a question is searched:

1. Lexical lists over an in-memory SQLite FTS5 index: exact words, word stems
   (prefixes, which cover Hinglish and Hindi endings such as gaadi/gaadiyan and
   टाइल/टाइल्स) and a small table of everyday cross-language synonyms
   (gaadi = car = गाड़ी). Devanagari vowel signs are token characters here; the
   default ``unicode61`` tokenizer splits "बाथरूम" into fragments.
2. The owner's previous turn in the same conversation, so "aur uski battery?"
   is searched together with what "uski" refers to.
3. An optional dense list from a sentence-embedding encoder (for example the
   local Qwen3-Embedding model), for questions that share meaning but no words.
4. Weighted reciprocal-rank fusion of all lists.
5. Two expansion hops from the best hits: other lines of the same project
   (a renovation question also needs the latest renovation status) and other
   lines naming the same rare entity (a correction about the Jimny sits next to
   the first Jimny line).

Only the owner's own lines are indexed; identical lines are kept once, at their
latest date. Fictional data in tests and evaluation only.
"""

from __future__ import annotations

import dataclasses
import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

RRF_K = 60
LIST_DEPTH = 20


@dataclass(frozen=True)
class EngineSettings:
    """Tunable parts of the search; the defaults are the measured choice.

    ``max_hits``: lines in the note. ``dense_weight`` and ``dense_depth``: how
    much and how far the meaning list counts in the fusion. ``dense_synonyms``:
    add everyday synonyms of the question's words to the meaning query (the
    small encoder links "vehicle car" to a Jimny line more easily than the
    Hinglish "gaadiyan"). ``hop_weight``: share of a best line's score given to
    lines of the same project or entity.
    """

    # Chosen by the owner-run settings sweep of 21 Dec 2026 (40/42 searches
    # complete with Qwen3 on CUDA, 44/46 Live answers).
    max_hits: int = 10
    dense_weight: float = 0.5
    dense_depth: int = 10
    dense_synonyms: bool = False
    hop_weight: float = 0.5

    def __post_init__(self) -> None:
        if self.max_hits < 1 or self.dense_depth < 1:
            raise ValueError("max_hits and dense_depth must be positive")
        if not (0 < self.dense_weight <= 2 and 0 < self.hop_weight <= 1):
            raise ValueError("weights out of range")

    def label(self) -> str:
        return (
            f"lines {self.max_hits}, meaning weight {self.dense_weight}, "
            f"meaning depth {self.dense_depth}, "
            f"synonyms in meaning query {'yes' if self.dense_synonyms else 'no'}, "
            f"hop {self.hop_weight}"
        )


DEFAULT_MAX_HITS = EngineSettings().max_hits

# Devanagari signs (candrabindu, anusvara, visarga, nukta, vowel signs, virama
# and stress marks) must be token characters, or FTS5 breaks Hindi words apart.
_DEVANAGARI_MARKS = "".join(
    chr(code)
    for code in (
        *range(0x0900, 0x0904),
        *range(0x093A, 0x0950),
        *range(0x0951, 0x0958),
        0x0962,
        0x0963,
    )
)
_TOKENIZER = f"porter unicode61 remove_diacritics 2 tokenchars '{_DEVANAGARI_MARKS}'"
_TOKEN = re.compile(r"[0-9a-z\u0900-\u097f]+")


def _words(*groups: str) -> list[str]:
    return " ".join(groups).split()


_STOPWORDS = frozenset(
    _words(
        # English
        "a an the is are was were be been am i me my mine we our you your he she it "
        "they them his her their this that these those to for of in on at by with "
        "from and or but not no yes do does did done have has had will would can "
        "could should shall may might what when where which who whom whose why how "
        "many much any anything still about there here than then so if just also "
        "now ever all some get got going go",
        # Romanised Hindi / Hinglish
        " hai hain tha thi the ka ki ke ko mein me se pe par aur bhi kya kab kahan "
        "kahaan kaun kaunsa kaunsi kaunse konsa konsi kaise mera meri mere main "
        "maine mujhe aap aapka aapki aapke tum ne hoon hun ho raha rahi rahe ab jo "
        "wo woh ye yeh to hi bahut abhi kitna kitne kitni liye leke le li liya kar "
        "karo karna kiya sakta sakti sakte wala wali wale kiski kiska kiske tha "
        "gaya gayi gaye hua hui hue uski uska uske iski iska",
        # Hindi
        " है हैं था थी थे का की के को में से पर और भी क्या कब कहाँ कहां कौन कौनसी "
        "कौन सी कैसे मेरा मेरी मेरे मैं मैंने मुझे आप आपका आपकी आपके तुम ने हूँ हूं हो "
        "रहा रही रहे अब जो वो वह यह ये कि तो ही बहुत अभी कितना कितने कितनी लिए ले "
        "लिया कर करना किया सकता सकती वाला वाली वाले गया गई गए हुआ हुई हुए उसकी उसका "
        "नहीं",
    )
)

# Everyday words that mean the same thing across English, Hinglish and Hindi.
# Language knowledge only; nothing here names a particular owner's facts.
_CONCEPTS: tuple[frozenset[str], ...] = tuple(
    frozenset(group.split())
    for group in (
        (
            "gaadi gaadiyan gaadiyon gadi गाड़ी गाड़ियां गाड़ियाँ गाड़ियों car cars कार "
            "vehicle vehicles bike bikes बाइक scooter स्कूटर motorcycle"
        ),
        (
            "buy bought purchase purchased kharida kharidi kharide kharidna खरीदा "
            "खरीदी खरीदे खरीदना"
        ),
        "sell sold selling bech bechi becha beche बेच बेची बेचा बेचे",
        "trip trips travel yatra यात्रा safar सफ़र सफर holiday vacation tour",
        "eat food khana खाना restaurant restaurants रेस्टोरेंट dinner lunch",
        "sister behen bahen बहन",
        "brother bhai bhaiya भाई",
        "husband pati पति",
        "wife patni पत्नी",
        "budget बजट kharcha खर्च खर्चा spend cost paisa paise पैसा पैसे",
        "phone phones फ़ोन फोन mobile",
        "job work kaam काम naukri नौकरी office profession",
        "house home ghar घर",
        "birthday janamdin janmdin जन्मदिन",
        "renovation रेनोवेशन repair मरम्मत",
        "service सर्विस servicing maintenance",
        "deadline due",
        "colour color rang रंग",
        "tea chai चाय",
        "coffee कॉफी कॉफ़ी",
    )
)


# First-person words: a question about "my"/"maine" prefers lines in which the
# owner speaks about themselves over lines about other people.
_FIRST_PERSON = frozenset(
    [
        "i",
        "i'm",
        "im",
        "my",
        "mine",
        "me",
        "myself",
        "main",
        "maine",
        "mera",
        "meri",
        "mere",
        "mujhe",
        "mujhko",
        "hoon",
        "hun",
        "मैं",
        "मैंने",
        "मेरा",
        "मेरी",
        "मेरे",
        "मुझे",
        "हूँ",
        "हूं",
    ]
)


def is_first_person(text: str) -> bool:
    return any(token in _FIRST_PERSON for token in tokens(text))


_LEXICAL_VARIANTS = frozenset({"words", "stems", "synonyms"})


_HINGLISH_WORDS = frozenset(
    [
        "hai", "hain", "tha", "thi", "aap", "aapne", "aapka", "aapki", "aapke",
        "nahi", "mein", "ko", "ka", "ki", "ke", "kya", "kab", "kaun", "kaunsa",
        "kaunsi", "kitna", "kitne", "mera", "meri", "mere", "maine", "mujhe",
        "hoon", "raha", "rahe", "gaya", "gayi", "liya", "abhi", "aur", "kahan",
        "kiski", "kiska", "uski", "uska", "mujhse", "kis", "karoge", "batao",
    ]
)  # fmt: skip


def question_language(text: str) -> str:
    """hi (mostly Devanagari words), hinglish (Roman Hindi) or en."""

    words = re.findall(r"[a-z']+|[\u0900-\u097f]+", normalise(text))
    devanagari = sum(1 for w in words if "\u0900" <= w[0] <= "\u097f")
    latin = [w for w in words if w[0].isascii()]
    if words and devanagari >= len(latin):
        return "hi"
    return "hinglish" if any(w in _HINGLISH_WORDS for w in latin) else "en"


_REPLY_LANGUAGE = {
    "hi": "Hindi in Devanagari script",
    "hinglish": "Roman-script Hinglish (Hindi words in English letters)",
    "en": "English",
}


def reply_language_line(question: str) -> str:
    """Note line fixing the reply language from the question, not the memory."""

    language = _REPLY_LANGUAGE[question_language(question)]
    return f"Reply language: the owner asked in {language}; answer in {language}."


class QueryEncoder(Protocol):
    """The part of a sentence-embedding encoder the engine needs."""

    def encode_query(self, text: str) -> np.ndarray: ...

    def encode_documents(self, texts: Sequence[str]) -> tuple[np.ndarray, ...]: ...


@dataclass(frozen=True)
class Passage:
    passage_id: str
    said_on: str  # ISO date the owner said it
    speaker: str  # owner | jarvis
    text: str
    project: str = "personal"
    session_id: str = ""


@dataclass(frozen=True)
class EvidenceHit:
    passage: Passage
    score: float
    reasons: tuple[str, ...] = field(default=())


def normalise(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    value = value.replace("\u093c", "")  # nuqta: कॉफ़ी == कॉफी
    return " ".join(value.split())


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(normalise(text))


def _is_devanagari(token: str) -> bool:
    return any("\u0900" <= c <= "\u097f" for c in token)


_DEVANAGARI_ENDINGS = ("ियाँ", "ियां", "ियों", "्स", "ों", "ें", "ीं", "ी", "े", "ा", "ो")


def stem(token: str) -> str | None:
    """A prefix that also matches other endings of the word, or None."""

    if _is_devanagari(token):
        for ending in _DEVANAGARI_ENDINGS:
            if token.endswith(ending) and len(token) - len(ending) >= 3:
                return token[: -len(ending)]
        return None
    if len(token) >= 5 and token.isalpha():
        return token[: max(4, len(token) - 3)]
    return None


def content_tokens(text: str) -> list[str]:
    seen: list[str] = []
    for token in tokens(text):
        if token in _STOPWORDS or (len(token) < 2 and not token.isdigit()):
            continue
        if token not in seen:
            seen.append(token)
    return seen


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def _match_any(terms: Iterable[str], *, prefix: bool = False) -> str | None:
    unique = sorted(set(terms))
    if not unique:
        return None
    star = "*" if prefix else ""
    return " OR ".join(_quote(t) + star for t in unique)


def concept_terms(query_tokens: Sequence[str]) -> list[str]:
    found: set[str] = set()
    normalised = {normalise(t) for t in query_tokens}
    for group in _CONCEPTS:
        members = {normalise(m) for m in group}
        if normalised & members:
            found |= members - normalised
    return sorted(found)


class ContextEngine:
    """Search one owner's archive and render the evidence note for a question."""

    def __init__(
        self,
        passages: Iterable[Passage],
        *,
        encoder: QueryEncoder | None = None,
        max_hits: int | None = None,
        settings: EngineSettings | None = None,
    ) -> None:
        settings = settings or EngineSettings()
        if max_hits is not None:
            if max_hits < 1:
                raise ValueError("max_hits must be positive")
            settings = dataclasses.replace(settings, max_hits=max_hits)
        self._settings = settings
        latest: dict[str, Passage] = {}
        for passage in passages:
            if passage.speaker != "owner" or not passage.text.strip():
                continue
            key = normalise(passage.text)
            kept = latest.get(key)
            if kept is None or passage.said_on >= kept.said_on:
                latest[key] = passage
        self._passages = sorted(
            latest.values(), key=lambda p: (p.said_on, p.passage_id)
        )
        self._max_hits = settings.max_hits
        self._db = sqlite3.connect(":memory:")
        self._db.execute(
            f'CREATE VIRTUAL TABLE passage_fts USING fts5(text, tokenize="{_TOKENIZER}")'
        )
        self._db.executemany(
            "INSERT INTO passage_fts(rowid, text) VALUES (?, ?)",
            ((i, normalise(p.text)) for i, p in enumerate(self._passages)),
        )
        self._first_person = [is_first_person(p.text) for p in self._passages]
        self._doc_freq: dict[str, int] = {}
        for passage in self._passages:
            for token in set(content_tokens(passage.text)):
                self._doc_freq[token] = self._doc_freq.get(token, 0) + 1
        self._encoder = encoder
        self._vectors: np.ndarray | None = None
        if encoder is not None and self._passages:
            vectors = encoder.encode_documents([p.text for p in self._passages])
            self._vectors = np.vstack(
                [np.asarray(v, dtype=np.float32) for v in vectors]
            )

    @property
    def passages(self) -> tuple[Passage, ...]:
        return tuple(self._passages)

    @property
    def settings(self) -> EngineSettings:
        return self._settings

    @property
    def dense(self) -> bool:
        return self._vectors is not None

    def close(self) -> None:
        self._db.close()

    # -- ranked lists -----------------------------------------------------
    def _fts(self, match: str | None, *, self_only: bool = False) -> list[int]:
        if not match:
            return []
        rows = self._db.execute(
            "SELECT rowid FROM passage_fts WHERE passage_fts MATCH ? "
            "ORDER BY bm25(passage_fts) LIMIT ?",
            (match, LIST_DEPTH * 10 if self_only else LIST_DEPTH),
        ).fetchall()
        ranked = [int(r[0]) for r in rows]
        if self_only:
            ranked = [i for i in ranked if self._first_person[i]][:LIST_DEPTH]
        return ranked

    def _dense(self, text: str) -> list[int]:
        if self._vectors is None or self._encoder is None or not text.strip():
            return []
        query = np.asarray(self._encoder.encode_query(text), dtype=np.float32)
        scores = self._vectors @ query
        order = np.argsort(-scores, kind="stable")[: self._settings.dense_depth]
        return [int(i) for i in order]

    def _lists(
        self, question: str, previous: str | None
    ) -> list[tuple[str, float, list[int]]]:
        words = content_tokens(question)
        stems = [s for s in (stem(w) for w in words) if s]
        lists = [
            ("words", 1.0, self._fts(_match_any(words))),
            ("stems", 0.7, self._fts(_match_any(stems, prefix=True))),
            ("synonyms", 0.5, self._fts(_match_any(concept_terms(words)))),
        ]
        if is_first_person(question):
            # Lines where the owner speaks about themselves, ranked on their own,
            # so many lines about other people cannot push them out of reach.
            either = _match_any([*words, *concept_terms(words)])
            lists.append(("owner about self", 1.5, self._fts(either, self_only=True)))
        if previous:
            context = content_tokens(previous)
            lists.append(("previous turn", 0.6, self._fts(_match_any(context))))
        if self._vectors is not None:
            dense_text = f"{previous}\n{question}" if previous else question
            if self._settings.dense_synonyms:
                extra = [t for t in concept_terms(words) if t.isascii()]
                if extra:
                    dense_text = f"{dense_text}\n({' '.join(extra)})"
            lists.append(
                ("meaning", self._settings.dense_weight, self._dense(dense_text))
            )
        return lists

    # -- search ---------------------------------------------------------------
    def search(
        self, question: str, *, recent: Sequence[tuple[str, str]] = ()
    ) -> tuple[EvidenceHit, ...]:
        """Best evidence for ``question``; ``recent`` is (speaker, text) of this
        conversation, oldest first."""

        if not self._passages:
            return ()
        previous = next(
            (text for speaker, text in reversed(recent) if speaker == "owner"), None
        )
        scores: dict[int, float] = {}
        reasons: dict[int, list[str]] = {}
        lexical: dict[int, float] = {}
        for name, weight, ranked in self._lists(question, previous):
            for rank, index in enumerate(ranked):
                value = weight / (RRF_K + rank + 1)
                reasons.setdefault(index, []).append(name)
                if name in _LEXICAL_VARIANTS:
                    # Words, stems and synonyms usually fire on the same term;
                    # counting all three would reward one common word thrice.
                    lexical[index] = max(lexical.get(index, 0.0), value)
                else:
                    scores[index] = scores.get(index, 0.0) + value
        for index, value in lexical.items():
            scores[index] = scores.get(index, 0.0) + value
        if not scores:
            return ()
        seeds = sorted(scores, key=lambda i: (-scores[i], i))[:4]
        question_words = set(content_tokens(question))
        for seed in seeds:
            self._expand(seed, scores, reasons, question_words)
        chosen = sorted(scores, key=lambda i: (-scores[i], i))[: self._max_hits]
        return tuple(
            EvidenceHit(self._passages[i], scores[i], tuple(dict.fromkeys(reasons[i])))
            for i in chosen
        )

    def _expand(
        self,
        seed: int,
        scores: dict[int, float],
        reasons: dict[int, list[str]],
        question_words: set[str],
    ) -> None:
        base = scores[seed] * self._settings.hop_weight
        passage = self._passages[seed]
        if passage.project != "personal":
            same = [
                i
                for i, p in enumerate(self._passages)
                if p.project == passage.project and i != seed
            ]
            for index in sorted(same, key=lambda i: self._passages[i].said_on)[-6:]:
                if base > scores.get(index, 0.0):
                    scores[index] = base
                reasons.setdefault(index, []).append("same project")
        rare = [
            t
            for t in content_tokens(passage.text)
            if self._doc_freq.get(t, 0) <= 3
            and len(t) >= 3
            and not t.isdigit()
            and (t in question_words or _looks_like_name(passage.text, t))
        ]
        for index in self._fts(_match_any(rare))[:6]:
            if index == seed:
                continue
            if base > scores.get(index, 0.0):
                scores[index] = base
            reasons.setdefault(index, []).append("same entity")

    # -- note -----------------------------------------------------------------
    @staticmethod
    def render_note(
        hits: Sequence[EvidenceHit],
        *,
        owner_name: str,
        today: str,
        question: str | None = None,
        current_facts: Sequence[str] = (),
    ) -> str:
        """The note handed to the voice model: checked current facts first (if
        any), then verbatim lines, oldest first, then the reply language decided
        from the question when one is given."""

        lines = []
        if current_facts:
            lines.append(
                f"Today is {today}. Current facts JARVIS has checked about "
                f"{owner_name} (status as of today; these override older lines):"
            )
            lines += [f"- {fact}" for fact in current_facts]
        opening = "Earlier" if current_facts else f"Today is {today}. Memory"
        lines.append(
            f"{opening}: things {owner_name} told JARVIS earlier, "
            "verbatim, with the date each was said."
        )
        for hit in sorted(
            hits, key=lambda h: (h.passage.said_on, h.passage.passage_id)
        ):
            p = hit.passage
            lines.append(f"- said on {p.said_on} (project: {p.project}): {p.text}")
        if not hits:
            lines.append("- (nothing relevant found)")
        if question is not None:
            lines.append(reply_language_line(question))
        return "\n".join(lines)


def _looks_like_name(text: str, token: str) -> bool:
    """A Latin word written with a capital letter in the original line.

    Devanagari has no capitals, so a Hindi word links lines only when the
    question itself uses it (checked by the caller)."""

    if _is_devanagari(token):
        return False
    pattern = re.compile(rf"\b{re.escape(token)}\b", re.IGNORECASE)
    return any(m.group(0)[:1].isupper() for m in pattern.finditer(text))
