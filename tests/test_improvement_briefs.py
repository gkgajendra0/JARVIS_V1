"""Improvement candidates become fix briefs (self-improvement stage 3 input)."""

from jarvis.improvement.briefs import PROTECTED_PATHS, write_briefs
from jarvis.improvement.signals import ImprovementSignals
from jarvis.incidents import IncidentService, SqliteIncidentStore


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


def test_a_candidate_gets_a_brief_with_component_facts_and_rules(tmp_path):
    store = SqliteIncidentStore(tmp_path / "i.sqlite3")
    clock = Clock()
    signals = ImprovementSignals(IncidentService(store), clock=clock)
    for _ in range(3):
        signals.observe_hands_result({"status": "failed"})
        clock.now += 60
    signals.observe_hands_result({"status": "rejected"})  # once: not a candidate
    incidents = list(store.list_recent(limit=20))
    store.close()

    (path,) = write_briefs(incidents, out_dir=tmp_path / "out", now_epoch=clock.now)
    text = path.read_text(encoding="utf-8")
    assert path.name == "fix-brief-hands-task-failed.md"
    assert "Seen 3 times in the window" in text
    assert "Component `hands`" in text
    assert "scoreboard --check" in text
    assert all(f"`{p}`" in text for p in PROTECTED_PATHS)


def test_protected_paths_exist_in_the_repository():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in PROTECTED_PATHS:
        assert (root / path).exists(), path


def test_startup_refresh_writes_report_and_replaces_old_briefs(tmp_path):
    from jarvis.improvement.briefs import refresh_on_startup

    store_path = tmp_path / "operations" / "incidents.sqlite3"
    store_path.parent.mkdir()
    store = SqliteIncidentStore(store_path)
    stale = store_path.parent / "improvement" / "fix-brief-old.md"
    stale.parent.mkdir()
    stale.write_text("old", encoding="utf-8")
    signals = ImprovementSignals(IncidentService(store))
    for _ in range(3):
        signals.observe_hands_result({"status": "failed"})
    line = refresh_on_startup(store, store_path)
    store.close()
    out = store_path.parent / "improvement"
    assert "1 problems in 7 days, 1 candidates" in line
    assert (out / "report.md").exists()
    assert not stale.exists()
    assert (out / "fix-brief-hands-task-failed.md").exists()


def test_supervisor_refresh_never_raises(tmp_path, monkeypatch, capsys):
    import jarvis.dev_supervisor as supervisor

    def broken(*_a, **_k):
        raise RuntimeError("disk full")

    monkeypatch.setattr("jarvis.improvement.briefs.refresh_on_startup", broken)
    supervisor._refresh_improvement_briefs(object())
    assert (
        "Improvement report unavailable: RuntimeError: disk full"
        in capsys.readouterr().out
    )


def test_dependency_scout_never_merges_by_itself():
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[1] / ".github" / "dependabot.yml"
    ).read_text(encoding="utf-8")
    assert 'package-ecosystem: "pip"' in text
    assert 'package-ecosystem: "github-actions"' in text
    assert "automerge" not in text.casefold()
