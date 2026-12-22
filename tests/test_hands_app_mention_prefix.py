"""A common word that is only the start of an app name does not name that app.

Owner PC, 22 Dec 2026: "Chat mein type karo ..." while working in WhatsApp
named ChatGPT (phonetic prefix "chat"), so operate_app asked for clarification
and the request fell to the slow planner.
"""

from types import SimpleNamespace

import pytest

from jarvis.hands.entities import _mention_score


def _app(name):
    return SimpleNamespace(display_name=name)


@pytest.mark.parametrize(
    "text",
    [
        "Chat mein type karo kya kare bhai ghar pe hi hain bas lage hain.",
        "chat kholo",
        "चैट में टाइप करो",
    ],
)
def test_word_chat_does_not_name_chatgpt(text):
    assert _mention_score(_app("ChatGPT"), text) < 0


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("ChatGPT", "chat gpt kholo"),
        ("ChatGPT", "chatgpt kholo"),
        ("WhatsApp", "whatsap kholo"),
        ("WhatsApp", "whats app kholo"),
        ("WhatsApp", "व्हाट्सएप खोलो।"),
        ("Notepad", "नोटपैड खोलो"),
        ("Calculator", "calcuator kholo"),
        ("Spotify", "स्पॉटिफाई चलाओ"),
        ("Teams", "team kholo"),
    ],
)
def test_spoken_app_names_still_match(name, text):
    assert _mention_score(_app(name), text) >= 800
