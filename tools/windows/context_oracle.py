"""Experiment 1: the correct-evidence oracle.

Each question is asked with its gold evidence already supplied, so retrieval
is taken out of the picture: what remains is whether the answering model
reads the evidence correctly. Gemini Live receives the evidence exactly as the
planned context engine would deliver it, as client content with
``turn_complete=False`` before the owner's question. A billing probe asks four
questions in one Live session and records the provider's usage metadata per
turn, to settle whether earlier turns are billed again.

Owner-run on the owner's machine with the existing Gemini credential (free
tier by default), paced by ``--interval``. Fictional data only; the held-out owner
is skipped unless ``--include-heldout`` is given (phase 4 only).

  python context_oracle.py --out E:\\Jarvis\\Temp\\context-oracle
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from jarvis.context_eval.corpus import owners, render_evidence
from jarvis.context_eval.scorer import score
from jarvis.context_eval.stories import Owner, Question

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
    "question could mean more than one thing in memory, ask which one. Reply in the "
    "same language and script as the question, in one to three short sentences."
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

    async def ask(self, owner: Owner, question: Question):
        from google.genai import types

        contents = [
            types.Content(
                role="user", parts=[types.Part(text=render_evidence(owner, question))]
            )
        ]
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
    def _turns(owner: Owner, question: Question):
        from google.genai import types

        note = "[JARVIS memory note, not spoken by the owner]\n" + render_evidence(
            owner, question
        )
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

    async def ask(self, owner: Owner, question: Question):
        async with self._client.aio.live.connect(
            model=self.model, config=self._config()
        ) as session:
            await session.send_client_content(
                turns=self._turns(owner, question), turn_complete=False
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
                    turns=self._turns(owner, question), turn_complete=False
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
):
    results: list[Result] = []
    for name, backend in backends.items():
        for owner, question in items:
            attempt = 0
            while True:
                try:
                    answer, latency, first_audio, usage = await backend.ask(
                        owner, question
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
                )
            )
            print(
                f"{name:10s} {question.question_id} {'PASS' if results[-1].passed else 'FAIL'} "
                f"{latency:7.0f} ms  {answer[:70]!r}",
                flush=True,
            )
            await sleep(interval)
    return results


def _pct(values, q):
    values = sorted(v for v in values if v)
    if not values:
        return None
    return round(values[min(len(values) - 1, round(q * (len(values) - 1)))])


def report(results: list[Result], probe: list[dict] | None = None) -> str:
    lines = [
        "# Context memory oracle (experiment 1)",
        "",
        "Gold evidence supplied; retrieval removed. Fictional data. Deterministic scorer.",
        "",
    ]
    models = sorted({r.model for r in results})
    lines += [
        "| Model | Passed | Rate | Errors | Latency p50 ms | p95 ms | First audio p50 ms |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for model in models:
        rows = [r for r in results if r.model == model]
        ok = sum(r.passed for r in rows)
        errors = sum(1 for r in rows if r.error)
        lines.append(
            f"| {model} | {ok}/{len(rows)} | {ok / len(rows):.0%} | {errors} | "
            f"{_pct([r.latency_ms for r in rows], 0.5)} | {_pct([r.latency_ms for r in rows], 0.95)} | "
            f"{_pct([r.first_audio_ms for r in rows], 0.5)} |"
        )
    for key, label in (("category", "Category"), ("language", "Language")):
        lines += [
            "",
            f"## By {label.lower()}",
            "",
            f"| {label} | " + " | ".join(models) + " |",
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
            lines.append(
                f"- **{r.model} {r.question_id}** ({r.category}, {r.language}) "
                f"{'; '.join(r.reasons)}. Q: {r.question} A: {r.answer[:200]!r}"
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
    args = parser.parse_args(argv)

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
    only = {q.strip().upper() for q in args.questions.split(",") if q.strip()} or None
    items = list(selected_questions(args.split, args.include_heldout, only))
    print(f"Source: {Path(__file__).resolve()}", flush=True)
    print(
        f"{len(items)} questions x {len(backends)} models, {args.interval}s apart",
        flush=True,
    )
    results = asyncio.run(run(backends, items, interval=args.interval))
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
    (args.out / "report.md").write_text(report(results, probe), encoding="utf-8")
    print(f"Report: {args.out / 'report.md'}")
    rates = {
        m: statistics.mean(r.passed for r in results if r.model == m) for m in backends
    }
    print("Pass rates:", json.dumps({k: round(v, 3) for k, v in rates.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
