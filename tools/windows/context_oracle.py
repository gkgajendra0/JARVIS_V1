"""Context-memory experiments 1 and 2: answer from a memory note.

Experiment 1 (``--evidence gold``): each question is asked with its gold
evidence already supplied, so retrieval is out of the picture and what remains
is whether the answering model reads the evidence correctly.

Experiment 2 (``--evidence retrieved``): JARVIS finds the evidence itself. The
application-owned context engine (``jarvis.memory.context_engine``) searches the
owner's whole fictional archive, lexical plus, when the local Qwen3 embedding
model is available, meaning-based search; the report shows which needed lines
were found and which were missed, next to the answers.

Gemini Live receives the note exactly as the planned engine would deliver it,
as client content with ``turn_complete=False`` before the owner's question. An
optional billing probe asks four questions in one Live session and records the
provider's usage metadata per turn. ``--retrieval-only`` measures the search
alone and makes no provider call.

Owner-run on the owner's machine with the existing Gemini credential (free
tier by default), paced by ``--interval``. Fictional data only; the held-out owner
is skipped unless ``--include-heldout`` is given (phase 4 only).

  python context_oracle.py --out E:\\Jarvis\\Temp\\context-oracle --evidence retrieved
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from jarvis.context_eval.corpus import (
    build_archive,
    owners,
    render_evidence,
    scaled_archive,
)
from jarvis.context_eval.scorer import language_matches, score
from jarvis.context_eval.stories import ASKED_ON, CURRENT_FACTS, Owner, Question
from jarvis.memory.context_engine import ContextEngine, EngineSettings, Passage

MODELS = {
    "flash-lite": "gemini-3.5-flash-lite",
    "flash": "gemini-3.5-flash",
    "live": "gemini-3.8-live",
}

SYSTEM = (
    "You are JARVIS, the owner's personal voice assistant. Before each question you "
    "receive a memory note: things the owner told you earlier, verbatim, each with "
    "the date it was said. Rules: use the memory note for anything about the owner's "
    "life and never invent personal facts. Work out relative dates such as 'last "
    "week' or 'kal' from the date each thing was said, not from today. A later "
    "correction replaces an earlier statement; a plan that was 'maybe' stays maybe "
    "until the owner decides. Facts about other people are not the owner's. If the "
    "memory does not contain the answer, say plainly that you don't know. If the "
    "question could mean more than one thing in memory, ask which one. If something "
    "is still undecided, say so and name the options. When a question links two "
    "topics, combine what the memory says about both. Say dates the way people "
    "speak them (for example '17 December'), never as 2026-12-17, and call a day "
    "'yesterday' or 'kal' only if it really is the day before today. Language: "
    "answer in the language and script of the owner's question: Roman-script "
    "Hinglish gets Roman-script Hinglish, Devanagari Hindi gets Devanagari Hindi, "
    "English gets English, even if the memory note is in another language. One to "
    "three short sentences."
)


@dataclass
class Result:
    model: str
    question_id: str
    owner_id: str
    language: str
    category: str
    question: str
    answer: str
    passed: bool
    reasons: list[str]
    behaviour: str
    latency_ms: float
    first_audio_ms: float | None = None
    usage: dict = field(default_factory=dict)
    error: str | None = None
    language_ok: bool | None = None
    retrieval: dict | None = None


def _usage(meta) -> dict:
    if meta is None:
        return {}
    keys = (
        "prompt_token_count",
        "cached_content_token_count",
        "response_token_count",
        "candidates_token_count",
        "thoughts_token_count",
        "total_token_count",
    )
    out = {k: getattr(meta, k) for k in keys if getattr(meta, k, None) is not None}
    for name in ("prompt_tokens_details", "response_tokens_details"):
        details = getattr(meta, name, None) or []
        for item in details:
            modality = str(getattr(item, "modality", "")).rsplit(".", 1)[-1].lower()
            out[f"{name}.{modality}"] = getattr(item, "token_count", None)
    return out


class TextBackend:
    def __init__(self, client, model: str) -> None:
        self._client = client
        self.model = model

    async def ask(self, owner: Owner, question: Question, note: str):
        from google.genai import types

        contents = [types.Content(role="user", parts=[types.Part(text=note)])]
        contents.append(types.Content(role="model", parts=[types.Part(text="Noted.")]))
        for speaker, text in question.recent:
            role = "user" if speaker == "owner" else "model"
            contents.append(types.Content(role=role, parts=[types.Part(text=text)]))
        contents.append(
            types.Content(role="user", parts=[types.Part(text=question.text)])
        )
        started = time.perf_counter()
        response = await self._client.aio.models.generate_content(
            model=self.model,
            contents=contents,
            config=types.GenerateContentConfig(system_instruction=SYSTEM),
        )
        elapsed = (time.perf_counter() - started) * 1000
        return (
            (response.text or "").strip(),
            elapsed,
            None,
            _usage(response.usage_metadata),
        )


class LiveBackend:
    """Gemini Live with the evidence delivered before the question (no tools)."""

    def __init__(self, client, model: str, *, timeout: float = 30.0) -> None:
        self._client = client
        self.model = model
        self._timeout = timeout

    def _config(self):
        from google.genai import types

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=SYSTEM,
        )

    @staticmethod
    def _turns(question: Question, note: str):
        from google.genai import types

        note = "[JARVIS memory note, not spoken by the owner]\n" + note
        turns = [types.Content(role="user", parts=[types.Part(text=note)])]
        for speaker, text in question.recent:
            role = "user" if speaker == "owner" else "model"
            turns.append(types.Content(role=role, parts=[types.Part(text=text)]))
        return turns

    async def _answer(self, session, question_text: str, started: float):
        from google.genai import types

        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=question_text)]),
            turn_complete=True,
        )
        words: list[str] = []
        first_audio = None
        usage: dict = {}
        async for message in session.receive():
            if message.usage_metadata is not None:
                usage = _usage(message.usage_metadata)
            content = message.server_content
            if content is None:
                continue
            parts = content.model_turn.parts if content.model_turn is not None else None
            if first_audio is None and any(
                getattr(p, "inline_data", None) for p in parts or ()
            ):
                first_audio = (time.perf_counter() - started) * 1000
            if (
                content.output_transcription is not None
                and content.output_transcription.text
            ):
                words.append(content.output_transcription.text)
            if content.turn_complete:
                break
        return "".join(words).strip(), first_audio, usage

    async def ask(self, owner: Owner, question: Question, note: str):
        async with self._client.aio.live.connect(
            model=self.model, config=self._config()
        ) as session:
            await session.send_client_content(
                turns=self._turns(question, note), turn_complete=False
            )
            started = time.perf_counter()
            answer, first_audio, usage = await asyncio.wait_for(
                self._answer(session, question.text, started), self._timeout
            )
            elapsed = (time.perf_counter() - started) * 1000
        return answer, elapsed, first_audio, usage

    async def billing_probe(
        self, owner: Owner, questions: list[Question]
    ) -> list[dict]:
        """Several questions in ONE session; usage per turn shows what is re-billed."""

        rows = []
        async with self._client.aio.live.connect(
            model=self.model, config=self._config()
        ) as session:
            for number, question in enumerate(questions, start=1):
                await session.send_client_content(
                    turns=self._turns(question, render_evidence(owner, question)),
                    turn_complete=False,
                )
                started = time.perf_counter()
                answer, first_audio, usage = await asyncio.wait_for(
                    self._answer(session, question.text, started), self._timeout
                )
                rows.append(
                    {
                        "turn": number,
                        "question_id": question.question_id,
                        "answer_chars": len(answer),
                        "first_audio_ms": first_audio,
                        **usage,
                    }
                )
        return rows


class GoldNotes:
    """Experiment 1: the question's gold evidence, as written by the test."""

    label = "gold evidence supplied; retrieval removed"

    def note(self, owner: Owner, question: Question) -> tuple[str, dict | None]:
        return render_evidence(owner, question), None


