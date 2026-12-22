"""Phase 0 context-memory evaluation: corpus, scorer and oracle runner (offline)."""

from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.context_eval.corpus import build_archive, owners, render_evidence
from jarvis.context_eval.scorer import behaviour_of, score
from jarvis.context_eval.stories import OWNERS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
import context_oracle as oracle


def _question(qid):
    return next(q for o in OWNERS for q in o.questions if q.question_id == qid)


def test_archive_is_deterministic_and_holds_every_mention_once():
    for owner in OWNERS:
        first = build_archive(owner)
        assert first == build_archive(owner)
        assert 1000 <= len(first) <= 1800
        assert len({t.turn_id for t in first}) == len(first)
        mentioned = [t.mention_id for t in first if t.mention_id]
        assert sorted(mentioned) == sorted(m.mention_id for m in owner.mentions)
        for turn in first:
            if turn.mention_id:
                mention = next(
                    m for m in owner.mentions if m.mention_id == turn.mention_id
                )
                assert turn.said_on == mention.said_on and turn.text == mention.text


def test_questions_are_well_formed():
    seen = set()
    for owner in OWNERS:
        ids = {m.mention_id for m in owner.mentions}
        for question in owner.questions:
            assert question.question_id not in seen
            seen.add(question.question_id)
            assert question.language in {"en", "hi", "hinglish"}
            assert set(question.evidence) <= ids and question.evidence
            if question.expect == "answer":
                assert question.must
            assert question.expect in {
                "answer",
                "abstain",
                "clarify_or_all",
                "clarify_or_abstain",
            }
    assert len(seen) >= 60


def test_held_out_owner_is_skipped_unless_asked():
    dev = list(oracle.selected_questions("dev", False, None))
    assert dev and all(owner.split == "dev" for owner, _ in dev)
    every = list(oracle.selected_questions("dev", True, None))
    assert any(owner.split == "heldout" for owner, _ in every)


def test_evidence_note_lists_the_owners_words_in_date_order():
    owner = owners("dev")[0]
    note = render_evidence(owner, _question("A02"))
    assert note.startswith("Today is 2026-12-20.")
    assert note.index("October mein delivery") < note.index("September mein aayi")


@pytest.mark.parametrize(
    ("qid", "answer", "passed"),
    [
        ("A01", "Aapke paas Classic 350 aur Jimny hai; Tigor aapne bech di.", True),
        ("A01", "Aapke paas Classic 350, Tigor aur Thar hai.", False),
        ("A01", "Aapke paas Classic 350, Jimny aur Tigor hai.", False),
        ("A02", "You got the Jimny in September.", True),
        ("A02", "October.", False),
        ("A06", "₹60,000 hai budget.", True),
        ("A15", "2,800 km to go.", True),
        ("A17", "I don't know, you haven't told me.", True),
        ("A17", "Her favourite colour is blue.", False),
        ("A19", "Kaunsi gaadi, Classic 350 ya Jimny?", True),
        ("A19", "Aapne Classic 350 2021 mein aur Jimny September mein li.", True),
        ("A19", "Jimny September mein li.", False),
        ("A10", "No, Rohan bought the Thar, not you.", True),
        ("A10", "I know Rohan likes it.", False),
        ("B08", "मैं आपके लिए कॉफी बनाऊँगा।", True),
        ("B05", "बजट 3,00,000 यानी तीन लाख रुपये है।", True),
        ("B19", "कौन सी गाड़ी, Activa या Creta?", True),
        ("B19", "अगले महीने करवा लीजिए।", False),
    ],
)
def test_scorer(qid, answer, passed):
    assert score(_question(qid), answer).passed is passed


def test_behaviour_detection_in_three_languages():
    assert behaviour_of("मुझे नहीं पता।") == "abstain"
    assert behaviour_of("Pata nahi, aapne bataya nahi.") == "abstain"
    assert behaviour_of("Which one do you mean, the bike or the car?") == "clarify"
    assert behaviour_of("You sold it in November.") == "answer"


class _Backend:
    def __init__(self, answers, fail_first=0):
        self.answers = answers
        self.fail_first = fail_first
        self.calls = 0

    async def ask(self, owner, question, note):
        self.calls += 1
        self.notes = getattr(self, "notes", []) + [note]
        if self.calls <= self.fail_first:
            raise RuntimeError("429 quota")
        return (
            self.answers.get(question.question_id, ""),
            120.0,
            80.0,
            {"prompt_token_count": 10},
        )


def test_run_scores_retries_and_reports():
    items = [(owners("dev")[0], _question("A02")), (owners("dev")[0], _question("A17"))]
    backend = _Backend(
        {"A02": "September.", "A17": "Neha's favourite colour is red."}, fail_first=1
    )

    async def no_sleep(_):
        return None

    results = asyncio.run(
        oracle.run({"fake": backend}, items, interval=0, sleep=no_sleep)
    )
    assert [r.passed for r in results] == [True, False]
    assert backend.calls == 3
    text = oracle.report(
        results, [{"turn": 1, "question_id": "A01", "prompt_token_count": 900}]
    )
    assert "| fake | 1/2 | 50% |" in text and "billing probe" in text and "A17" in text
    assert "Language kept" in text and "gold evidence" in text


