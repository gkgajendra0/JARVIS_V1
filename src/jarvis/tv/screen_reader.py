"""The eyes: capture a TV frame and ask the brain what is on screen.

One :meth:`ScreenReader.read` grabs the latest camera frame, optionally warps it
to correct the camera angle, encodes it as JPEG, and asks the paid Gemini brain
for a strict-JSON reading of the screen plus the single next action. Capture,
encode and brain are all injected, so the whole thing is testable with no
camera, no OpenCV and no network.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from jarvis.tv.models import (
    ActionType,
    ScreenClass,
    ScreenReading,
    StepRecord,
    TvAction,
    TvAgentError,
)

if TYPE_CHECKING:
    from jarvis.operator.brain import OperatorBrain

FriendlyKeys = (
    "up",
    "down",
    "left",
    "right",
    "ok",
    "back",
    "home",
    "menu",
    "volume-up",
    "volume-down",
    "mute",
    "play",
    "pause",
    "stop",
)

SYSTEM_PROMPT = (
    "You are JARVIS's eyes and hands on a television. You see one photo of the "
    "TV, taken by a camera pointed at the screen from an angle, and you steer the "
    "TV with a normal remote. Read the screen and choose the SINGLE best next "
    "remote action that moves toward the owner's goal.\n\n"
    "Rules:\n"
    "- Identify the currently highlighted/focused item (the one with the "
    "selection box, glow or enlarged border). This is the most important thing "
    "to get right.\n"
    "- To type in a search box, DO NOT ask the owner to type. Navigate the "
    "on-screen keyboard one character at a time using up/down/left/right then "
    "ok. Treat a search/keyboard screen as a normal navigable screen.\n"
    "- Classify the screen. If it is a sign-in / login / password screen, a "
    "payment / purchase / rent / subscribe screen, or a PIN / passcode / "
    "parental-gate screen, set screen_class to signin, payment or pin and set "
    "action.type to wait. JARVIS will stop and hand control to the owner. Never "
    "try to get past these yourself.\n"
    "- If an action would spend money or confirm a purchase, set "
    "requires_confirmation to true with a short confirmation_reason.\n"
    "- Set goal_satisfied to true ONLY when the goal is actually reached (e.g. "
    "the requested title is playing), not merely when the right app is open.\n\n"
    "Respond with ONLY a JSON object, no prose, with these keys:\n"
    '{"screen": str, "app": str, "highlighted": str|null, '
    '"visible": [str], "screen_class": '
    '"home|app_menu|playback|keyboard|signin|payment|pin|unknown", '
    '"goal_satisfied": bool, '
    '"action": {"type": "key|launch_app|wait|done", "value": str|null, '
    '"requires_confirmation": bool, "confirmation_reason": str}, '
    '"reason": str}\n'
    "For action.type 'key', value must be one of: " + ", ".join(FriendlyKeys) + ".\n"
    "For 'launch_app', value is the exact app name as shown on screen."
)


def _default_encode(image: Any) -> bytes:
    import cv2

    ok, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    if not ok:
        raise TvAgentError("failed to encode camera frame as JPEG")
    return bytes(buffer)


def _strip_to_json(text: str) -> str:
    body = (text or "").strip()
    if body.startswith("```"):
        body = body[3:]
        if body[:4].lower() == "json":
            body = body[4:]
        if "```" in body:
            body = body[: body.index("```")]
    start = body.find("{")
    end = body.rfind("}")
    if start != -1 and end != -1 and end > start:
        return body[start : end + 1]
    return body


def _coerce_visible(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return tuple(str(item).strip() for item in raw if str(item).strip())[:16]
    return ()


def _parse_action(data: dict[str, Any]) -> TvAction:
    raw = data.get("action")
    if isinstance(raw, dict):
        action_type = ActionType.parse(raw.get("type"))
        value = raw.get("value")
        requires = bool(raw.get("requires_confirmation", False))
        reason = str(raw.get("confirmation_reason", "") or "")
    else:
        # Tolerate flat shapes: {"suggested_key": "down"} / {"next_key": "ok"}.
        value = (
            data.get("suggested_key") or data.get("next_key") or data.get("key") or raw
        )
        action_type = ActionType.KEY if value else ActionType.WAIT
        requires = bool(data.get("requires_confirmation", False))
        reason = str(data.get("confirmation_reason", "") or "")
    text_value = None if value is None else str(value).strip() or None
    return TvAction(
        type=action_type,
        value=text_value,
        requires_confirmation=requires,
        confirmation_reason=reason,
    )


class ScreenReader:
    def __init__(
        self,
        capture: Callable[[], Any],
        brain: OperatorBrain,
        *,
        encode: Callable[[Any], bytes] | None = None,
        calibration: Any | None = None,
    ) -> None:
        self._capture = capture
        self._brain = brain
        self._encode = encode or _default_encode
        self._calibration = calibration

    def read(self, goal: str, history: Sequence[StepRecord]) -> ScreenReading:
        image = self._capture()
        if image is None:
            raise TvAgentError("no camera frame was available to read")
        if self._calibration is not None:
            image = self._calibration.warp(image)
        jpeg = self._encode(image)
        reply = self._brain.ask(
            SYSTEM_PROMPT, self._prompt(goal, history), ("image/jpeg", jpeg)
        )
        return self._parse(reply.text)

    def _prompt(self, goal: str, history: Sequence[StepRecord]) -> str:
        lines = [f"Owner goal: {goal.strip()}", ""]
        if history:
            lines.append("Recent steps (newest last):")
            for step in list(history)[-6:]:
                lines.append(
                    f"- pressed {step.action_type}:{step.action_value} -> "
                    f"app={step.app!r} screen={step.screen!r} "
                    f"highlighted={step.highlighted!r}"
                )
            lines.append("")
            lines.append(
                "If the screen has not changed after your last action, try a "
                "different direction or key."
            )
        else:
            lines.append("This is the first step.")
        return "\n".join(lines)

    def _parse(self, raw: str) -> ScreenReading:
        try:
            data = json.loads(_strip_to_json(raw))
        except (ValueError, TypeError) as exc:
            raise TvAgentError(f"brain returned unreadable JSON: {raw!r}") from exc
        if not isinstance(data, dict):
            raise TvAgentError(f"brain reading was not an object: {raw!r}")
        highlighted = data.get("highlighted")
        return ScreenReading(
            screen=str(data.get("screen", "") or "").strip(),
            app=str(data.get("app", "") or "").strip(),
            highlighted=(
                None if highlighted in (None, "", "null") else str(highlighted).strip()
            ),
            visible=_coerce_visible(data.get("visible")),
            screen_class=ScreenClass.parse(data.get("screen_class")),
            goal_satisfied=bool(data.get("goal_satisfied", False)),
            action=_parse_action(data),
            reason=str(data.get("reason", "") or "").strip(),
            raw=raw,
        )
