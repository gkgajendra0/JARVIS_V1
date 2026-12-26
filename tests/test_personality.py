"""JARVIS's character: funny, always respectful, and only ever "sir"."""

from datetime import UTC, datetime
from itertools import pairwise

import pytest

from jarvis.voice.agent import INSTRUCTIONS, JarvisVoiceAgent
from jarvis.voice.own_voice import SAMPLE_RATE, is_reading_of
from jarvis.voice.personality import HUMOUR_LEVELS, WAKE_REPLIES, Personality
from jarvis.voice.project_voice import CONTROL_TOOLS
from jarvis.voice.voice_output_safety import sanitize_assistant_transcript

NOON = datetime(2026, 12, 26, 12, tzinfo=UTC)
NIGHT = datetime(2026, 12, 26, 1, tzinfo=UTC)


def offered(personality: Personality, now: datetime) -> set[str]:
    seen: list[str] = []
    personality.wake_reply(
        str.encode, now=now, choose=lambda texts: seen.extend(texts) or texts[0]
    )
    return set(seen)


def test_the_owner_is_only_ever_called_sir() -> None:
    text = " ".join(INSTRUCTIONS.split())
    assert "Always treat him with respect" in text
    assert 'Address him only as "sir", in every language' in text
    assert '"aap" form' in text
    assert "GK" not in INSTRUCTIONS
    assert all("sir" in reply for reply in WAKE_REPLIES)


def test_jokes_stay_away_from_serious_matters_and_facts() -> None:
    text = " ".join(INSTRUCTIONS.split())
    assert "Do not joke about security, money, health" in text
    assert "A joke never replaces or blurs a fact" in text


def test_ordinary_witty_replies_are_not_taken_for_an_echo() -> None:
    # The echo filter splits the prompt at "Use subtle dry wit"; without those
    # words every rule would count as persona text and real replies would go.
    assert INSTRUCTIONS.count("Use subtle dry wit") == 1
    for reply in (
        "Chrome is closed, sir. All forty-one tabs, may they rest in peace.",
        "Nothing was changed, sir, and the action was not started.",
        "Ho gaya, sir. Aap chai lijiye, baaki main dekh leta hoon.",
    ):
        assert sanitize_assistant_transcript(reply) == (reply, None)


def test_the_wake_reply_varies_and_does_not_repeat() -> None:
    personality = Personality()
    replies = [personality.wake_reply(str.encode, now=NOON) for _ in range(40)]
    assert len(set(replies)) > 1
    assert all(a != b for a, b in pairwise(replies))


def test_wake_replies_fit_the_hour_and_the_setting() -> None:
    personality = Personality()
    assert "Still awake, sir?" in offered(personality, NIGHT)
    assert "Still awake, sir?" not in offered(personality, NOON)
    personality.set_level("low")
    assert "You rang, sir?" not in offered(personality, NIGHT)


def test_only_recorded_wake_replies_are_used() -> None:
    personality = Personality()
    only = {"Yes, sir?": b"yes"}.get
    assert [personality.wake_reply(only) for _ in range(3)] == [b"yes"] * 3
    assert personality.wake_reply(lambda _text: None) is None


@pytest.mark.parametrize("reply", WAKE_REPLIES)
def test_wake_replies_can_be_recorded(reply: str) -> None:
    pcm = b"\1\0" * int(SAMPLE_RATE * 1.2)
    assert is_reading_of(reply, (pcm, reply), exact=True)


@pytest.mark.asyncio
async def test_the_humour_setting_is_kept(tmp_path) -> None:
    path = tmp_path / "jarvis" / "humour.txt"
    personality = Personality(path)
    assert personality.level == "normal"
    result = await personality.set_humour(None, "High")
    assert HUMOUR_LEVELS["high"] in result
    assert "could not be stored" not in result
    assert Personality(path).level == "high"

    assert "Nothing was changed" in await personality.set_humour(None, "maximum")
    assert personality.level == "high"


def test_a_damaged_setting_means_normal(tmp_path) -> None:
    path = tmp_path / "humour.txt"
    for content in (b"silly", b"\xff\xfe\xff", b""):
        path.write_bytes(content)
        assert Personality(path).level == "normal"


def test_the_setting_reaches_the_conversation() -> None:
    personality = Personality()
    personality.set_level("high")
    agent = JarvisVoiceAgent(tools=personality.tools, humour=personality.instructions)
    assert agent.instructions.endswith(HUMOUR_LEVELS["high"])
    # Its confirmation is not a project answer: no project memory is demanded.
    assert "set_humour" in CONTROL_TOOLS
