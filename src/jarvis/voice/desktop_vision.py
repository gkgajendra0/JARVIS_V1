"""Show the realtime model one picture of the bound application window.

Used only on demand (``operate_app`` action ``look``), when the accessibility
tree does not show what the user asked for. The picture is a zoom of the bound
window alone, never the whole desktop, and is sent once per look as a user
content turn that does not by itself start a reply; the tool result then tells
the model the picture is there. Nothing is streamed continuously.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

from livekit.agents import llm

LOGGER = logging.getLogger(__name__)

MAX_PICTURE_BYTES = 4 * 1024 * 1024
_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def _realtime_session(context: Any):
    session = getattr(context, "session", None)
    agent = getattr(session, "current_agent", None)
    return getattr(agent, "realtime_llm_session", None)


def picture_message(image_path: str, caption: str) -> llm.ChatMessage:
    """The picture as a user message; raises ValueError when it is unusable."""

    path = Path(image_path)
    mime = _MIME.get(path.suffix.casefold())
    if mime is None:
        raise ValueError("unsupported picture format")
    data = path.read_bytes()
    if not data or len(data) > MAX_PICTURE_BYTES:
        raise ValueError("picture is empty or too large")
    url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    return llm.ChatMessage(
        role="user",
        content=[caption, llm.ImageContent(image=url, mime_type=mime)],
    )


async def show_picture(context: Any, image_path: str, caption: str) -> bool:
    """Add the picture to the realtime conversation; False when it was not sent."""

    rt = _realtime_session(context)
    if rt is None:
        return False
    try:
        message = picture_message(image_path, caption)
        chat_ctx = rt.chat_ctx.copy()
        chat_ctx.items.append(message)
        await rt.update_chat_ctx(chat_ctx)
    except Exception:
        LOGGER.warning("Desktop picture could not be shown to the model", exc_info=True)
        return False
    LOGGER.info(
        "Desktop picture shown to the model | bytes=%s", Path(image_path).stat().st_size
    )
    return True
