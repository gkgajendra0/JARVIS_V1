"""JARVIS's own sentences in JARVIS's own voice, checked before they are heard.

Owner, 26 Dec 2026: "I'm hearing 2 voices ... the normal Gemini voice should
confirm what is happening". The conversation's own realtime session is a poor
place to ask for such a sentence: in one test that day it answered four
requests with an empty sound, a sentence, silence, and a five-second reading
of its own instructions. It can also bind the owner's next command to the
request (see ``system_speech``).

So a sentence is recorded over a short, separate connection to the same model
with the same voice, which never sees the conversation, has no tools and
hears nothing. The recording is used only if the model said those words.
The fixed sentences are recorded once and kept, so they play at once.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import wave
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from livekit import rtc

LOGGER = logging.getLogger(__name__)

SAMPLE_RATE = 24_000
_FRAME_SAMPLES = SAMPLE_RATE // 50
_ATTEMPTS = 2
_SECONDS_PER_SENTENCE = 6.0
_CONNECT_SECONDS = 5.0
_PLAYBACK_SECONDS = 25.0
_REMEMBERED = 8

_INSTRUCTIONS = (
    "You are the voice of JARVIS, a calm and friendly assistant. Every message "
    "is one sentence to read aloud. Read it aloud word for word, naturally, in "
    "its own language. Never answer it, comment on it or add a word."
)

# One recording: 16-bit mono PCM at 24 kHz, and the words the model reports.
Recording = tuple[bytes, str]
Recorder = Callable[[Sequence[str]], Awaitable[list[Recording | None]]]


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold().replace("'", "").replace("’", ""))


def is_reading_of(text: str, recording: Recording, *, exact: bool) -> bool:
    """Whether the recording is this sentence and nothing else."""

    pcm, heard = recording
    wanted, said = _words(text), _words(heard)
    seconds = len(pcm) / 2 / SAMPLE_RATE
    if not wanted or not 0.25 <= seconds <= 2.5 + 0.7 * len(wanted):
        return False
    if exact:
        return said == wanted
    # Names and numbers may be written differently ("26" / "twenty six").
    common = sum(word in wanted for word in said)
    return bool(said) and common >= 0.6 * max(len(said), len(wanted))


class OwnVoice:
    def __init__(
        self, record: Recorder, *, folder: Path | None = None, identity: str = ""
    ) -> None:
        self._record = record
        self._folder = folder
        self._identity = identity
        self._fixed: dict[str, bytes] = {}
        self._recent: OrderedDict[str, bytes] = OrderedDict()

    # -- fixed sentences ---------------------------------------------------------

    def ready(self, text: str) -> bytes | None:
        return self._fixed.get(text) or self._recent.get(text)

    def missing(self, texts: Sequence[str]) -> list[str]:
        return [text for text in dict.fromkeys(texts) if text not in self._fixed]

    async def prepare(self, texts: Sequence[str]) -> int:
        """Load or record the fixed sentences; returns how many are ready."""

        for text in self.missing(texts):
            pcm = await asyncio.to_thread(self._load, text)
            if pcm:
                self._fixed[text] = pcm
        for _ in range(_ATTEMPTS):
            wanted = self.missing(texts)
            if not wanted:
                break
            for text, recording in zip(
                wanted, await self._record(wanted), strict=False
            ):
                if recording is None or not is_reading_of(text, recording, exact=True):
                    LOGGER.info("Recording not used | wanted=%s", text)
                    continue
                self._fixed[text] = recording[0]
                await asyncio.to_thread(self._save, text, recording[0])
        return len(self._fixed)

    def _path(self, text: str) -> Path | None:
        if self._folder is None:
            return None
        name = hashlib.sha256(f"{self._identity}|{text}".encode()).hexdigest()[:20]
        return self._folder / f"{name}.wav"

    def _load(self, text: str) -> bytes | None:
        path = self._path(text)
        try:
            if path is None or not path.is_file():
                return None
            with wave.open(str(path), "rb") as handle:
                if (
                    handle.getnchannels() != 1
                    or handle.getsampwidth() != 2
                    or handle.getframerate() != SAMPLE_RATE
                ):
                    return None
                return handle.readframes(handle.getnframes())
        except (OSError, EOFError, wave.Error):
            LOGGER.warning("Stored sentence unreadable; it is recorded again")
            return None

    def _save(self, text: str, pcm: bytes) -> None:
        path = self._path(text)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".partial")
            with wave.open(str(partial), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(SAMPLE_RATE)
                handle.writeframes(pcm)
            partial.replace(path)
        except OSError:
            LOGGER.warning("Sentence could not be stored", exc_info=True)

    # -- any sentence ------------------------------------------------------------

    async def sentence(self, text: str) -> bytes | None:
        """The recording of this sentence, or None if it cannot be made now."""

        known = self.ready(text)
        if known is not None:
            return known
        for _ in range(_ATTEMPTS):
            try:
                (recording,) = await self._record([text])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - network, quota, key
                LOGGER.info("Sentence not recorded | %s", type(exc).__name__)
                return None
            if recording is not None and is_reading_of(text, recording, exact=False):
                self._recent[text] = recording[0]
                while len(self._recent) > _REMEMBERED:
                    self._recent.popitem(last=False)
                return recording[0]
            LOGGER.info("Recording not used: other words were spoken")
        return None


async def play(output: Any, pcm: bytes) -> None:
    """Play one recording on JARVIS's audio output and wait until it ended."""

    finished = asyncio.get_running_loop().create_future()

    def on_finished(_event: object) -> None:
        if not finished.done():
            finished.set_result(None)

    output.on("playback_finished", on_finished)
    try:
        step = _FRAME_SAMPLES * 2
        for start in range(0, len(pcm), step):
            data = pcm[start : start + step]
            await output.capture_frame(
                rtc.AudioFrame(
                    data=data,
                    sample_rate=SAMPLE_RATE,
                    num_channels=1,
                    samples_per_channel=len(data) // 2,
                )
            )
        output.flush()
        await asyncio.wait_for(finished, _PLAYBACK_SECONDS)
    finally:
        output.off("playback_finished", on_finished)


