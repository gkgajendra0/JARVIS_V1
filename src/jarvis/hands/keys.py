"""Typed keyboard chords for governed Windows UI control.

A chord is ``[modifier+]...key`` (``ctrl+s``, ``shift+tab``, ``enter``) in the
named-key syntax of Microsoft's winapp ``ui send-keys`` (named keys, modifier
combos). JARVIS never passes free-form key strings: every chord is parsed against
a closed vocabulary, checked against blocked persistent/high-risk intents, and
must be grounded either in the user's own words ("press control S") or in live UI
evidence (an accelerator such as ``Ctrl+T`` observed on a control).

Application-independent: no app has its own shortcut table.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

MODIFIERS = ("ctrl", "alt", "shift")
_MODIFIER_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "ctrl": "ctrl",
    "alt": "alt",
    "shift": "shift",
}
NAMED_KEYS = frozenset(
    {
        "enter",
        "tab",
        "esc",
        "backspace",
        "delete",
        "space",
        "up",
        "down",
        "left",
        "right",
        "home",
        "end",
        "pageup",
        "pagedown",
        *(f"f{n}" for n in range(1, 13)),
    }
)
_KEY_ALIASES = {
    "escape": "esc",
    "return": "enter",
    "del": "delete",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "spacebar": "space",
}
MAX_CHORDS = 8

# Chords whose effect is persistent, privacy-relevant or session-level. They mirror
# the structured UI policy that already blocks save/print/open-file/delete-style
# controls; a shortcut is not a way around that policy.
_BLOCKED = frozenset(
    {
        "ctrl+s",
        "ctrl+shift+s",
        "ctrl+p",
        "ctrl+o",
        "ctrl+w",
        "ctrl+q",
        "ctrl+shift+w",
        "ctrl+shift+delete",
        "shift+delete",
        "alt+f4",
        "ctrl+f4",
        "ctrl+shift+esc",
    }
)

# Spoken forms used to ground a chord in the user's own words. Generic key names,
# not application vocabulary.
_SPOKEN: dict[str, tuple[str, ...]] = {
    "ctrl": ("ctrl", "control", "कंट्रोल", "कण्ट्रोल"),
    "alt": ("alt", "ऑल्ट", "आल्ट"),
    "shift": ("shift", "शिफ्ट"),
    "enter": ("enter", "return", "एंटर", "इंटर"),
    "tab": ("tab", "टैब"),
    "esc": ("escape", "esc", "एस्केप"),
    "backspace": ("backspace", "back space", "बैकस्पेस"),
    "delete": ("delete", "del", "डिलीट"),
    "space": ("space", "spacebar", "स्पेस"),
    "up": ("up", "up arrow", "arrow up"),
    "down": ("down", "down arrow", "arrow down"),
    "left": ("left", "left arrow", "arrow left"),
    "right": ("right", "right arrow", "arrow right"),
    "home": ("home",),
    "end": ("end",),
    "pageup": ("page up", "pageup"),
    "pagedown": ("page down", "pagedown"),
}


# Platform-wide (CUA) editing conventions, identical across Windows applications.
# Not application workflows; a "new tab"/"save" style command is NOT here: those
# must come from observed UI evidence or the user naming the keys.
_CUA_PHRASES: dict[str, tuple[str, ...]] = {
    "ctrl+a": ("select all", "select everything", "sab select", "सब सेलेक्ट"),
    "ctrl+c": ("copy",),
    "ctrl+x": ("cut",),
    "ctrl+v": ("paste",),
    "ctrl+z": ("undo",),
    "ctrl+y": ("redo",),
}


class KeyChordError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Chord:
    modifiers: tuple[str, ...]
    key: str

    @property
    def text(self) -> str:
        return "+".join((*self.modifiers, self.key))


def _key(token: str) -> str:
    value = _KEY_ALIASES.get(token, token)
    if value in NAMED_KEYS or re.fullmatch(r"[a-z0-9]", value):
        return value
    raise KeyChordError(f"unsupported key '{token}'")


def parse_chords(value: object) -> tuple[Chord, ...]:
    """Parse ``"ctrl+a delete"`` into validated chords (closed vocabulary)."""

    text = " ".join(str(value or "").casefold().split())
    if not text or len(text) > 120:
        raise KeyChordError("keys must be a bounded non-empty chord sequence")
    chords = []
    for token in text.split(" "):
        parts = [part for part in token.split("+")]
        if any(not part for part in parts):
            raise KeyChordError(f"malformed chord '{token}'")
        *mods, key = parts
        modifiers = []
        for mod in mods:
            canonical = _MODIFIER_ALIASES.get(mod)
            if canonical is None:
                raise KeyChordError(f"unsupported modifier '{mod}'")
            if canonical in modifiers:
                raise KeyChordError(f"repeated modifier in '{token}'")
            modifiers.append(canonical)
        if "ctrl" in modifiers and "alt" in modifiers:
            raise KeyChordError("ctrl+alt chords are system-level and not allowed")
        chord = Chord(
            tuple(sorted(modifiers, key=MODIFIERS.index)),
            _key(key),
        )
        chords.append(chord)
    if len(chords) > MAX_CHORDS:
        raise KeyChordError(f"at most {MAX_CHORDS} chords per step")
    return tuple(chords)


def blocked(chord: Chord) -> bool:
    return chord.text in _BLOCKED


def canonical_keys(value: object) -> str:
    chords = parse_chords(value)
    for chord in chords:
        if blocked(chord):
            raise KeyChordError(
                f"keyboard shortcut {chord.text} maps to a blocked persistent or "
                "high-risk action"
            )
    return " ".join(chord.text for chord in chords)


def _normalized(text: object) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", value).split())


def _phrase_in(phrase: str, text: str) -> bool:
    return f" {_normalized(phrase)} " in f" {text} "


def _component_spoken(component: str, text: str) -> bool:
    forms = _SPOKEN.get(component)
    if forms is None:
        # Single letter/digit or function key: must be its own spoken token.
        return _phrase_in(component, text) or (
            component.startswith("f")
            and len(component) > 1
            and _phrase_in(f"f {component[1:]}", text)
        )
    return any(_phrase_in(form, text) for form in forms)


def spoken_in(chord: Chord, text: str) -> bool:
    """Every component of the chord is named in the user's words."""

    normalized = _normalized(text)
    if any(
        _phrase_in(phrase, normalized) for phrase in _CUA_PHRASES.get(chord.text, ())
    ):
        return True
    return all(
        _component_spoken(part, normalized) for part in (*chord.modifiers, chord.key)
    )


def observed_in(chord: Chord, observed: str) -> bool:
    """The chord appears as an accelerator in live UI evidence (``Ctrl+T``)."""

    haystack = re.sub(r"\s+", "", str(observed or "").casefold())
    haystack = haystack.replace("control+", "ctrl+")
    return bool(chord.modifiers) and chord.text in haystack
