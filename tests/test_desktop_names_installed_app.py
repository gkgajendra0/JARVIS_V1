"""An installed app named by a short form still counts as an app.

Owner run 23 Dec 2026: "नहीं, मैंने इट सेंड कर दिया। ठीक है। नाउ ओपन Chrome." went
the planner way (negation) and was sent back as "'Chrome' is not an installed
app", because only exact display names were accepted. Fictional catalogue.
"""

import asyncio
from types import SimpleNamespace

from jarvis.voice.desktop_tool import DesktopSession


class Resolver:
    def __init__(self):
        self._catalog = SimpleNamespace(
            entries=lambda: (
                SimpleNamespace(display_name="Google Chrome"),
                SimpleNamespace(display_name="WhatsApp"),
            )
        )

    def resolve(self, name, *, latest_user_text=""):
        if name.casefold() in {"chrome", "google chrome"}:
            return SimpleNamespace(display_name="Google Chrome")
        raise LookupError(name)


def _session():
    return DesktopSession(
        runtime=None,
        conversation=None,
        execution_lock=asyncio.Lock(),
        turn_for_activity=lambda *_: None,
        app_resolver_factory=Resolver,
    )


def _names(name):
    return asyncio.run(_session().names_installed_app(name))


def test_exact_name_is_an_app():
    assert _names("WhatsApp")


def test_short_name_the_resolver_accepts_is_an_app():
    assert _names("Chrome")


def test_a_chat_name_is_not_an_app():
    assert not _names("Arpit Purwar ki chat")
