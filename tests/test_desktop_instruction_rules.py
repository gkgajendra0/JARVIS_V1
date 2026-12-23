"""Rules added after the owner run of 23 Dec 2026.

- "Enter press karo" was refused as "against security restrictions" with no
  tool call: a "no" to one Enter question had become a standing refusal.
- "Arpit Purwar ki chat open kar di" was said while another chat was open.
"""

from jarvis.voice.desktop_tool import DESKTOP_INSTRUCTIONS

TEXT = " ".join(DESKTOP_INSTRUCTIONS.split())


def test_refusals_come_only_from_tool_results():
    assert 'A "no" answers only that one question' in TEXT
    assert "unless a tool result in this conversation said so" in TEXT


def test_opened_item_name_is_checked_before_claiming():
    assert "check that the open item's title shows that same name" in TEXT