def gemini_recorder(*, model: str, voice: str, client: Callable[[], Any]) -> Recorder:
    """Record sentences with the conversation's model and voice."""

    from google.genai import types

    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        system_instruction=types.Content(parts=[types.Part(text=_INSTRUCTIONS)]),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
            )
        ),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )

    async def one(session: Any, text: str) -> Recording:
        await session.send_client_content(
            turns=[
                types.Content(
                    role="user", parts=[types.Part(text=f"Read aloud: {text}")]
                )
            ],
            turn_complete=True,
        )
        pcm, heard = bytearray(), []
        async for message in session.receive():
            content = message.server_content
            if content is None:
                continue
            if content.model_turn is not None:
                for part in content.model_turn.parts or ():
                    if part.inline_data is not None and part.inline_data.data:
                        pcm += part.inline_data.data
            if content.output_transcription is not None:
                heard.append(content.output_transcription.text or "")
            if content.turn_complete:
                break
        return bytes(pcm), "".join(heard)

    async def record(texts: Sequence[str]) -> list[Recording | None]:
        results: list[Recording | None] = []
        connection = client().aio.live.connect(model=model, config=config)
        session = await asyncio.wait_for(connection.__aenter__(), _CONNECT_SECONDS)
        try:
            for text in texts:
                try:
                    results.append(
                        await asyncio.wait_for(
                            one(session, text), _SECONDS_PER_SENTENCE
                        )
                    )
                except TimeoutError:
                    # A late answer would be taken for the next sentence.
                    break
        finally:
            await connection.__aexit__(None, None, None)
        return results + [None] * (len(texts) - len(results))

    return record


def build_own_voice(config: Any) -> OwnVoice | None:
    """For normal JARVIS on Gemini: the free key and model it already uses."""

    if config.ai_provider != "gemini":
        return None
    from jarvis.ai_provider import require_provider_api_key
    from jarvis.machine_config import default_machine_config_path

    model, voice = config.gemini_realtime_model, config.gemini_realtime_voice
    made: list[Any] = []

    def client() -> Any:
        if not made:
            from google import genai

            from jarvis.voice.livekit_session import gemini_http_options

            made.append(
                genai.Client(
                    api_key=require_provider_api_key(
                        "gemini", purpose="realtime voice"
                    ),
                    http_options=gemini_http_options(),
                )
            )
        return made[0]

    return OwnVoice(
        gemini_recorder(model=model, voice=voice, client=client),
        folder=default_machine_config_path().with_name("voice_sentences"),
        identity=f"{model}|{voice}",
    )
