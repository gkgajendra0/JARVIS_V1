from __future__ import annotations

import pytest

from jarvis.tv.models import ActionType, ScreenClass, TvAgentError
from jarvis.tv.screen_reader import ScreenReader


class _Reply:
    def __init__(self, text: str) -> None:
        self.text = text
        self.input_tokens = 0
        self.output_tokens = 0
        self.seconds = 0.0
        self.cost_usd = 0.0


class FakeBrain:
    model = "fake"

    def __init__(self, replies):
        self._replies = list(replies)
        self.asked = []

    def ask(self, system, text, image):
        self.asked.append((system, text, image))
        return _Reply(self._replies.pop(0))


def _reader(reply, *, capture=None, calibration=None):
    capture = capture or (lambda: object())
    return ScreenReader(
        capture,
        FakeBrain([reply]),
        encode=lambda image: b"jpeg-bytes",
        calibration=calibration,
    )


PLAIN = (
    '{"screen":"Home","app":"home","highlighted":"Crunchyroll",'
    '"visible":["Crunchyroll","Netflix"],"screen_class":"home",'
    '"goal_satisfied":false,'
    '"action":{"type":"key","value":"down","requires_confirmation":false},'
    '"reason":"move into Recent"}'
)


def test_parses_plain_json():
    reading = _reader(PLAIN).read("play X", [])
    assert reading.app == "home"
    assert reading.highlighted == "Crunchyroll"
    assert reading.screen_class is ScreenClass.HOME
    assert reading.action.type is ActionType.KEY
    assert reading.action.value == "down"


def test_parses_fenced_json_with_prose():
    fenced = "Here you go:\n```json\n" + PLAIN + "\n```\nhope that helps"
    reading = _reader(fenced).read("play X", [])
    assert reading.action.value == "down"


def test_parses_flat_suggested_key_shape():
    flat = (
        '{"screen":"Home","app":"home","highlighted":null,'
        '"screen_class":"home","goal_satisfied":false,'
        '"suggested_key":"ok","reason":"select"}'
    )
    reading = _reader(flat).read("play X", [])
    assert reading.action.type is ActionType.KEY
    assert reading.action.value == "ok"
    assert reading.highlighted is None


def test_sensitive_screen_is_flagged():
    signin = (
        '{"screen":"Sign in to Netflix","app":"netflix","highlighted":"Email",'
        '"screen_class":"signin","goal_satisfied":false,'
        '"action":{"type":"wait"},"reason":"login needed"}'
    )
    reading = _reader(signin).read("play X", [])
    assert reading.screen_class is ScreenClass.SIGNIN
    assert reading.is_sensitive


def test_payment_requires_confirmation_passthrough():
    pay = (
        '{"screen":"Rent for 149","app":"primevideo","highlighted":"Rent",'
        '"screen_class":"payment","goal_satisfied":false,'
        '"action":{"type":"key","value":"ok","requires_confirmation":true,'
        '"confirmation_reason":"rents the film for Rs 149"},"reason":"x"}'
    )
    reading = _reader(pay).read("play X", [])
    assert reading.is_sensitive
    assert reading.action.requires_confirmation is True
    assert "149" in reading.action.confirmation_reason


def test_bad_json_raises_tv_error():
    with pytest.raises(TvAgentError):
        _reader("not json at all").read("play X", [])


def test_calibration_warp_is_applied_before_encode():
    seen = {}

    class Calib:
        def warp(self, image):
            seen["warped"] = True
            return image

    captured = object()
    reader = ScreenReader(
        lambda: captured,
        FakeBrain([PLAIN]),
        encode=lambda image: b"x",
        calibration=Calib(),
    )
    reader.read("play X", [])
    assert seen.get("warped") is True


def test_missing_frame_raises():
    with pytest.raises(TvAgentError):
        _reader(PLAIN, capture=lambda: None).read("play X", [])