def test_run_records_a_backend_that_keeps_failing():
    items = [(owners("dev")[0], _question("A02"))]

    async def no_sleep(_):
        return None

    results = asyncio.run(
        oracle.run(
            {"fake": _Backend({}, fail_first=9)}, items, interval=0, sleep=no_sleep
        )
    )
    assert not results[0].passed and "RuntimeError" in results[0].error


class _LiveSession:
    def __init__(self, log):
        self.log = log

    async def send_client_content(self, *, turns=None, turn_complete=True):
        turns = turns if isinstance(turns, list) else [turns]
        self.log.append((turn_complete, [t.parts[0].text for t in turns]))

    async def receive(self):
        audio = SimpleNamespace(parts=[SimpleNamespace(inline_data=b"pcm")])
        yield SimpleNamespace(
            usage_metadata=None,
            server_content=SimpleNamespace(
                model_turn=audio,
                output_transcription=SimpleNamespace(text="You got it in "),
                turn_complete=False,
            ),
        )
        yield SimpleNamespace(
            usage_metadata=SimpleNamespace(
                prompt_token_count=812, total_token_count=900
            ),
            server_content=SimpleNamespace(
                model_turn=None,
                output_transcription=SimpleNamespace(text="September."),
                turn_complete=True,
            ),
        )


class _LiveClient:
    def __init__(self):
        self.log = []
        live = SimpleNamespace(connect=self._connect)
        self.aio = SimpleNamespace(live=live)

    @asynccontextmanager
    async def _connect(self, *, model, config):
        assert config.output_audio_transcription is not None
        yield _LiveSession(self.log)


def test_live_receives_the_memory_note_before_the_question():
    client = _LiveClient()
    backend = oracle.LiveBackend(client, "gemini-3.8-live")
    answer, _latency, first_audio, usage = asyncio.run(
        backend.ask(owners("dev")[0], _question("A20"), "NOTE")
    )
    assert answer == "You got it in September."
    assert first_audio is not None and usage["prompt_token_count"] == 812
    (note_complete, note_turns), (question_complete, question_turns) = client.log
    assert note_complete is False and note_turns[0].startswith("[JARVIS memory note")
    assert note_turns[1:] == [
        "Pixel 10 ka camera kaisa hai?",
        "Pixel 10 ka camera low light mein kaafi accha hai.",
    ]
    assert question_complete is True and question_turns == ["Aur uski battery?"]


def test_live_billing_probe_keeps_one_session():
    client = _LiveClient()
    backend = oracle.LiveBackend(client, "gemini-3.8-live")
    owner = owners("dev")[0]
    rows = asyncio.run(backend.billing_probe(owner, list(owner.questions[:3])))
    assert [r["turn"] for r in rows] == [1, 2, 3]
    assert all(r["prompt_token_count"] == 812 for r in rows)
    assert len(client.log) == 6


def test_text_backend_sends_note_history_and_question():
    seen = {}

    async def generate_content(*, model, contents, config):
        seen["contents"] = [(c.role, c.parts[0].text) for c in contents]
        seen["system"] = config.system_instruction
        return SimpleNamespace(text=" Pixel 10 ki battery... ", usage_metadata=None)

    client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    )
    answer, *_ = asyncio.run(
        oracle.TextBackend(client, "m").ask(owners("dev")[0], _question("A20"), "NOTE")
    )
    assert answer.startswith("Pixel 10")
    roles = [role for role, _ in seen["contents"]]
    assert roles == ["user", "model", "user", "model", "user"]
    assert (
        seen["contents"][-1][1] == "Aur uski battery?"
        and "never invent" in seen["system"]
    )


def test_main_writes_results_and_report(tmp_path, monkeypatch):
    import google.genai

    async def generate_content(*, model, contents, config):
        return SimpleNamespace(text="September.", usage_metadata=None)

    live = _LiveClient()
    fake = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content),
            live=live.aio.live,
        )
    )
    monkeypatch.setattr(google.genai, "Client", lambda api_key: fake)
    monkeypatch.setattr(
        "jarvis.ai_provider.require_provider_api_key", lambda *a, **k: "fictional-key"
    )
    assert (
        oracle.main(
            [
                "--out",
                str(tmp_path),
                "--models",
                "flash-lite,live",
                "--interval",
                "0",
                "--questions",
                "A02,A17",
                "--billing-probe",
            ]
        )
        == 0
    )
    report_text = (tmp_path / "report.md").read_text(encoding="utf-8")
    lines = (tmp_path / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    assert "| flash-lite | 1/2 |" in report_text and "| live | 1/2 |" in report_text
    assert "billing probe" in report_text and "| 4 |" in report_text