class CachedEncoder:
    """Remembers vectors by text, so trying many settings encodes each once."""

    def __init__(self, encoder) -> None:
        self._encoder = encoder
        self._queries: dict[str, object] = {}
        self._documents: dict[str, object] = {}

    def encode_query(self, text: str):
        if text not in self._queries:
            self._queries[text] = self._encoder.encode_query(text)
        return self._queries[text]

    def encode_documents(self, texts):
        missing = [t for t in dict.fromkeys(texts) if t not in self._documents]
        if missing:
            for text, vector in zip(
                missing, self._encoder.encode_documents(missing), strict=True
            ):
                self._documents[text] = vector
        return tuple(self._documents[t] for t in texts)


class RetrievedNotes:
    """Experiment 2: the context engine searches the owner's whole archive."""

    def __init__(
        self,
        encoder=None,
        *,
        max_hits: int | None = None,
        settings: EngineSettings | None = None,
        facts: bool = True,
        archive=None,
    ) -> None:
        self._encoder = encoder
        self._max_hits = max_hits
        self._settings = settings or EngineSettings()
        self._facts = facts
        self._archive = archive or build_archive
        self._engines: dict[str, tuple[ContextEngine, dict[str, str | None]]] = {}

    @property
    def mode(self) -> str:
        return "lexical + meaning" if self._encoder is not None else "lexical only"

    @property
    def label(self) -> str:
        facts = "current owned-item facts at the top" if self._facts else "no facts"
        return (
            f"JARVIS retrieved the evidence itself ({self.mode}; "
            f"{self._settings.label()}; {facts})"
        )

    def _engine(self, owner: Owner):
        if owner.owner_id not in self._engines:
            turns = self._archive(owner)
            passages = [
                Passage(
                    t.turn_id, t.said_on, t.speaker, t.text, t.project, t.session_id
                )
                for t in turns
            ]
            kwargs = {"encoder": self._encoder, "settings": self._settings}
            if self._max_hits:
                kwargs["max_hits"] = self._max_hits
            self._engines[owner.owner_id] = (
                ContextEngine(passages, **kwargs),
                {t.turn_id: t.mention_id for t in turns},
            )
        return self._engines[owner.owner_id]

    def note(self, owner: Owner, question: Question) -> tuple[str, dict | None]:
        engine, mention_of = self._engine(owner)
        hits = engine.search(question.text, recent=question.recent)
        facts = CURRENT_FACTS.get(owner.owner_id, ()) if self._facts else ()
        found = sorted(
            {m for h in hits if (m := mention_of.get(h.passage.passage_id))}
            | {source for fact in facts for source in fact.sources}
        )
        needed = sorted(question.evidence)
        retrieval = {
            "mode": self.mode,
            "needed": needed,
            "found": found,
            "missing": sorted(set(needed) - set(found)),
            "complete": set(needed) <= set(found),
            "graded": question.expect != "abstain",
            "lines": len(hits),
        }
        note = ContextEngine.render_note(
            hits,
            owner_name=owner.name,
            today=ASKED_ON,
            question=question.text,
            current_facts=[fact.text for fact in facts],
        )
        return note, retrieval


