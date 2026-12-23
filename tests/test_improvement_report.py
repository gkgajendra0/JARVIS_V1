"""The improvement report ranks problems by how often they happened."""

from jarvis.improvement.report import build_report, render_markdown
from jarvis.improvement.signals import ImprovementSignals
from jarvis.incidents import IncidentService, SqliteIncidentStore

DAY = 86_400.0


class Clock:
    now = 10 * DAY

    def __call__(self):
        return self.now


def test_repeated_problems_become_candidates(tmp_path):
    store = SqliteIncidentStore(tmp_path / "i.sqlite3")
    clock = Clock()
    signals = ImprovementSignals(IncidentService(store), clock=clock)
    for _ in range(3):
        signals.observe_hands_result({"status": "failed"})
        clock.now += 3_600
    signals.observe_hands_result({"status": "outcome_unknown"})
    clock.now -= 20 * DAY  # one old failure, outside the window
    signals.observe_hands_result({"status": "rejected"})
    lines = build_report(store.list_recent(limit=50), now_epoch=10.5 * DAY, days=7)
    store.close()
    assert [line.title for line in lines] == [
        "hands: task failed",
        "hands: task outcome_unknown",
    ]
    assert lines[0].candidate and lines[0].in_window == 3
    assert not lines[1].candidate
    text = render_markdown(lines, days=7, now_epoch=10.5 * DAY)
    assert "2 problems, 1 improvement candidates." in text


def test_empty_report():
    assert "no problems recorded" in render_markdown([], days=7, now_epoch=DAY)
