"""The trusted owner-approval check (tools/ci/owner_approval.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "tools/ci/owner_approval.py"
_spec = importlib.util.spec_from_file_location("owner_approval", _PATH)
approval = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = approval
_spec.loader.exec_module(approval)

LABEL = approval.LABEL


def _event(kind, actor):
    return {"event": kind, "label": {"name": LABEL}, "actor": {"login": actor}}


def test_unprotected_changes_need_nothing():
    decision = approval.decide(
        [{"filename": "src/jarvis/voice/runtime.py"}], [], owner="o"
    )
    assert decision.ok


def test_protected_change_needs_the_owners_label():
    files = [{"filename": "evals/baseline.json"}]
    assert not approval.decide(files, [], owner="o").ok
    assert approval.decide(files, [_event("labeled", "o")], owner="O").ok


def test_label_from_someone_else_or_removed_does_not_count():
    files = [{"filename": "evals/baseline.json"}]
    assert not approval.decide(files, [_event("labeled", "jarvis-bot")], owner="o").ok
    # The workflow removes the label on a new push: approval does not carry over.
    removed = [_event("labeled", "o"), _event("unlabeled", "github-actions[bot]")]
    assert not approval.decide(files, removed, owner="o").ok
    again = [*removed, _event("labeled", "o")]
    assert approval.decide(files, again, owner="o").ok


def test_moving_a_protected_file_away_counts_as_changing_it():
    files = [
        {
            "filename": "src/jarvis/improvement/not_protected.py",
            "previous_filename": "src/jarvis/improvement/protected.py",
        }
    ]
    decision = approval.decide(files, [], owner="o")
    assert not decision.ok
    assert "src/jarvis/improvement/protected.py" in decision.touched


def test_cli_reads_paginated_api_output(tmp_path):
    files = tmp_path / "files.json"
    events = tmp_path / "events.json"
    out = tmp_path / "decision.json"
    files.write_text(json.dumps([[{"filename": ".github/workflows/x.yml"}]]))
    events.write_text(json.dumps([[_event("labeled", "o")]]))
    code = approval.main(
        [
            "--files",
            str(files),
            "--events",
            str(events),
            "--owner",
            "o",
            "--head",
            "a" * 40,
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert json.loads(out.read_text())["ok"] is True


def test_the_workflow_runs_mains_code_and_never_the_pull_requests():
    text = (
        Path(__file__).resolve().parents[1] / ".github/workflows/owner-approval.yml"
    ).read_text()
    assert "pull_request_target:" in text
    assert "ref: ${{ github.event.repository.default_branch }}" in text
    assert "persist-credentials: false" in text
    assert "head.ref" not in text and "head.repo" not in text
    assert "statuses/$HEAD_SHA" in text
