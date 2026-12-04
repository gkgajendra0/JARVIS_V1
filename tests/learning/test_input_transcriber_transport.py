"""Exercise pinned SDK serialization/errors against an offline HTTP transport."""

import base64
import io
import json
import wave

import httpx
import pytest
from google import genai

from jarvis.config import JarvisConfig
from jarvis.voice.livekit_session import create_free_input_transcriber


def wav_bytes():
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\x01\x00" * 4800)
    return b.getvalue()


@pytest.mark.asyncio
async def test_invalid_audio_is_rejected_before_sdk_dispatch(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "offline")
    calls = []

    def reject(request):
        calls.append(request)
        raise AssertionError("invalid audio reached the HTTP boundary")

    transport = httpx.AsyncClient(transport=httpx.MockTransport(reject))
    original = genai.Client
    monkeypatch.setattr(
        genai,
        "Client",
        lambda **k: original(
            api_key="offline", http_options={"httpx_async_client": transport}
        ),
    )
    service = create_free_input_transcriber(JarvisConfig(ai_provider="gemini"))
    try:
        assert await service(b"RIFF not a wave", False) is None
        assert calls == []
    finally:
        await service.aclose()
        await transport.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 400, 403, 429, 503])
async def test_real_sdk_audio_contract_and_sanitized_rejection(monkeypatch, status):
    calls, audits = [], []

    async def respond(request):
        calls.append(request)
        if status != 200:
            return httpx.Response(
                status,
                json={
                    "error": {
                        "code": status,
                        "status": "INVALID_ARGUMENT",
                        "message": "SECRET AUDIO TRANSCRIPT APIKEY",
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "offline",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "transcript": "Which places?",
                                        "uncertain": False,
                                    }
                                ),
                            }
                        ],
                    }
                ],
            },
        )

    transport = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    original = genai.Client

    def client(**kwargs):
        options = kwargs["http_options"]
        if not isinstance(options, dict):
            options = options.model_dump(exclude_none=True)
        return original(
            api_key="offline",
            http_options={
                **options,
                "httpx_async_client": transport,
            },
        )

    monkeypatch.setenv("GOOGLE_API_KEY", "offline")
    monkeypatch.setattr(genai, "Client", client)
    service = create_free_input_transcriber(
        JarvisConfig(ai_provider="gemini"), audits.append
    )
    try:
        if status == 200:
            assert await service(wav_bytes(), True) == "Which places?"
        else:
            with pytest.raises(Exception, match="SECRET AUDIO TRANSCRIPT APIKEY"):
                await service(wav_bytes(), True)
            assert audits[-1]["http_status"] == status
            assert "SECRET" not in json.dumps(audits)
        assert len(calls) == 1
        assert calls[0].url.path == "/v1beta/interactions"
        body = json.loads(calls[0].content)
        assert body["model"] == "gemini-3.5-flash-lite"
        assert body["store"] is False
        audio = body["input"][0]["content"][0]
        assert audio["type"] == "audio"
        assert audio["mime_type"] == "audio/wav"
        assert base64.b64decode(audio["data"]) == wav_bytes()
        assert body["response_format"]["schema"]["required"] == [
            "transcript",
            "uncertain",
        ]
    finally:
        await service.aclose()
        await transport.aclose()
