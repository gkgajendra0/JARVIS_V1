"""CI: a pull request touching the protected core needs the owner's label.

Usage: git diff --name-only BASE HEAD | python tools/ci/check_protected_paths.py --labels "a,b"
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

_MODULE = Path(__file__).resolve().parents[2] / "src/jarvis/improvement/protected.py"
_spec = importlib.util.spec_from_file_location("jarvis_protected", _MODULE)
protected = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(protected)


def main(argv: list[str] | None = None, stdin=sys.stdin) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", default="")
    args = parser.parse_args(argv)
    changed = [line.strip() for line in stdin if line.strip()]
    touched = protected.protected_changes(changed)
    labels = {label.strip() for label in args.labels.split(",") if label.strip()}
    if not touched:
        print("No protected paths changed.")
        return 0
    print("Protected paths changed:")
    for path in touched:
        print(f"  {path}")
    if protected.OWNER_APPROVAL_LABEL in labels:
        print(f"Owner approval label present: {protected.OWNER_APPROVAL_LABEL}")
        return 0
    print(
        f"Blocked: the owner must review this change and add the label "
        f"'{protected.OWNER_APPROVAL_LABEL}' to the pull request."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
