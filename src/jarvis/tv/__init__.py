"""Vision-driven TV control for JARVIS.

JARVIS watches the television through a camera, asks the paid Gemini brain what
is on screen and which remote key to press next, and sends that key over the
owner-paired VIDAA link. The camera is the eyes, Gemini is the brain, the VIDAA
remote keys are the hands; this package is the closed loop that joins them.

Nothing here types credentials, and the loop stops and hands back to the owner
the moment it sees a sign-in, payment or PIN screen (see ``agent`` and
``models.SENSITIVE_SCREENS``).
"""

from __future__ import annotations

from jarvis.tv.agent import TvAgent
from jarvis.tv.config import TvConfig, load_tv_config
from jarvis.tv.models import AgentResult, AgentStatus, ScreenClass, ScreenReading
from jarvis.tv.remote import TvRemote
from jarvis.tv.screen_reader import ScreenReader

__all__ = [
    "AgentResult",
    "AgentStatus",
    "ScreenClass",
    "ScreenReader",
    "ScreenReading",
    "TvAgent",
    "TvConfig",
    "TvRemote",
    "load_tv_config",
]
