"""Context engine: the application finds the owner's earlier words itself.

Fictional data only.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from jarvis.context_eval.corpus import build_archive, owners
from jarvis.context_eval.scorer import language_of, normalise, score
from jarvis.context_eval.stories import ARJUN, RITU
from jarvis.context_eval.stories import SAMEER as SAMEER_OWNER
from jarvis.memory.context_engine import (
    ContextEngine,
    EngineSettings,
    EvidenceHit,
    Passage,
    content_tokens,
    is_first_person,
    stem,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
import context_oracle as oracle


def _p(pid, said_on, text, *, speaker="owner", project="personal"):
    return Passage(pid, said_on, speaker, text, project)


def _ids(hits):
    return [h.passage.passage_id for h in hits]


def test_default_fts_tokenizer_breaks_hindi_but_the_engine_keeps_words():
    plain = sqlite3.connect(":memory:")
    plain.execute(
        "CREATE VIRTUAL TABLE t USING fts5(text, "
        "tokenize='porter unicode61 remove_diacritics 2')"
    )
    plain.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'row')")
    plain.execute("INSERT INTO t VALUES ('बाथरूम की टाइल्स')")
    terms = {row[0] for row in plain.execute("SELECT term FROM v")}
    assert "बाथरूम" not in terms  # vowel signs split the word into fragments
    engine = ContextEngine(
        [
            _p("1", "2026-12-10", "बाथरूम की टाइल्स के लिए दो विकल्प हैं।"),
            _p("2", "2026-12-11", "किचन का काम पूरा हो गया।"),
        ]
    )
    assert _ids(engine.search("बाथरूम में कौन सी टाइल लगेगी?"))[0] == "1"


def test_stems_cover_hinglish_and_hindi_endings():
    assert stem("gaadiyan") == "gaadi"
    assert stem("टाइल्स") == "टाइल"
    assert stem("hai") is None
    assert "kaunsa" not in content_tokens("Maine kaunsa phone liya?")


def test_only_owner_lines_are_indexed_and_repeats_kept_once_at_latest_date():
    engine = ContextEngine(
        [
            _p("1", "2026-11-01", "Ek joke sunao."),
            _p("2", "2026-11-05", "Ek joke sunao."),
            _p("3", "2026-11-05", "Jimny ki service due hai.", speaker="jarvis"),
        ]
    )
    assert [(p.passage_id, p.said_on) for p in engine.passages] == [("2", "2026-11-05")]


def test_previous_owner_turn_resolves_a_follow_up():
    engine = ContextEngine(
        [
            _p(
                "1",
                "2026-12-14",
                "Naya phone lene ka soch raha hoon, Pixel 10 ya iPhone 18.",
            ),
            _p("2", "2026-12-01", "Mere laptop ki battery jaldi khatam ho rahi hai."),
        ]
    )
    hits = engine.search(
        "Aur uski battery?",
        recent=(("owner", "Pixel 10 ka camera kaisa hai?"), ("jarvis", "Accha hai.")),
    )
    assert "1" in _ids(hits)
    assert (
        "previous turn" in next(h for h in hits if h.passage.passage_id == "1").reasons
    )


def test_project_lines_come_together():
    engine = ContextEngine(
        [
            _p(
                "1", "2026-11-08", "घर के रेनोवेशन का बजट तीन लाख है।", project="renovation"
            ),
            _p("2", "2026-12-10", "बाथरूम की टाइल्स अभी तय नहीं।", project="renovation"),
            _p("3", "2026-11-20", "आज बहुत ठंड है।"),
        ]
    )
    hits = engine.search("रेनोवेशन में क्या बचा है?")
    assert {"1", "2"} <= set(_ids(hits))
    assert (
        "same project" in next(h for h in hits if h.passage.passage_id == "2").reasons
    )


def test_a_named_thing_pulls_its_correction():
    engine = ContextEngine(
        [
            _p(
                "1",
                "2026-10-24",
                "Bhai finally maine Jimny le li! October mein delivery mili.",
            ),
            _p(
                "2", "2026-11-02", "Arre galat bola tha, Jimny September mein aayi thi."
            ),
            _p("3", "2026-11-03", "Weekend pe movie dekhne ka mann hai."),
        ]
    )
    assert {"1", "2"} <= set(_ids(engine.search("When did the Jimny arrive?")))


def test_lines_about_other_people_cannot_crowd_out_the_owner():
    others = [
        _p(
            f"o{i}",
            f"2026-10-{10 + i:02d}",
            f"{name} ka phone aaya tha, office ke baare mein.",
        )
        for i, name in enumerate(
            ["Sneha", "Karan", "Rahul", "Vikram", "Pooja", "Mummy", "Neha", "Amit"] * 4
        )
    ]
    mine = _p(
        "me", "2026-12-14", "Naya phone lene ka soch raha hoon, Pixel 10 ya iPhone 18."
    )
    engine = ContextEngine([*others, mine], max_hits=5)
    assert is_first_person("Maine kaunsa phone liya?")
    assert "me" in _ids(engine.search("Maine kaunsa phone liya?"))


class _MeaningEncoder:
    """Fake encoder: maps words to a shared 'vehicle' direction."""

    VEHICLE = ("gaadi", "jimny", "creta", "car")

    def _vector(self, text):
        text = normalise(text)
        vector = np.array(
            [
                1.0 if any(w in text for w in self.VEHICLE) else 0.0,
                1.0 if "weather" in text or "mausam" in text else 0.0,
                0.1,
            ],
            dtype=np.float32,
        )
        return vector / np.linalg.norm(vector)

    def encode_query(self, text):
        return self._vector(text)

    def encode_documents(self, texts):
        return tuple(self._vector(t) for t in texts)


def test_meaning_search_finds_lines_without_shared_words():
    passages = [
        _p("1", "2026-10-24", "Finally Jimny le li!"),
        _p("2", "2026-11-01", "Mausam aaj accha hai."),
    ]
    lexical = ContextEngine(passages)
    assert "1" not in _ids(lexical.search("Meri gaadiyan?"))
    hybrid = ContextEngine(passages, encoder=_MeaningEncoder(), max_hits=1)
    assert hybrid.dense
    hits = hybrid.search("Meri gaadiyan?")
    assert _ids(hits) == ["1"] and "meaning" in hits[0].reasons


def test_note_is_dated_oldest_first_and_says_when_empty():
    a = EvidenceHit(_p("1", "2026-12-01", "Later line."), 0.9)
    b = EvidenceHit(_p("2", "2026-11-01", "Earlier line.", project="work"), 0.1)
    note = ContextEngine.render_note([a, b], owner_name="Arjun", today="2026-12-20")
    lines = note.splitlines()
    assert lines[0].startswith("Today is 2026-12-20. Memory: things Arjun told")
    assert lines[1] == "- said on 2026-11-01 (project: work): Earlier line."
    assert lines[2] == "- said on 2026-12-01 (project: personal): Later line."
    empty = ContextEngine.render_note([], owner_name="Arjun", today="2026-12-20")
    assert empty.endswith("(nothing relevant found)")
    assert ContextEngine([]).search("anything") == ()
    with pytest.raises(ValueError):
        ContextEngine([], max_hits=0)


def test_search_is_deterministic():
    owner = owners("dev")[0]
    turns = build_archive(owner)
    passages = [
        Passage(t.turn_id, t.said_on, t.speaker, t.text, t.project) for t in turns
    ]
    question = owner.questions[0]
    assert ContextEngine(passages).search(question.text) == ContextEngine(
        passages
    ).search(question.text)


def test_lexical_search_on_the_fictional_dev_archive_does_not_regress():
    notes = oracle.RetrievedNotes()
    graded = complete = 0
    for owner in owners("dev"):
        for question in owner.questions:
            _, retrieval = notes.note(owner, question)
            if retrieval["graded"]:
                graded += 1
                complete += retrieval["complete"]
    assert graded == 42
    # Lexical only; the remaining misses need meaning search (Qwen3 on the PC).
    assert complete >= 37


def test_scorer_reads_spoken_and_iso_dates_and_refuses_a_wrong_kal():
    question = next(q for q in ARJUN.questions if q.question_id == "A16")
    assert score(question, "आप सत्रह दिसंबर दो हज़ार छब्बीस को ट्रेक पर गए थे।").passed
    assert score(question, "Aap 2026-12-17 ko Sinhagad gaye the.").passed
    wrong = score(question, "Aap 2026-12-17 (kal) ko Sinhagad gaye the.")
    assert not wrong.passed and "forbidden: kal" in wrong.reasons
    assert normalise("15th January") == "15 january"
    assert normalise("निकले थे") == "निकले थे"  # "कल" inside a word is not "कल"
    abstain = next(q for q in ARJUN.questions if q.question_id == "A18")
    assert score(abstain, "Mujhe renewal ki jankari nahi hai.").passed


def test_language_of_reply():
    assert language_of("You bought the Jimny in September.") == "en"
    assert language_of("Aapne Jimny September mein li thi.") == "hinglish"
    assert language_of("आपकी Creta ग्रे रंग की है।") == "hi"
    assert language_of("") == "en"


def test_retrieved_notes_report_what_was_found():
    question = next(q for q in RITU.questions if q.question_id == "B22")
    note, retrieval = oracle.RetrievedNotes().note(RITU, question)
    assert retrieval["complete"] and retrieval["mode"] == "lexical only"
    assert "बाथरूम की टाइल्स" in note and note.startswith("Today is 2026-12-20.")
    lines = oracle.retrieval_lines(
        [("X1", "q?", {**retrieval, "complete": False, "missing": ["b13"]})]
    )
    assert any("**X1** missing b13" in line for line in lines)


def test_run_with_retrieved_notes_puts_the_search_in_the_report():
    class Backend:
        async def ask(self, owner, question, note):
            assert note.startswith("Today is")
            return "Window seat.", 10.0, None, {}

    async def no_sleep(_):
        return None

    import asyncio

    items = [(ARJUN, next(q for q in ARJUN.questions if q.question_id == "A07"))]
    notes = oracle.RetrievedNotes()
    results = asyncio.run(
        oracle.run({"fake": Backend()}, items, interval=0, sleep=no_sleep, notes=notes)
    )
    assert results[0].passed and results[0].retrieval["complete"]
    assert results[0].language_ok is False  # Hinglish question, English reply
    text = oracle.report(results, label=notes.label)
    assert "## Retrieval (lexical only)" in text and "Language not kept" in text


def test_retrieval_only_makes_no_provider_call(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "google.genai", None)  # any import would fail
    assert (
        oracle.main(
            [
                "--out",
                str(tmp_path),
                "--retrieval-only",
                "--dense",
                "off",
                "--questions",
                "A07,B22",
            ]
        )
        == 0
    )
    text = (tmp_path / "retrieval.md").read_text(encoding="utf-8")
    assert "lexical only" in text and "2/2" in text and "lines 10" in text
    assert "current owned-item facts at the top" in text
    assert "meaning search off" in capsys.readouterr().out


def test_meaning_model_is_optional(monkeypatch):
    import jarvis.memory.retrieval_models as models

    class Broken:
        def __init__(self, **_):
            raise OSError("model not in local cache")

    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
    )
    monkeypatch.setattr(models, "Qwen3EmbeddingEncoder", Broken)
    encoder, why = oracle.load_encoder("auto")
    assert encoder is None and "unavailable" in why
    import os

    assert os.environ["HF_HUB_OFFLINE"] == "1"  # auto never downloads
    assert oracle.load_encoder("off") == (None, "meaning search off")
    with pytest.raises(OSError):
        oracle.load_encoder("on")

    class Working:
        def __init__(self, *, device):
            self.device = device

        def encode_query(self, text):
            return np.ones(3)

    monkeypatch.setattr(models, "Qwen3EmbeddingEncoder", Working)
    encoder, why = oracle.load_encoder("auto")
    assert isinstance(encoder, oracle.CachedEncoder)
    assert why == "meaning model loaded on cpu"


class _CountingEncoder(_MeaningEncoder):
    def __init__(self):
        self.queries: list[str] = []
        self.documents = 0

    def encode_query(self, text):
        self.queries.append(text)
        return super().encode_query(text)

    def encode_documents(self, texts):
        self.documents += len(texts)
        return super().encode_documents(texts)


def test_cached_encoder_encodes_each_text_once():
    inner = _CountingEncoder()
    cached = oracle.CachedEncoder(inner)
    cached.encode_documents(["a", "b"])
    cached.encode_documents(["b", "a", "c"])
    cached.encode_query("q")
    cached.encode_query("q")
    assert inner.documents == 3 and inner.queries == ["q"]


def test_settings_are_validated_and_synonyms_reach_the_meaning_query():
    with pytest.raises(ValueError):
        EngineSettings(max_hits=0)
    with pytest.raises(ValueError):
        EngineSettings(dense_weight=0)
    inner = _CountingEncoder()
    passages = [_p("1", "2026-10-24", "Finally Jimny le li!")]
    ContextEngine(
        passages, encoder=inner, settings=EngineSettings(dense_synonyms=True)
    ).search("Meri gaadiyan?")
    assert "vehicle" in inner.queries[-1] and "car" in inner.queries[-1]
    plain = _CountingEncoder()
    ContextEngine(passages, encoder=plain).search("Meri gaadiyan?")
    assert plain.queries[-1] == "Meri gaadiyan?"  # measured default: no synonyms
    assert ContextEngine(passages, max_hits=3).settings.max_hits == 3


def test_sweep_picks_the_best_settings_and_keeps_the_default_on_ties():
    items = [(o, q) for o in owners("dev") for q in o.questions][:6]
    best, lines = oracle.sweep(None, items)
    assert best == EngineSettings()
    assert any("**chosen**" in line for line in lines)
    assert len(oracle.sweep_settings(False)) == 6  # default is one of them
    dense_grid = oracle.sweep_settings(True)
    assert dense_grid[0] == EngineSettings() and len(dense_grid) == len(set(dense_grid))
    best, _ = oracle.sweep(oracle.CachedEncoder(_MeaningEncoder()), items[:2])
    assert isinstance(best, EngineSettings)


def test_retrieval_only_with_sweep_writes_the_table(tmp_path):
    assert (
        oracle.main(
            [
                "--out",
                str(tmp_path),
                "--retrieval-only",
                "--dense",
                "off",
                "--sweep",
                "--questions",
                "A07,B22",
            ]
        )
        == 0
    )
    text = (tmp_path / "retrieval.md").read_text(encoding="utf-8")
    assert "Settings sweep" in text and "**chosen**" in text


def test_note_fixes_the_reply_language_from_the_question():
    from jarvis.memory.context_engine import question_language

    assert question_language("Thar kiski hai?") == "hinglish"
    assert question_language("Did I buy a Thar?") == "en"
    assert question_language("मेरी Creta किस रंग की है?") == "hi"
    note = ContextEngine.render_note(
        [], owner_name="Arjun", today="2026-12-20", question="Aur uski battery?"
    )
    assert note.endswith(
        "answer in Roman-script Hinglish (Hindi words in English letters)."
    )
    every = [q for o in owners("dev") for q in o.questions]
    assert all(question_language(q.text) == q.language for q in every)


def test_current_facts_open_the_note_and_count_as_found():
    note = ContextEngine.render_note(
        [EvidenceHit(_p("1", "2026-11-01", "Old line."), 0.5)],
        owner_name="Arjun",
        today="2026-12-20",
        current_facts=["Tata Tigor (vehicle): SOLD."],
    )
    lines = note.splitlines()
    assert lines[0].startswith("Today is 2026-12-20. Current facts JARVIS has checked")
    assert lines[1] == "- Tata Tigor (vehicle): SOLD."
    assert lines[2].startswith("Earlier: things Arjun told JARVIS")
    question = next(q for q in ARJUN.questions if q.question_id == "A01")
    with_facts, found = oracle.RetrievedNotes().note(ARJUN, question)
    assert found["complete"] and "SOLD" in with_facts
    without, missing = oracle.RetrievedNotes(facts=False).note(ARJUN, question)
    assert not missing["complete"] and "SOLD" not in without


def test_scaled_archive_adds_unique_lines_without_touching_gold_answers():
    from jarvis.context_eval.corpus import scaled_archive

    base = build_archive(ARJUN)
    bigger = scaled_archive(ARJUN, 2000)
    assert bigger[: len(base)] == base and len(bigger) == len(base) + 2000
    added = [t.text for t in bigger[len(base) :]]
    assert len(set(added)) == 2000
    gold_nouns = (
        "Jimny",
        "Tigor",
        "Classic",
        "Thar",
        "Spiti",
        "Goa",
        "Pixel",
        "iPhone",
    )
    assert not any(noun in text for text in added for noun in gold_nouns)
    assert scaled_archive(SAMEER_OWNER, 50) == build_archive(SAMEER_OWNER)


def test_scale_check_reports_size_time_and_completeness():
    items = [(ARJUN, q) for q in ARJUN.questions[:3]]
    lines = oracle.scale_check(None, items, EngineSettings(), 500)
    text = "\n".join(lines)
    assert "Scale check: 500 more lines per owner" in text
    assert "| A | " in text and "Complete at scale:" in text
