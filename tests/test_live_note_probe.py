"""Live note-timing probe: offline checks with a fake Live session. Fictional data."""

from __future__ import annotations

import asyncio
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "windows"))
import live_note_probe as probe


class _Session:
    """Transcribes after a few chunks; answers from any note seen before the end.

    With a tool configured it calls recall() at the end of speech and answers
    from the tool response."""

    def __init__(self, tool=False):
        self.sent = []
        self.chunks = 0
        self.notes = []
        self.tool = tool
        self._queue: asyncio.Queue = asyncio.Queue()
        self._ended = False

    async def send_client_content(self, *, turns, turn_complete):
        assert turn_complete is False
        self.notes.append(turns[0].parts[0].text)
        self.sent.append(("note", self.chunks))

    async def send_tool_response(self, *, function_responses):
        (response,) = function_responses
        assert response.name == "recall" and response.id == "call-1"
        self.notes.append(response.response["memory"])
        await self._answer()

    async def _answer(self):
        known = any("September" in note for note in self.notes)
        fact = "September" if known else "I don't know"
        await self._queue.put(_msg(audio=True, output_text=f"It came in {fact}."))
        await self._queue.put(_msg(turn_complete=True))

    async def send_realtime_input(self, *, audio):
        self.chunks += 1
        if self.chunks == 3:
            await self._queue.put(_msg(input_text="When did I"))
        silent = not any(audio.data)
        if silent and not self._ended:
            self._ended = True
            if self.tool:
                call = SimpleNamespace(
                    id="call-1",
                    name="recall",
                    args={"question": "When did I get my Jimny?"},
                )
                await self._queue.put(
                    SimpleNamespace(
                        tool_call=SimpleNamespace(function_calls=[call]),
                        server_content=None,
                    )
                )
                # Like the service: the tool-call turn ends with an empty
                # turn_complete before the answer turn starts.
                await self._queue.put(_msg(turn_complete=True))
            else:
                await self._answer()

    async def receive(self):
        # Like the SDK: one call yields messages until a turn or tool call ends.
        while True:
            message = await self._queue.get()
            yield message
            content = message.server_content
            if message.tool_call or (content and content.turn_complete):
                return


def _msg(*, input_text=None, output_text=None, audio=False, turn_complete=False):
    part = SimpleNamespace(inline_data=b"x" if audio else None)
    heard = SimpleNamespace(text=input_text) if input_text else None
    said = SimpleNamespace(text=output_text) if output_text else None
    return SimpleNamespace(
        tool_call=None,
        server_content=SimpleNamespace(
            input_transcription=heard,
            output_transcription=said,
            model_turn=SimpleNamespace(parts=[part]) if audio else None,
            interrupted=False,
            turn_complete=turn_complete,
        ),
    )


class _Connect:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


class _Client:
    def __init__(self):
        self.sessions = []
        self.aio = SimpleNamespace(live=SimpleNamespace(connect=self._connect))

    def _connect(self, *, model, config):
        assert model == probe.MODEL
        detection = config.realtime_input_config.automatic_activity_detection
        assert detection.silence_duration_ms == 800 and not detection.disabled
        tools = config.tools
        if tools:
            assert config.system_instruction == probe.TOOL_SYSTEM
            (declaration,) = tools[0].function_declarations
            assert declaration.name == "recall"
        session = _Session(tool=bool(tools))
        self.sessions.append(session)
        return _Connect(session)


def _wav(path: Path, seconds=0.3):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(probe.RATE)
        handle.writeframes(b"\x01\x00" * int(probe.RATE * seconds))


def test_probe_modes_and_report(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "TRAILING_SILENCE_S", 0.1)
    case = probe.CASES[0]
    _wav(tmp_path / f"{case.case_id}.wav")
    client = _Client()
    outcomes = asyncio.run(
        probe.run_all(client, tmp_path, pause_s=0, cases=(case,), modes=probe.MODES)
    )
    by_mode = {o.mode: o for o in outcomes}
    assert by_mode["none"].passed and "know" in by_mode["none"].answer
    during = by_mode["during"]
    assert during.passed and during.note_trigger == "first transcript"
    assert by_mode["before"].passed and by_mode["before"].note_at_s == 0.0
    tool = by_mode["tool"]
    assert tool.passed and tool.tool_called
    assert tool.tool_question == "When did I get my Jimny?"
    none, in_speech, before, with_tool = client.sessions
    assert none.notes == [] and in_speech.sent[0] == ("note", 3)
    assert before.sent[0] == ("note", 0)
    assert in_speech.notes[0].startswith(
        "[JARVIS memory note, not spoken by the owner]"
    )
    assert with_tool.sent == [] and len(with_tool.notes) == 1
    text = probe.report(outcomes)
    assert "| jimny | during | PASS |" in text and "- during: 1/1" in text
    assert "recall called in 1/1 tool sessions" in text
    assert tool.reply_after_tool_ms is not None and "after the recall call" in text
    assert probe.DEFAULT_MODES == ("none", "before", "tool")


def test_wrong_audio_format_is_refused(tmp_path):
    path = tmp_path / "x.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\0\0\0\0")
    try:
        probe.read_pcm(path)
    except ValueError as exc:
        assert "16 kHz" in str(exc)
    else:
        raise AssertionError("expected refusal")


def test_print_cases(capsys):
    assert probe.main(["--print-cases"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "jimny|When did I get my Jimny?" and len(lines) == 3
