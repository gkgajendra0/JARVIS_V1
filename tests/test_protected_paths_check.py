"""The protected-core check: changes there need the owner's label."""

import importlib.util
import io
from pathlib import Path

from jarvis.improvement.protected import (
    OWNER_APPROVAL_LABEL,
    PROTECTED_PATHS,
    protected_changes,
)

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_protected_paths", ROOT / "tools/ci/check_protected_paths.py"
)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def run(paths, labels=""):
    return check.main(["--labels", labels], stdin=io.StringIO("\n".join(paths)))


def test_ordinary_changes_pass():
    assert run(["src/jarvis/hands/entities.py", "tests/test_x.py"]) == 0


def test_scoreboard_change_needs_the_owner_label():
    assert run(["evals/baseline.json"]) == 1
    assert run(["evals/baseline.json"], f"bug,{OWNER_APPROVAL_LABEL}") == 0


def test_the_check_protects_itself_and_ci():
    assert protected_changes(
        [
            "tools/ci/check_protected_paths.py",
            "src/jarvis/improvement/protected.py",
            ".github/workflows/code-quality.yml",
            "src/jarvis/authority/broker.py",
        ]
    ) == [
        "tools/ci/check_protected_paths.py",
        "src/jarvis/improvement/protected.py",
        ".github/workflows/code-quality.yml",
        "src/jarvis/authority/broker.py",
    ]


def test_every_protected_path_exists():
    for path in PROTECTED_PATHS:
        assert (ROOT / path).exists(), path


def test_path_spelling_does_not_change_what_is_protected():
    from jarvis.improvement.protected import protected_changes

    assert protected_changes(
        [
            ".github/workflows/ci.yml",
            "./src/jarvis/operator/task.py",
            "SRC/Jarvis/Operator/x.py",
            "src\\jarvis\\dev_supervisor.py",
        ]
    ) == [
        ".github/workflows/ci.yml",
        "./src/jarvis/operator/task.py",
        "SRC/Jarvis/Operator/x.py",
        "src\\jarvis\\dev_supervisor.py",
    ]
    # A top-level "github/" folder is not ".github/".
    assert protected_changes(["github/x.py", "src/jarvis/other.py"]) == []
