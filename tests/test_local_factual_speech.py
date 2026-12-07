"""No real voice, OS process, cloud provider, file or device in these tests."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from jarvis.memory.context_response_claims import PreparedFactualText
from jarvis.voice import local_factual_speech as speech


class Pipe:
    def __init__(self):
        self.payload = b""
        self.closed = False

    def write(self, data):
        self.payload += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class Process:
    def __init__(self, chunks):
        self.stdin = Pipe()
        self.stdout = SimpleNamespace(read=self.read)
        self.chunks = iter(chunks)
        self.returncode = None
        self.killed = False

    async def read(self, _):
        return next(self.chunks, b"")

    async def wait(self):
        self.returncode = -1 if self.killed else 0
        return self.returncode

    async def communicate(self):
        await self.wait()
        return b"", None

    def kill(self):
        self.killed = True


def _prepared():
    return PreparedFactualText("Fictional private fact.", 1, False)


def _install(monkeypatch, process):
    invocations = []

    async def spawn(*args, **kwargs):
        invocations.append((args, kwargs))
        return process

    monkeypatch.setattr(speech.shutil, "which", lambda _: "powershell.exe")
    monkeypatch.setattr(speech.asyncio, "create_subprocess_exec", spawn)
    return invocations


async def _current():
    return True


@pytest.mark.asyncio
async def test_only_fixed_command_and_private_stdin(monkeypatch):
    process = Process([b"\x01\x00", b"\x02\x00"])
    invocations = _install(monkeypatch, process)
    prepared = _prepared()
    result = await speech.synthesize_local_factual_text(
        prepared, voice="Fictional installed voice", current=_current
    )
    assert result.data == b"\x01\x00\x02\x00"
    assert result.sample_rate == 24000
    assert prepared.text not in repr(result)
    ((args, kwargs),) = invocations
    assert prepared.text not in repr(args)
    assert "Fictional installed voice" not in repr(args)
    assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
    assert json.loads(process.stdin.payload) == {
        "voice": "Fictional installed voice",
        "text": prepared.text,
    }
    assert process.stdin.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked_at", [1, 2])
async def test_revocation_never_returns_pcm(monkeypatch, revoked_at):
    process = Process([b"\x01\x00"])
    invocations = _install(monkeypatch, process)
    checks = 0

    async def current():
        nonlocal checks
        checks += 1
        return checks < revoked_at

    with pytest.raises(PermissionError):
        await speech.synthesize_local_factual_text(
            _prepared(), voice="Fictional voice", current=current
        )
    assert bool(invocations) is (revoked_at == 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("chunks", [[b""], [b"x"], [b"012345"]])
async def test_invalid_or_oversized_pcm_is_rejected(monkeypatch, chunks):
    process = Process(chunks)
    _install(monkeypatch, process)
    monkeypatch.setattr(speech, "MAX_PCM_BYTES", 4)
    with pytest.raises(RuntimeError, match="Local factual synthesis unavailable"):
        await speech.synthesize_local_factual_text(
            _prepared(), voice="Fictional voice", current=_current
        )
    if chunks == [b"012345"]:
        assert process.killed


@pytest.mark.asyncio
async def test_cancelled_synthesis_kills_child(monkeypatch):
    process = Process([])
    started = asyncio.Event()

    async def read(_):
        started.set()
        await asyncio.Event().wait()

    process.stdout.read = read
    _install(monkeypatch, process)
    task = asyncio.create_task(
        speech.synthesize_local_factual_text(
            _prepared(), voice="Fictional voice", current=_current
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.killed