def sweep_settings(dense: bool) -> list[EngineSettings]:
    """Settings tried by ``--sweep``; the default comes first and wins ties."""

    default = EngineSettings()
    grid = [default]
    for max_hits in (10, 12, 14):
        for hop in (0.5, 0.8):
            if not dense:
                grid.append(EngineSettings(max_hits=max_hits, hop_weight=hop))
                continue
            for weight in (0.5, 0.7, 1.0):
                for depth in (10, 20):
                    for synonyms in (False, True):
                        grid.append(
                            EngineSettings(
                                max_hits=max_hits,
                                hop_weight=hop,
                                dense_weight=weight,
                                dense_depth=depth,
                                dense_synonyms=synonyms,
                            )
                        )
    return list(dict.fromkeys(grid))


def sweep(encoder, items, *, facts: bool = True) -> tuple[EngineSettings, list[str]]:
    """Search-only comparison of settings; returns the best and a markdown table.

    Best = most answerable questions with every needed line; ties go to the
    earlier (default first, then fewer note lines) settings.
    """

    rows = []
    for settings in sweep_settings(encoder is not None):
        notes = RetrievedNotes(encoder, settings=settings, facts=facts)
        missed = []
        graded = 0
        for owner, question in items:
            _, retrieval = notes.note(owner, question)
            if retrieval["graded"]:
                graded += 1
                if not retrieval["complete"]:
                    missed.append(question.question_id)
        rows.append((settings, graded - len(missed), graded, missed))
    best = max(rows, key=lambda row: row[1])
    lines = [
        "",
        "## Settings sweep (search only, no provider call)",
        "",
        "| Complete | Settings | Missed |",
        "| --- | --- | --- |",
    ]
    for settings, complete, graded, missed in sorted(rows, key=lambda r: -r[1]):
        mark = " **chosen**" if settings == best[0] else ""
        lines.append(
            f"| {complete}/{graded}{mark} | {settings.label()} | {', '.join(missed)} |"
        )
    return best[0], lines


