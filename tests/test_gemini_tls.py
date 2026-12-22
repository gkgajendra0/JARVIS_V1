"""One shared TLS context for Gemini Live sessions (no per-session rebuild)."""

from __future__ import annotations

import ssl

import pytest

from jarvis.voice import gemini_tls
from jarvis.voice.livekit_session import gemini_http_options


@pytest.fixture(autouse=True)
def fresh_context():
    gemini_tls._reset_for_tests()
    yield
    gemini_tls._reset_for_tests()


def test_context_is_built_once_and_verifies_like_the_default(monkeypatch):
    built = []
    real = ssl.create_default_context

    def counting(**kwargs):
        built.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(gemini_tls.ssl, "create_default_context", counting)
    first = gemini_tls.shared_ssl_context()
    assert gemini_tls.shared_ssl_context() is first and len(built) == 1
    assert first.verify_mode is ssl.CERT_REQUIRED and first.check_hostname
    assert gemini_tls.warm_gemini_tls() == "verify=CERT_REQUIRED hostnames=True"
    assert len(built) == 1


def test_certificate_environment_is_honoured_like_google_genai(monkeypatch, tmp_path):
    import certifi

    seen = {}
    real = ssl.create_default_context

    def capture(**kwargs):
        seen.update(kwargs)
        return real(cafile=certifi.where())

    monkeypatch.setattr(gemini_tls.ssl, "create_default_context", capture)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "corp.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))
    gemini_tls.shared_ssl_context()
    assert seen == {"cafile": str(tmp_path / "corp.pem"), "capath": str(tmp_path)}


def test_http_options_carry_the_shared_context_and_plugin_timeout():
    options = gemini_http_options()
    context = gemini_tls.shared_ssl_context()
    assert options.client_args["verify"] is context
    assert options.async_client_args["verify"] is context
    assert options.async_client_args["ssl"] is context
    assert options.timeout == 10_000
    assert gemini_http_options(2.5).timeout == 2_500


def test_google_genai_client_reuses_it(monkeypatch):
    from google.genai import Client

    def forbidden(**kwargs):
        raise AssertionError("google-genai rebuilt a TLS context")

    options = gemini_http_options()
    import google.genai._api_client as api_client

    monkeypatch.setattr(api_client.ssl, "create_default_context", forbidden)
    client = Client(api_key="fictional-test-key", http_options=options)
    context = gemini_tls.shared_ssl_context()
    # The Live websocket uses this one.
    assert client._api_client._websocket_ssl_ctx["ssl"] is context


def test_startup_prewarm_builds_it():
    from jarvis.voice.runtime_prewarm import default_tasks

    names = [name for name, _ in default_tasks(None)]
    assert "gemini_tls" in names


def test_hands_clients_reuse_the_shared_context(monkeypatch):
    import ssl

    from jarvis.hands import provider_adapters

    context = gemini_tls.shared_ssl_context()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a new TLS context was built")

    monkeypatch.setattr(ssl, "create_default_context", forbidden)
    client = provider_adapters.build_gemini_http_client()
    assert client is not None
    assert context is gemini_tls.shared_ssl_context()
