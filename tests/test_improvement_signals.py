"""JARVIS records its own failures (self-improvement stage 1).

Fictional turns. Owner run 23 Dec 2026: a failed volume task and "नहीं, गलत
चैट ओपन करी है" left no record anywhere.
"""

from types import SimpleNamespace

from jarvis.improvement.signals import ImprovementSignals, correction_cue
from jarvis.incidents import IncidentService, SqliteIncidentStore


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def setup(tmp_path):
    store = SqliteIncidentStore(tmp_path / "incidents.sqlite3")
    clock = Clock()
    return store, clock, ImprovementSignals(IncidentService(store), clock=clock)


def turn(role, text):
    return SimpleNamespace(role=SimpleNamespace(value=role), text=text)


def test_failed_hands_tasks_count_up_on_one_incident(tmp_path):
    store, clock, signals = setup(tmp_path)
    signals.observe_hands_result({"status": "failed", "completion_mode": "planner"})
    clock.now += 86_400
    signals.observe_hands_result({"status": "failed", "completion_mode": "planner"})
    incidents = store.list_recent(limit=10)
    assert len(incidents) == 1
    assert incidents[0].title == "hands: task failed"
    assert len(incidents[0].evidence) == 2
    store.close()


def test_successful_and_clarifying_tasks_are_not_failures(tmp_path):
    store, _clock, signals = setup(tmp_path)
    for status in (
        "succeeded",
        "clarification_required",
        "superseded",
        "use_operate_app",
    ):
        signals.observe_hands_result({"status": status})
    assert store.list_recent(limit=10) == ()
    store.close()


def test_owner_correction_after_a_reply_is_recorded_without_its_words(tmp_path):
    store, clock, signals = setup(tmp_path)
    signals.observe_turn(
        turn("assistant", "Arpit Purwar ki chat open kar di gayi hai.")
    )
    clock.now += 6
    signals.observe_turn(turn("user", "नहीं, गलत चैट ओपन करी है। अर्पित की चैट ओपन करिए।"))
    (incident,) = store.list_recent(limit=10)
    assert incident.title == "conversation: owner correction"
    stored = incident.symptom + " ".join(e.summary for e in incident.evidence)
    assert "अर्पित" not in stored and "Arpit" not in stored
    store.close()


def test_a_plain_no_or_a_late_remark_is_not_a_correction(tmp_path):
    store, clock, signals = setup(tmp_path)
    signals.observe_turn(turn("assistant", "Shall I send it?"))
    clock.now += 3
    signals.observe_turn(turn("user", "नहीं।"))
    clock.now += 600
    signals.observe_turn(turn("user", "that was wrong earlier"))
    assert store.list_recent(limit=10) == ()
    store.close()


def test_correction_cues():
    assert correction_cue("Galat chat khuli hai")
    assert correction_cue("That's wrong")
    assert correction_cue("काम नहीं किया")
    assert correction_cue("Open Chrome.") is None
    assert correction_cue("नहीं, मैंने भेज दिया") is None
