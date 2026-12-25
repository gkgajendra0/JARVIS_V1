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

HEAD = "a" * 40
OTHER = "b" * 40
PROTECTED = [{"filename": "evals/baseline.json"}]


def _comment(body, *, user="o", assoc="OWNER", edited=False):
    return {
        "user": {"login": user},
        "author_association": assoc,
        "body": body,
        "created_at": "2026-12-25T10:00:00Z",
        "updated_at": "2026-12-25T10:05:00Z" if edited else "2026-12-25T10:00:00Z",
    }


def test_unprotected_changes_need_nothing():
    files = [{"filename": "src/jarvis/voice/runtime.py"}]
    assert approval.decide(files, [], owner="o", head=HEAD).ok


def test_approval_names_the_exact_head_commit():
    assert not approval.decide(PROTECTED, [], owner="o", head=HEAD).ok
    ok = approval.decide(
        PROTECTED, [_comment(f"/approve-protected {HEAD}")], owner="O", head=HEAD
    )
    assert ok.ok
    # Approval of an earlier commit does not carry over to a new push.
    old = [_comment(f"/approve-protected {OTHER}")]
    assert not approval.decide(PROTECTED, old, owner="o", head=HEAD).ok
    # A short or partial SHA is not an approval.
    short = [_comment(f"/approve-protected {HEAD[:12]}")]
    assert not approval.decide(PROTECTED, short, owner="o", head=HEAD).ok


def test_only_the_owners_unedited_comment_counts():
    body = f"/approve-protected {HEAD}"
    for comment in (
        _comment(body, user="jarvis-builder"),
        _comment(body, assoc="COLLABORATOR"),
        _comment(body, edited=True),
        _comment(f"looks good /approve-protected {HEAD}"),
    ):
        assert not approval.decide(PROTECTED, [comment], owner="o", head=HEAD).ok


def test_a_moving_head_never_passes():
    comments = [_comment(f"/approve-protected {HEAD}")]
    moved = approval.decide(
        PROTECTED, comments, owner="o", head=HEAD, live_heads=(HEAD, OTHER)
    )
    assert not moved.ok and "moved" in moved.reason
    same = approval.decide(
        PROTECTED, comments, owner="o", head=HEAD, live_heads=(HEAD, HEAD)
    )
    assert same.ok


def test_moving_a_protected_file_away_counts_as_changing_it():
    files = [
        {
            "filename": "src/jarvis/improvement/not_protected.py",
            "previous_filename": "src/jarvis/improvement/protected.py",
        }
    ]
    decision = approval.decide(files, [], owner="o", head=HEAD)
    assert not decision.ok
    assert "src/jarvis/improvement/protected.py" in decision.touched


def test_cli_reads_paginated_api_output(tmp_path):
    files = tmp_path / "files.json"
    comments = tmp_path / "comments.json"
    out = tmp_path / "decision.json"
    files.write_text(json.dumps([[{"filename": ".github/workflows/x.yml"}]]))
    comments.write_text(json.dumps([[_comment(f"/approve-protected {HEAD}")]]))
    code = approval.main(
        [
            "--files",
            str(files),
            "--comments",
            str(comments),
            "--owner",
            "o",
            "--head",
            HEAD,
            "--live",
            HEAD,
            "--live",
            HEAD,
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert json.loads(out.read_text())["ok"] is True


def test_the_workflow_runs_mains_code_and_reports_only_on_the_live_head():
    text = (
        Path(__file__).resolve().parents[1] / ".github/workflows/owner-approval.yml"
    ).read_text()
    assert "pull_request_target:" in text and "issue_comment:" in text
    assert "ref: ${{ github.event.repository.default_branch }}" in text
    assert "persist-credentials: false" in text
    assert "head.ref" not in text and "head.repo" not in text
    assert 'if [ "$live" != "$HEAD_SHA" ]' in text
    assert "statuses/$HEAD_SHA" in text
