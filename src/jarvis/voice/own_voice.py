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
from contextlib import nullcontext
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Protocol

from livekit import rtc

LOGGER = logging.getLogger(__name__)

SAMPLE_RATE = 24_000
_FRAME_SAMPLES = SAMPLE_RATE // 50
_ATTEMPTS = 2
_PLAYBACK_SECONDS = 25.0
_REMEMBERED = 24

# One recording: 16-bit mono PCM at 24 kHz, and the words the model reports.
Recording = tuple[bytes, str]
_WARM_UP = "Hello, I am checking that my voice works."
WAKE_REPLY = "Yes, sir?"
OUTAGE = "Sorry, I can't reach Google right now. Please try again in a moment."


class StatusSpeech(Protocol):
    async def speak(self, output: Any, text: str) -> None: ...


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
    # The transcript may join words ("closeEA SPORTSFC 26"): compare letters.
    letters, heard_letters = "".join(wanted), "".join(said)
    if letters == heard_letters:
        return True
    if exact:
        return False
    if not said:
        # A short sentence sometimes comes without its transcript. The length
        # still tells it from the instructions read aloud.
        return seconds <= 1.0 + 0.6 * len(wanted)
    # Names and numbers may be written differently ("26" / "twenty six").
    common = sum(word in wanted for word in said)
    if said and common >= 0.6 * max(len(said), len(wanted)):
        return True
    if said and SequenceMatcher(None, letters, heard_letters).ratio() >= 0.8:
        return True
    # The transcript may stop early while the sound is complete ("EA SPORTS FC"
    # for 3.2 s of "EA SPORTS FC 26 is closed", owner PC, 26 Dec 2026).
    if (
        letters.startswith(heard_letters)
        and len(heard_letters) >= 0.4 * len(letters)
        and seconds >= 0.1 * len(letters)
    ):
        return True
    # Hindi in Latin letters comes back in Devanagari: compare the length.
    return letters.isascii() != heard_letters.isascii() and 0.6 * len(wanted) <= len(
        said
    ) <= 1.5 * len(wanted)


def _not_used(text: str, recording: Recording | None) -> None:
    if recording is None:
        LOGGER.info("Recording took too long | wanted=%s", text)
        return
    LOGGER.info(
        "Recording not used | wanted=%s | heard=%s | seconds=%.1f",
        text,
        recording[1][:200],
        len(recording[0]) / 2 / SAMPLE_RATE,
    )


class OwnVoice:
    def __init__(
        self, record: Recorder, *, folder: Path | None = None, identity: str = ""
    ) -> None:
        self._record = record
        self._folder = folder
        self._identity = identity
        self._fixed: dict[str, bytes] = {}
        self._recent: OrderedDict[str, bytes] = OrderedDict()
        self._making: dict[str, asyncio.Task[bytes | None]] = {}
        self._expected: set[asyncio.Task[None]] = set()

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
        for attempt in range(_ATTEMPTS):
            wanted = self.missing(texts)
            if not wanted:
                break
            # The first short sentence of a connection came back without its
            # transcript every time (owner PC, 26 Dec): start with another one.
            recordings = await self._record([_WARM_UP, *wanted])
            for text, recording in zip(wanted, recordings[1:], strict=False):
                usable = recording is not None and (
                    is_reading_of(text, recording, exact=True)
                    # Still without one: the length has to be enough.
                    or (
                        attempt == _ATTEMPTS - 1
                        and not recording[1].strip()
                        and is_reading_of(text, recording, exact=False)
                    )
                )
                if not usable:
                    _not_used(text, recording)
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
        making = self._making.get(text)
        if making is None:
            making = asyncio.create_task(self._make(text), name="jarvis-sentence")
            self._making[text] = making
            making.add_done_callback(lambda _: self._making.pop(text, None))
        # Shared: one caller giving up does not end it for the other.
        return await asyncio.shield(making)

    def expect(self, texts: Sequence[str]) -> None:
        """Record sentences that will probably be needed soon, one by one.

        Made only when needed, "... is closed" came 14 s after the game had
        closed (owner PC, 26 Dec 2026).
        """

        async def record_all() -> None:
            for text in texts:
                await self.sentence(text)

        task = asyncio.create_task(record_all(), name="jarvis-expected-sentences")
        self._expected.add(task)
        task.add_done_callback(self._expected.discard)

    def _remember(self, text: str, pcm: bytes) -> None:
        self._recent[text] = pcm
        while len(self._recent) > _REMEMBERED:
            self._recent.popitem(last=False)

    async def _make(self, text: str) -> bytes | None:
        stored = await asyncio.to_thread(self._load, text)
        if stored:
            self._remember(text, stored)
            return stored
        for _ in range(_ATTEMPTS):
            try:
                (recording,) = await self._record([text])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - network, quota, key
                LOGGER.info("Sentence not recorded | %s", type(exc).__name__)
                return None
            if recording is not None and is_reading_of(text, recording, exact=False):
                self._remember(text, recording[0])
                if is_reading_of(text, recording, exact=True):
                    # Only a certain reading is kept for later days.
                    await asyncio.to_thread(self._save, text, recording[0])
                return recording[0]
            _not_used(text, recording)
        return None


async def play(output: Any, pcm: bytes) -> bool:
    """Play one recording and wait until it ended; False if it was cut off.

    The output is JARVIS's alone meanwhile: a reply of the model that starts
    now waits for the end. Mixed frame by frame, the two were only noise
    (owner PC, 26 Dec 2026).
    """

    exclusive = getattr(output, "exclusive", None)
    async with exclusive() if callable(exclusive) else nullcontext():
        finished = asyncio.get_running_loop().create_future()

        def on_finished(event: object) -> None:
            if not finished.done():
                finished.set_result(getattr(event, "interrupted", False) is not True)

        output.on("playback_finished", on_finished)
        try:
            step = _FRAME_SAMPLES * 2
            for start in range(0, len(pcm), step):
                if finished.done():
                    return False  # cleared: the owner spoke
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
            return await asyncio.wait_for(finished, _PLAYBACK_SECONDS)
        finally:
            output.off("playback_finished", on_finished)


class OwnVoiceStatus:
    """Notices outside a conversation, in JARVIS's own voice or not at all."""

    def __init__(self, voice: OwnVoice, *, offline: bool = False) -> None:
        self._voice = voice
        # When Google itself failed, only a stored sentence can be spoken.
        self._offline = offline

    async def speak(self, output: Any, text: str) -> None:
        if self._offline:
            recording = self._voice.ready(text) or self._voice.ready(OUTAGE)
        else:
            recording = await self._voice.sentence(text)
        if recording is None:
            raise RuntimeError("no recording of this sentence")
        await play(output, recording)


def build_own_voice(config: Any) -> OwnVoice | None:
    """For normal JARVIS on Gemini: the free key and model it already uses."""

    if config.ai_provider != "gemini":
        return None
    from jarvis.ai_provider import require_provider_api_key
    from jarvis.machine_config import default_machine_config_path
    from jarvis.voice.livekit_session import gemini_http_client, gemini_recorder

    model, voice = config.gemini_realtime_model, config.gemini_realtime_voice
    made: list[Any] = []

    def client() -> Any:
        if not made:
            key = require_provider_api_key("gemini", purpose="realtime voice")
            made.append(gemini_http_client(key))
        return made[0]

    return OwnVoice(
        gemini_recorder(model=model, voice=voice, client=client),
        folder=default_machine_config_path().with_name("voice_sentences"),
        identity=f"{model}|{voice}",
    )
