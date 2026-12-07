"""Bounded local synthesis preparation for protected factual scripts.

This module owns no playback device, native response routing or read authority.
Only an explicitly approved installed voice may be used. The caller must
provide currentness checks and arbitrate output before any resulting PCM is
played. No cloud TTS, temporary WAV, private command-line argument or fallback.
"""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from dataclasses import dataclass

from jarvis.memory.context_response_claims import PreparedFactualText

SAMPLE_RATE = 24_000
MAX_SCRIPT_BYTES = 4000
MAX_PCM_BYTES = SAMPLE_RATE * 2 * 30
SYNTHESIS_TIMEOUT = 10.0

# Fixed code only. Private script and selected voice travel on stdin, never
# in a command argument, filesystem path, or subprocess diagnostics.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$reader = [IO.StreamReader]::new(
    [Console]::OpenStandardInput(), [Text.UTF8Encoding]::new($false, $true)
)
$inputData = $reader.ReadToEnd() | ConvertFrom-Json
$synth = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$buffer = [IO.MemoryStream]::new()
try {
    $voices = @($synth.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Name -ceq $inputData.voice
    })
    if ($voices.Count -ne 1) { throw 'Approved voice unavailable' }
    $synth.SelectVoice($inputData.voice)
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(
        24000,
        [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono
    )
    $synth.SetOutputToAudioStream($buffer, $format)
    $synth.Speak([string]$inputData.text)
    $synth.SetOutputToNull()
    $pcm = $buffer.ToArray()
    if ($pcm.Length -eq 0 -or $pcm.Length -gt 1440000) {
        throw 'Unsupported audio size'
    }
    $stdout = [Console]::OpenStandardOutput()
    $stdout.Write($pcm, 0, $pcm.Length)
    $stdout.Flush()
} finally {
    $synth.Dispose()
    $buffer.Dispose()
    $reader.Dispose()
}
"""
_COMMAND = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")


@dataclass(frozen=True, repr=False)
class PreparedLocalPcm:
    """In-memory mono signed 16-bit PCM; not a playback receipt."""

    data: bytes
    sample_rate: int = SAMPLE_RATE


async def _exchange(process, payload):
    process.stdin.write(payload)
    await process.stdin.drain()
    process.stdin.close()
    pcm = bytearray()
    while True:
        chunk = await process.stdout.read(64 * 1024)
        if not chunk:
            break
        pcm.extend(chunk)
        if len(pcm) > MAX_PCM_BYTES:
            raise RuntimeError("Local factual audio exceeds bound")
    if await process.wait() != 0 or not pcm or len(pcm) % 2:
        raise RuntimeError("Local factual synthesis failed")
    return bytes(pcm)


async def _stop(process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        # Drain discarded pipe data after kill before reaping; waiting on a
        # subprocess with a full stdout pipe can otherwise deadlock.
        await process.communicate()


async def synthesize_local_factual_text(
    prepared: PreparedFactualText, *, voice: str, current
) -> PreparedLocalPcm:
    """Prepare PCM using Windows System.Speech without any device access.

    Voice selection must come from the reviewed local configuration, never
    the model. An unavailable voice is a failure, not permission to switch
    provider. The caller must cancel this coroutine when the request ends
    and independently check currentness/ownership throughout playback.
    """
    if (
        not isinstance(prepared, PreparedFactualText)
        or prepared.claim_count <= 0
        or not prepared.text.strip()
        or len(prepared.text.encode("utf-8")) > MAX_SCRIPT_BYTES
        or not isinstance(voice, str)
        or not voice.strip()
        or len(voice.encode("utf-8")) > 512
    ):
        raise ValueError("Invalid local factual speech input")
    if not await current():
        raise PermissionError("Factual speech request is no longer current")
    executable = shutil.which("powershell.exe")
    if executable is None:
        raise RuntimeError("Windows local factual synthesis unavailable")
    payload = json.dumps(
        {"voice": voice, "text": prepared.text}, ensure_ascii=False
    ).encode("utf-8")
    try:
        process = await asyncio.create_subprocess_exec(
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            _COMMAND,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise RuntimeError("Local factual synthesis unavailable") from None
    try:
        async with asyncio.timeout(SYNTHESIS_TIMEOUT):
            pcm = await _exchange(process, payload)
    except (OSError, TimeoutError, RuntimeError):
        # Never forward a child diagnostic or owner text to application logs.
        raise RuntimeError("Local factual synthesis unavailable") from None
    finally:
        await _stop(process)
    if not await current():
        raise PermissionError("Factual speech request is no longer current")
    return PreparedLocalPcm(pcm)
