import asyncio
import json
from types import SimpleNamespace

import pytest

from test_input_transcriber_transport import wav_bytes

from jarvis.config import JarvisConfig
from jarvis.voice.livekit_session import create_free_input_transcriber


@pytest.mark.asyncio
async def test_free_transcriber_is_audio_only_bounded_and_records_usage(monkeypatch):
    requests, usage, closed = [], [], []

    async def generate(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(
            output_text=json.dumps({"transcript": "Which places?", "uncertain": False}),
            usage=SimpleNamespace(total_input_tokens=120, total_output_tokens=20),
        )

    async def close():
        closed.append(True)

    monkeypatch.setenv("GOOGLE_API_KEY", "offline-only")
    monkeypatch.setattr(
        "jarvis.voice.livekit_session.genai.Client",
        lambda **_: SimpleNamespace(
            aio=SimpleNamespace(
                interactions=SimpleNamespace(
                    create=generate,
                    sdk_configuration=SimpleNamespace(retry_config=None),
                ),
                aclose=close,
            )
        ),
    )
    service = create_free_input_transcriber(
        JarvisConfig(ai_provider="gemini"), usage.append
    )
    assert await service(wav_bytes(), True) == "Which places?"
    request = requests[0]
    assert request["model"] == "gemini-3.5-flash-lite"
    assert request["input"][0]["mime_type"] == "audio/wav"
    assert "tools" not in request and request["store"] is False
    assert request["generation_config"]["max_output_tokens"] == 512
    assert usage[0]["event"] == "attempt"
    assert usage[1]["event"] == "completed"
    assert usage[1]["input_tokens"] == 120
    assert usage[0]["attempt_id"] == usage[1]["attempt_id"]
    assert "transcript" not in usage[0] and "audio" not in usage[0]
    await service.aclose()
    assert closed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        '{"transcript":"save it","uncertain":true}',
        '{"transcript":"save it","uncertain":"false"}',
        '{"transcript":17,"uncertain":false}',
        "not-json",
    ],
)
async def test_malformed_or_uncertain_transcription_never_finalizes(monkeypatch, raw):
    async def generate(**kwargs):
        return SimpleNamespace(output_text=raw, usage=None)

    monkeypatch.setenv("GOOGLE_API_KEY", "offline-only")
    monkeypatch.setattr(
        "jarvis.voice.livekit_session.genai.Client",
        lambda **_: SimpleNamespace(
            aio=SimpleNamespace(
                interactions=SimpleNamespace(
                    create=generate,
                    sdk_configuration=SimpleNamespace(retry_config=None),
                )
            )
        ),
    )
    service = create_free_input_transcriber(JarvisConfig(ai_provider="gemini"))
    assert await service(wav_bytes(), False) is None


def test_parallel_transcriber_rejects_other_provider():
    with pytest.raises(ValueError):
        create_free_input_transcriber(JarvisConfig(ai_provider="openai"))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_failed_or_cancelled_attempt_is_audited_with_unknown_usage(
    monkeypatch, failure
):
    records = []

    async def generate(**kwargs):
        raise failure()

    monkeypatch.setenv("GOOGLE_API_KEY", "offline-only")
    monkeypatch.setattr(
        "jarvis.voice.livekit_session.genai.Client",
        lambda **_: SimpleNamespace(
            aio=SimpleNamespace(
                interactions=SimpleNamespace(
                    create=generate,
                    sdk_configuration=SimpleNamespace(retry_config=None),
                )
            )
        ),
    )
    service = create_free_input_transcriber(
        JarvisConfig(ai_provider="gemini"), records.append
    )
    with pytest.raises(failure):
        await service(wav_bytes(), False)
    assert len(records) == 2
    assert records[0]["event"] == "attempt"
    assert records[1]["event"] == (
        "cancelled" if failure is asyncio.CancelledError else "failed"
    )
    assert records[1]["input_tokens"] is None and records[1]["output_tokens"] is None