def scale_check(encoder, items, settings: EngineSettings, extra: int) -> list[str]:
    """Search-only check on archives with ``extra`` more unique lines per owner.

    Times include building the index (and embedding every line, if meaning
    search is on) and, per question, embedding the question; nothing is cached
    from the earlier runs.
    """

    fresh = (
        CachedEncoder(encoder._encoder)
        if isinstance(encoder, CachedEncoder)
        else encoder
    )
    notes = RetrievedNotes(
        fresh, settings=settings, archive=lambda owner: scaled_archive(owner, extra)
    )
    lines = [
        "",
        f"## Scale check: {extra:,} more lines per owner (search only)",
        "",
        "| Owner | Lines indexed | Build s | Search p50 ms | p95 ms | Complete |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    total = complete = 0
    misses: list[str] = []
    for owner in sorted({o for o, _ in items}, key=lambda o: o.owner_id):
        started = time.perf_counter()
        engine, _ = notes._engine(owner)
        build = time.perf_counter() - started
        timings = []
        done = graded = 0
        for item_owner, question in items:
            if item_owner is not owner:
                continue
            started = time.perf_counter()
            _, retrieval = notes.note(owner, question)
            timings.append((time.perf_counter() - started) * 1000)
            if retrieval["graded"]:
                graded += 1
                done += retrieval["complete"]
                if not retrieval["complete"]:
                    misses.append(
                        f"{question.question_id} (missing {', '.join(retrieval['missing'])})"
                    )
        total += graded
        complete += done
        lines.append(
            f"| {owner.owner_id} | {len(engine.passages):,} | {build:.1f} | "
            f"{_quantile(timings, 0.5):.1f} | {_quantile(timings, 0.95):.1f} | "
            f"{done}/{graded} |"
        )
    lines += [
        "",
        f"Complete at scale: {complete}/{total}. Missed: {', '.join(misses) or 'none'}.",
    ]
    return lines


def load_encoder(mode: str):
    """The local Qwen3 embedding model, or None with a reason.

    ``auto`` never downloads: it uses the model only if it is already in the
    local Hugging Face cache. ``on`` may download it (about 1.2 GB, once).
    """

    if mode == "off":
        return None, "meaning search off"
    if mode == "auto":
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        import torch

        from jarvis.memory.retrieval_models import Qwen3EmbeddingEncoder

        device = "cuda" if torch.cuda.is_available() else "cpu"
        encoder = CachedEncoder(Qwen3EmbeddingEncoder(device=device))
        encoder.encode_query("probe")
    except Exception as exc:
        if mode == "on":
            raise
        return (
            None,
            f"meaning model unavailable ({type(exc).__name__}: {str(exc)[:120]})",
        )
    return encoder, f"meaning model loaded on {device}"


def selected_questions(split: str, include_heldout: bool, only: set[str] | None):
    for owner in owners():
        if owner.split == "heldout" and not include_heldout:
            continue
        if (
            split != "all"
            and owner.split != split
            and not (include_heldout and owner.split == "heldout")
        ):
            continue
        for question in owner.questions:
            if only and question.question_id not in only:
                continue
            yield owner, question


async def run(
    backends: dict,
    items: list,
    *,
    interval: float,
    retries: int = 2,
    sleep=asyncio.sleep,
    notes=None,
):
    notes = notes or GoldNotes()
    prepared = {q.question_id: notes.note(owner, q) for owner, q in items}
    results: list[Result] = []
    for name, backend in backends.items():
        for owner, question in items:
            note, retrieval = prepared[question.question_id]
            attempt = 0
            while True:
                try:
                    answer, latency, first_audio, usage = await backend.ask(
                        owner, question, note
                    )
                    error = None
                    break
                except Exception as exc:  # noqa: BLE001 - recorded, run continues
                    attempt += 1
                    if attempt > retries:
                        answer, latency, first_audio, usage = "", 0.0, None, {}
                        error = f"{type(exc).__name__}: {str(exc)[:160]}"
                        break
                    await sleep(interval * 4 * attempt)
            verdict = score(question, answer)
            results.append(
                Result(
                    name,
                    question.question_id,
                    owner.owner_id,
                    question.language,
                    question.category,
                    question.text,
                    answer,
                    verdict.passed and error is None,
                    verdict.reasons + ([error] if error else []),
                    verdict.behaviour,
                    round(latency, 1),
                    round(first_audio, 1) if first_audio else None,
                    usage,
                    error,
                    language_matches(question, answer) if answer else None,
                    retrieval,
                )
            )
            print(
                f"{name:10s} {question.question_id} {'PASS' if results[-1].passed else 'FAIL'} "
                f"{latency:7.0f} ms  {answer[:70]!r}",
                flush=True,
            )
            await sleep(interval)
    return results


def _quantile(values, q) -> float:
    values = sorted(values)
    if not values:
        return 0.0
    return values[min(len(values) - 1, round(q * (len(values) - 1)))]


def _pct(values, q):
    values = sorted(v for v in values if v)
    if not values:
        return None
    return round(values[min(len(values) - 1, round(q * (len(values) - 1)))])


def retrieval_lines(retrievals: list[tuple[str, str, dict]]) -> list[str]:
    """Markdown for the search alone: (question_id, question, retrieval)."""

    graded = [(qid, q, r) for qid, q, r in retrievals if r and r["graded"]]
    if not graded:
        return []
    complete = sum(r["complete"] for _, _, r in graded)
    lines = [
        "",
        f"## Retrieval ({graded[0][2]['mode']})",
        "",
        (
            f"All needed lines found for {complete}/{len(graded)} answerable questions "
            "(questions that expect 'I don't know' are not graded here)."
        ),
        "",
    ]
    for qid, question, r in graded:
        if not r["complete"]:
            lines.append(
                f"- **{qid}** missing {', '.join(r['missing'])} "
                f"(found {len(r['found'])} of {len(r['needed'])}). Q: {question}"
            )
    return lines


def report(
    results: list[Result],
    probe: list[dict] | None = None,
    *,
    label: str = "gold evidence supplied; retrieval removed",
) -> str:
    lines = [
        "# Context memory oracle",
        "",
        f"Evidence: {label}. Fictional data. Deterministic scorer.",
        "",
    ]
    models = sorted({r.model for r in results})
    lines += [
        (
            "| Model | Passed | Rate | Errors | Language kept | Latency p50 ms | p95 ms "
            "| First audio p50 ms |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for model in models:
        rows = [r for r in results if r.model == model]
        ok = sum(r.passed for r in rows)
        errors = sum(1 for r in rows if r.error)
        answered = [r for r in rows if r.language_ok is not None]
        kept = sum(bool(r.language_ok) for r in answered)
        lines.append(
            f"| {model} | {ok}/{len(rows)} | {ok / len(rows):.0%} | {errors} | "
            f"{kept}/{len(answered)} | "
            f"{_pct([r.latency_ms for r in rows], 0.5)} | {_pct([r.latency_ms for r in rows], 0.95)} | "
            f"{_pct([r.first_audio_ms for r in rows], 0.5)} |"
        )
    first_model = models[0] if models else None
    lines += retrieval_lines(
        [
            (r.question_id, r.question, r.retrieval)
            for r in results
            if r.model == first_model and r.retrieval
        ]
    )
    for key, heading in (("category", "Category"), ("language", "Language")):
        lines += [
            "",
            f"## By {heading.lower()}",
            "",
            f"| {heading} | " + " | ".join(models) + " |",
            "| --- | " + " | ".join("---" for _ in models) + " |",
        ]
        for value in sorted({getattr(r, key) for r in results}):
            cells = []
            for model in models:
                rows = [
                    r for r in results if r.model == model and getattr(r, key) == value
                ]
                cells.append(
                    f"{sum(r.passed for r in rows)}/{len(rows)}" if rows else "-"
                )
            lines.append(f"| {value} | " + " | ".join(cells) + " |")
    lines += ["", "## Failures", ""]
    for r in results:
        if not r.passed:
            searched = ""
            if r.retrieval and r.retrieval["graded"]:
                searched = (
                    " Search found every needed line."
                    if r.retrieval["complete"]
                    else f" Search missed {', '.join(r.retrieval['missing'])}."
                )
            lines.append(
                f"- **{r.model} {r.question_id}** ({r.category}, {r.language}) "
                f"{'; '.join(r.reasons)}.{searched} Q: {r.question} A: {r.answer[:200]!r}"
            )
    lines += ["", "## Language not kept", ""]
    for r in results:
        if r.language_ok is False:
            lines.append(
                f"- {r.model} {r.question_id} (asked in {r.language}): {r.answer[:90]!r}"
            )
    if probe:
        lines += [
            "",
            "## Live billing probe (one session, several questions)",
            "",
            "If prompt tokens grow turn by turn, earlier turns are billed again.",
            "",
            "| Turn | Question | Prompt tokens | Cached | Response tokens | Total |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for row in probe:
            lines.append(
                f"| {row.get('turn')} | {row.get('question_id')} | {row.get('prompt_token_count')} | "
                f"{row.get('cached_content_token_count')} | {row.get('response_token_count')} | "
                f"{row.get('total_token_count')} |"
            )
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--models", default="flash-lite,flash,live")
    parser.add_argument("--split", default="dev", choices=("dev", "all"))
    parser.add_argument("--include-heldout", action="store_true")
    parser.add_argument("--questions", default="")
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--billing-probe", action="store_true")
    parser.add_argument("--evidence", default="gold", choices=("gold", "retrieved"))
    parser.add_argument("--dense", default="auto", choices=("auto", "on", "off"))
    parser.add_argument(
        "--sweep",
        action="store_true",
        help="try search settings first (no provider call) and use the best",
    )
    parser.add_argument(
        "--scale",
        type=int,
        default=0,
        help="also time the search with this many extra lines per owner",
    )
    parser.add_argument(
        "--no-facts",
        action="store_true",
        help="leave the current owned-item facts out of the note",
    )
    parser.add_argument(
        "--retrieval-only",
        action="store_true",
        help="measure the search alone; no provider call",
    )
    args = parser.parse_args(argv)
    print(f"Source: {Path(__file__).resolve()}", flush=True)
    only = {q.strip().upper() for q in args.questions.split(",") if q.strip()} or None
    items = list(selected_questions(args.split, args.include_heldout, only))
    notes = GoldNotes()
    sweep_lines: list[str] = []
    if args.evidence == "retrieved" or args.retrieval_only:
        encoder, why = load_encoder(args.dense)
        print(f"Context engine: {why}", flush=True)
        settings = EngineSettings()
        if args.sweep:
            settings, sweep_lines = sweep(encoder, items, facts=not args.no_facts)
            print("\n".join(sweep_lines[:9]), flush=True)
            print(f"Chosen: {settings.label()}", flush=True)
        notes = RetrievedNotes(encoder, settings=settings, facts=not args.no_facts)
        if args.scale > 0:
            print(f"Scale check: {args.scale:,} more lines per owner...", flush=True)
            scale_lines = scale_check(encoder, items, settings, args.scale)
            print("\n".join(scale_lines), flush=True)
            sweep_lines = sweep_lines + scale_lines
    if args.retrieval_only:
        return _retrieval_only(notes, items, args.out, sweep_lines)

    from google import genai

    from jarvis.ai_provider import require_provider_api_key

    client = genai.Client(
        api_key=require_provider_api_key("gemini", purpose="context oracle")
    )
    backends = {}
    for name in [m.strip() for m in args.models.split(",") if m.strip()]:
        model = MODELS.get(name, name)
        backends[name] = (
            LiveBackend(client, model)
            if "live" in model
            else TextBackend(client, model)
        )
    print(
        f"{len(items)} questions x {len(backends)} models, {args.interval}s apart; "
        f"evidence: {notes.label}",
        flush=True,
    )
    results = asyncio.run(run(backends, items, interval=args.interval, notes=notes))
    probe = None
    if args.billing_probe:
        live = next((b for b in backends.values() if isinstance(b, LiveBackend)), None)
        if live is not None:
            owner = owners("dev")[0]
            try:
                probe = asyncio.run(
                    live.billing_probe(owner, list(owner.questions[:4]))
                )
            except Exception as exc:  # noqa: BLE001
                probe = [
                    {"turn": "-", "question_id": f"probe failed: {type(exc).__name__}"}
                ]
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "results.jsonl").open("w", encoding="utf-8") as handle:
        for r in results:
            handle.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
    (args.out / "report.md").write_text(
        report(results, probe, label=notes.label) + "\n".join(sweep_lines) + "\n",
        encoding="utf-8",
    )
    print(f"Report: {args.out / 'report.md'}")
    rates = {
        m: statistics.mean(r.passed for r in results if r.model == m) for m in backends
    }
    print("Pass rates:", json.dumps({k: round(v, 3) for k, v in rates.items()}))
    return 0


def _retrieval_only(notes, items, out: Path, sweep_lines=()) -> int:
    retrievals = []
    for owner, question in items:
        _, retrieval = notes.note(owner, question)
        retrievals.append((question.question_id, question.text, retrieval))
        if retrieval["graded"]:
            state = "FOUND" if retrieval["complete"] else "MISS "
            print(
                f"{state} {question.question_id} missing={retrieval['missing']} "
                f"{question.text}",
                flush=True,
            )
    text = "\n".join(
        ["# Context engine search (no provider call)", "", f"Evidence: {notes.label}."]
        + retrieval_lines(retrievals)
        + list(sweep_lines)
    )
    out.mkdir(parents=True, exist_ok=True)
    (out / "retrieval.md").write_text(text + "\n", encoding="utf-8")
    graded = [r for _, _, r in retrievals if r["graded"]]
    print(
        f"Retrieval complete: {sum(r['complete'] for r in graded)}/{len(graded)}; "
        f"report: {out / 'retrieval.md'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
