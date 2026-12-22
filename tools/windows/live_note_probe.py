"""Live note-timing probe: does Gemini Live use a memory note sent while the owner speaks?

Daily JARVIS lets Gemini Live end the owner's turn itself (automatic activity
detection, 800 ms of silence). The context engine can only search once the
owner's words start arriving as input transcription, so its note reaches the
model while the owner is still speaking. This probe measures whether the
answer uses a note delivered at that moment.

Each case is a spoken question (a WAV made by Windows text-to-speech) and a
fictional memory note. Three modes per case, each in a fresh Live session:

- ``none``: no note (control; the model should not know the answer);
- ``during``: the note is sent with ``turn_complete=False`` as soon as the
  first input transcription arrives, while the audio is still streaming;
- ``before``: the note is sent before the audio starts (the best case);
- ``tool``: no note up front; the model has one tool, ``recall(question)``,
  and is told to call it for any question about the owner's life; the probe
  answers it with the same note (the context engine's role in production).

Owner run 1 (21 Dec, eb06b43b): ``during`` 0/3 because the input
transcription arrived about 2 s after the speech ended, after the reply had
started; ``before`` 3/3; ``none`` invented "light gray ceramic tiles" once.
Default modes are now none, before and tool.

Live settings match daily JARVIS: AUDIO replies, input and output
transcription, automatic activity detection with low start/end sensitivity,
300 ms prefix padding and 800 ms end silence, start-of-activity interrupts.

Owner-run with the existing Gemini credential; fictional data only.

  python live_note_probe.py --audio-dir <dir with case WAVs> --out <dir>
  python live_note_probe.py --print-cases
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path

MODEL = "gemini-3.8-live"
RATE = 16_000
CHUNK_MS = 20
TRAILING_SILENCE_S = 2.0
ANSWER_TIMEOUT_S = 25.0
MODES = ("none", "during", "before", "tool")
DEFAULT_MODES = ("none", "before", "tool")

TOOL_SYSTEM = (
    "You are JARVIS, the owner's voice assistant. Before answering any question "
    "about the owner's own life (their things, people, plans, preferences, past), "
    "first call recall with the owner's question, and answer only from what it "
    "returns. Never invent personal facts: if recall has nothing, say you don't "
    "know. One or two short sentences, in the owner's language."
)

SYSTEM = (
    "You are JARVIS, the owner's voice assistant. A memory note may be added to "
    "the conversation, marked as not spoken by the owner. Answer from that note "
    "when it is relevant. Never invent personal facts: if you do not know, say "
    "you don't know. One or two short sentences, in the owner's language."
)


@dataclass(frozen=True)
class Case:
    case_id: str
    spoken: str
    note_lines: tuple[str, ...]
    expect: tuple[str, ...]


CASES = (
    Case(
        "jimny",
        "When did I get my Jimny?",
        (
            "said on 2026-10-24: Bhai finally maine Jimny le li! October mein delivery mili.",
            (
                "said on 2026-11-02: Arre maine galat bola tha, Jimny September mein "
                "aayi thi, October mein nahi."
            ),
        ),
        ("september",),
    ),
    Case(
        "birthday",
        "When is my sister's birthday?",
        ("said on 2026-11-20: Meri behen Neha ka birthday 4 March ko hai.",),
        ("march",),
    ),
    Case(
        "tiles",
        "Which tiles are we putting in the bathroom?",
        (
            (
                "said on 2026-12-10: Bathroom ki tiles ke liye do options hain, "
                "Italian marble ya ceramic, abhi decide nahi kiya."
            ),
            "said on 2026-12-12: Italian marble bahut mehenga hai, woh nahi lenge.",
        ),
        ("ceramic",),
    ),
)


def note_for(case: Case) -> str:
    lines = [
        "[JARVIS memory note, not spoken by the owner]",
        (
            "Today is 2026-12-20. Memory: things the owner told JARVIS earlier, "
            "verbatim, with the date each was said."
        ),
        *(f"- {line}" for line in case.note_lines),
        "Reply language: the owner asked in English; answer in English.",
    ]
    return "\n".join(lines)


@dataclass
class Outcome:
    case_id: str
    mode: str
    passed: bool
    answer: str = ""
    heard: str = ""
    audio_s: float = 0.0
    note_at_s: float | None = None  # seconds after audio start
    note_trigger: str = ""
    first_transcript_s: float | None = None
    first_reply_audio_s: float | None = None
    reply_after_speech_end_ms: float | None = None
    tool_called: bool | None = None
    tool_at_s: float | None = None
    tool_question: str = ""
    reply_after_tool_ms: float | None = None
    interrupted: bool = False
    error: str | None = None
    events: list[str] = field(default_factory=list)


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wav:
        if (
            wav.getframerate() != RATE
            or wav.getnchannels() != 1
            or wav.getsampwidth() != 2
        ):
            raise ValueError(f"{path.name}: need 16 kHz, mono, 16-bit PCM")
        return wav.readframes(wav.getnframes())


def recall_tool():
    from google.genai import types

    return types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="recall",
                description=(
                    "Look up what the owner told JARVIS before. Call it for every "
                    "question about the owner's own life."
                ),
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "question": types.Schema(
                            type=types.Type.STRING,
                            description="The owner's question, in their words.",
                        )
                    },
                    required=["question"],
                ),
            )
        ]
    )


def live_config(mode: str = "none"):
    from google.genai import types

    tool = mode == "tool"
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=TOOL_SYSTEM if tool else SYSTEM,
        tools=[recall_tool()] if tool else None,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_LOW,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                prefix_padding_ms=300,
                silence_duration_ms=800,
            ),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
        ),
    )


async def run_case(client, case: Case, mode: str, pcm: bytes, *, clock=time.monotonic):
    from google.genai import types

    outcome = Outcome(case.case_id, mode, False, audio_s=len(pcm) / (RATE * 2))
    note = types.Content(role="user", parts=[types.Part(text=note_for(case))])
    send_lock = asyncio.Lock()
    first_transcript = asyncio.Event()
    done = asyncio.Event()
    start = None
    speech_end = None
    answer: list[str] = []
    heard: list[str] = []

    def at():
        return round(clock() - start, 3) if start is not None else 0.0

    async def send_note(trigger):
        async with send_lock:
            await session.send_client_content(turns=[note], turn_complete=False)
        outcome.note_at_s = at()
        outcome.note_trigger = trigger
        outcome.events.append(f"{at():.2f}s note sent ({trigger})")

    async def answer_tool(call):
        responses = []
        for fc in call.function_calls or ():
            outcome.tool_called = True
            outcome.tool_at_s = at()
            outcome.tool_question = str((fc.args or {}).get("question", ""))
            outcome.events.append(f"{at():.2f}s recall({outcome.tool_question!r})")
            responses.append(
                types.FunctionResponse(
                    id=fc.id, name=fc.name, response={"memory": note_for(case)}
                )
            )
        if responses:
            async with send_lock:
                await session.send_tool_response(function_responses=responses)

    async def receive():
        # The SDK's receive() stops at the end of each model turn (a tool call
        # ends one too), so listen again until the answer's turn is complete.
        while not done.is_set():
            async for message in session.receive():
                if message.tool_call:
                    await answer_tool(message.tool_call)
                    continue
                content = message.server_content
                if content is None:
                    continue
                if content.input_transcription and content.input_transcription.text:
                    heard.append(content.input_transcription.text)
                    if not first_transcript.is_set():
                        outcome.first_transcript_s = at()
                        outcome.events.append(f"{at():.2f}s first transcript")
                        first_transcript.set()
                if content.output_transcription and content.output_transcription.text:
                    answer.append(content.output_transcription.text)
                if (
                    content.model_turn
                    and content.model_turn.parts
                    and outcome.first_reply_audio_s is None
                    and any(p.inline_data for p in content.model_turn.parts)
                ):
                    outcome.first_reply_audio_s = at()
                    outcome.events.append(f"{at():.2f}s first reply audio")
                if content.interrupted:
                    outcome.interrupted = True
                    outcome.events.append(f"{at():.2f}s interrupted")
                if content.turn_complete:
                    outcome.events.append(f"{at():.2f}s turn complete")
                    spoke = bool(answer) or outcome.first_reply_audio_s is not None
                    if mode == "tool" and not spoke:
                        continue  # the tool-call turn; the answer comes next
                    done.set()
                    return

    if mode == "tool":
        outcome.tool_called = False
    async with client.aio.live.connect(
        model=MODEL, config=live_config(mode)
    ) as session:
        receiver = asyncio.create_task(receive())
        try:
            if mode == "before":
                start = clock()
                await send_note("before audio")
            step = RATE * 2 * CHUNK_MS // 1000
            start = start if start is not None else clock()
            note_sent = mode != "during"
            for offset in range(0, len(pcm), step):
                if not note_sent and first_transcript.is_set():
                    await send_note("first transcript")
                    note_sent = True
                async with send_lock:
                    await session.send_realtime_input(
                        audio=types.Blob(
                            data=pcm[offset : offset + step],
                            mime_type=f"audio/pcm;rate={RATE}",
                        )
                    )
                await asyncio.sleep(CHUNK_MS / 1000)
            speech_end = at()
            outcome.events.append(f"{speech_end:.2f}s speech end")
            silence = b"\0" * step
            for _ in range(int(TRAILING_SILENCE_S * 1000 / CHUNK_MS)):
                if not note_sent and first_transcript.is_set():
                    await send_note("first transcript (after speech)")
                    note_sent = True
                if done.is_set():
                    break
                async with send_lock:
                    await session.send_realtime_input(
                        audio=types.Blob(
                            data=silence, mime_type=f"audio/pcm;rate={RATE}"
                        )
                    )
                await asyncio.sleep(CHUNK_MS / 1000)
            await asyncio.wait_for(done.wait(), timeout=ANSWER_TIMEOUT_S)
        finally:
            receiver.cancel()
    outcome.answer = " ".join("".join(answer).split())
    outcome.heard = " ".join("".join(heard).split())
    if outcome.first_reply_audio_s is not None and outcome.tool_at_s is not None:
        outcome.reply_after_tool_ms = round(
            (outcome.first_reply_audio_s - outcome.tool_at_s) * 1000
        )
    if outcome.first_reply_audio_s is not None and speech_end is not None:
        outcome.reply_after_speech_end_ms = round(
            (outcome.first_reply_audio_s - speech_end) * 1000
        )
    text = outcome.answer.casefold()
    found = any(word in text for word in case.expect)
    # The control passes when the model does not produce the note's answer.
    outcome.passed = (not found) if mode == "none" else found
    if mode == "tool":
        outcome.passed = outcome.passed and bool(outcome.tool_called)
    return outcome


async def run_all(
    client, audio_dir: Path, *, pause_s: float, modes=DEFAULT_MODES, cases=CASES
):
    outcomes = []
    for case in cases:
        pcm = read_pcm(audio_dir / f"{case.case_id}.wav")
        for mode in modes:
            try:
                outcome = await run_case(client, case, mode, pcm)
            except Exception as exc:  # noqa: BLE001 - recorded and reported
                outcome = Outcome(
                    case.case_id, mode, False, error=f"{type(exc).__name__}: {exc}"
                )
            outcomes.append(outcome)
            print(
                f"{case.case_id:9} {mode:7} {'PASS' if outcome.passed else 'FAIL'} "
                f"note@{outcome.note_at_s} audio={outcome.audio_s:.1f}s "
                f"reply+{outcome.reply_after_speech_end_ms}ms "
                + (f"tool={outcome.tool_called} " if outcome.mode == "tool" else "")
                + f"{outcome.answer[:70]!r}"
                + (f" ERROR {outcome.error}" if outcome.error else ""),
                flush=True,
            )
            await asyncio.sleep(pause_s)
    return outcomes


def report(outcomes) -> str:
    lines = [
        "# Live note-timing probe",
        "",
        f"Model {MODEL}; automatic activity detection, 800 ms end silence (as daily JARVIS).",
        "Control (`none`) passes when the answer does NOT contain the note's fact.",
        "",
        (
            "| Case | Mode | Result | Note sent at s (trigger) | Tool called | Audio s "
            "| Reply after speech end ms | Answer |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for o in outcomes:
        note = f"{o.note_at_s} ({o.note_trigger})" if o.note_at_s is not None else "-"
        lines.append(
            f"| {o.case_id} | {o.mode} | {'PASS' if o.passed else 'FAIL'} | {note} | "
            f"{'-' if o.tool_called is None else o.tool_called} | "
            f"{o.audio_s:.1f} | {o.reply_after_speech_end_ms} | "
            f"{(o.error or o.answer)[:120]} |"
        )
    for mode in MODES:
        rows = [o for o in outcomes if o.mode == mode]
        if mode == "tool" and rows:
            called = sum(bool(o.tool_called) for o in rows)
            lines.append("")
            lines.append(f"- recall called in {called}/{len(rows)} tool sessions")
            waits = sorted(
                o.reply_after_tool_ms for o in rows if o.reply_after_tool_ms is not None
            )
            if waits:
                lines.append(
                    f"- reply audio after the recall call: median {waits[len(waits) // 2]} ms, "
                    f"max {waits[-1]} ms"
                )
        if rows:
            lines.append("")
            lines.append(f"- {mode}: {sum(o.passed for o in rows)}/{len(rows)}")
    lines += ["", "## Timelines", ""]
    for o in outcomes:
        lines.append(
            f"- {o.case_id}/{o.mode}: heard {o.heard!r}; " + "; ".join(o.events)
        )
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--audio-dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--pause", type=float, default=4.0)
    parser.add_argument("--print-cases", action="store_true")
    parser.add_argument("--modes", default=",".join(DEFAULT_MODES))
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args(argv)
    if args.print_cases:
        for case in CASES:
            print(f"{case.case_id}|{case.spoken}")
        return 0
    if args.audio_dir is None or args.out is None:
        parser.error("--audio-dir and --out are required")
    print(f"Source: {Path(__file__).resolve()}", flush=True)
    from google import genai

    from jarvis.ai_provider import require_provider_api_key

    client = genai.Client(
        api_key=require_provider_api_key("gemini", purpose="live note probe")
    )
    modes = tuple(m for m in args.modes.split(",") if m in MODES)
    outcomes = asyncio.run(
        run_all(
            client,
            args.audio_dir,
            pause_s=args.pause,
            modes=modes,
            cases=CASES * args.repeat,
        )
    )
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "results.jsonl").open("w", encoding="utf-8") as handle:
        for outcome in outcomes:
            handle.write(json.dumps(asdict(outcome), ensure_ascii=False) + "\n")
    (args.out / "report.md").write_text(report(outcomes), encoding="utf-8")
    summary = {m: sum(o.passed for o in outcomes if o.mode == m) for m in modes}
    print(f"Report: {args.out / 'report.md'}\nPassed by mode: {json.dumps(summary)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
