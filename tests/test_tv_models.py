from __future__ import annotations

from jarvis.tv.models import (
    SENSITIVE_SCREENS,
    ActionType,
    AgentResult,
    AgentStatus,
    ScreenClass,
    ScreenReading,
    TvAction,
)


def test_screen_class_parses_canonical_and_synonyms():
    assert ScreenClass.parse("signin") is ScreenClass.SIGNIN
    assert ScreenClass.parse("Log In") is ScreenClass.SIGNIN
    assert ScreenClass.parse("checkout") is ScreenClass.PAYMENT
    assert ScreenClass.parse("subscribe") is ScreenClass.PAYMENT
    assert ScreenClass.parse("parental control") is ScreenClass.PIN
    assert ScreenClass.parse("search") is ScreenClass.KEYBOARD
    assert ScreenClass.parse("who knows") is ScreenClass.UNKNOWN


def test_sensitive_set_is_exactly_signin_payment_pin():
    assert SENSITIVE_SCREENS == frozenset(
        {ScreenClass.SIGNIN, ScreenClass.PAYMENT, ScreenClass.PIN}
    )
    assert ScreenClass.KEYBOARD not in SENSITIVE_SCREENS
    assert ScreenClass.PLAYBACK not in SENSITIVE_SCREENS


def test_action_type_parse_synonyms():
    assert ActionType.parse("press") is ActionType.KEY
    assert ActionType.parse("open_app") is ActionType.LAUNCH_APP
    assert ActionType.parse("finished") is ActionType.DONE
    assert ActionType.parse("") is ActionType.WAIT


def _reading(**over):
    base = {
        "screen": "Home",
        "app": "home",
        "highlighted": "Crunchyroll",
        "visible": ("Crunchyroll", "Netflix"),
        "screen_class": ScreenClass.HOME,
        "goal_satisfied": False,
        "action": TvAction(ActionType.KEY, "down"),
        "reason": "",
    }
    base.update(over)
    return ScreenReading(**base)


def test_reading_signature_is_case_insensitive():
    a = _reading(app="Home", highlighted="Crunchyroll", screen="Home")
    b = _reading(app="home", highlighted="crunchyroll", screen="HOME")
    assert a.signature == b.signature


def test_reading_is_sensitive():
    assert _reading(screen_class=ScreenClass.PAYMENT).is_sensitive
    assert not _reading(screen_class=ScreenClass.KEYBOARD).is_sensitive


def test_agent_result_as_dict_roundtrip():
    result = AgentResult("play X", AgentStatus.COMPLETED, "done")
    data = result.as_dict()
    assert data["ok"] is True
    assert data["status"] == "completed"
    assert data["step_count"] == 0
