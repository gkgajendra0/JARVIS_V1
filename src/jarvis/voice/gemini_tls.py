"""One TLS context for every Gemini Live session.

google-genai builds a new ``ssl.create_default_context`` (reading the whole
certifi bundle) whenever a client is made without one. The Live plugin makes
a client for every realtime session, so each wake and follow-up session
blocked the event loop for about 0.7 s on the owner's PC (``Event loop
stall ... _ensure_httpx_ssl_ctx``), delaying microphone delivery by the same
amount. The context is built once, at startup prewarm, with exactly the
arguments google-genai uses (``SSL_CERT_FILE`` or certifi, and
``SSL_CERT_DIR``), and handed to every client. Verification is unchanged:
the default context verifies certificates and host names.
"""

from __future__ import annotations

import os
import ssl
import threading

_LOCK = threading.Lock()
_CONTEXT: ssl.SSLContext | None = None


def shared_ssl_context() -> ssl.SSLContext:
    global _CONTEXT
    with _LOCK:
        if _CONTEXT is None:
            import certifi

            _CONTEXT = ssl.create_default_context(
                cafile=os.environ.get("SSL_CERT_FILE", certifi.where()),
                capath=os.environ.get("SSL_CERT_DIR"),
            )
        return _CONTEXT


def warm_gemini_tls() -> str:
    """Startup prewarm task: build the shared context off the event loop."""

    context = shared_ssl_context()
    return f"verify={context.verify_mode.name} hostnames={context.check_hostname}"


def _reset_for_tests() -> None:
    global _CONTEXT
    with _LOCK:
        _CONTEXT = None
