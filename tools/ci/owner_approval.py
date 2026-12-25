"""CI: the owner's approval of a protected-core change, bound to one commit.

Run only from the trusted workflow (.github/workflows/owner-approval.yml,
``pull_request_target``): this file and ``protected.py`` come from main, never
from the pull request, and the pull request's files are read as data from the
GitHub API, never executed.

A pull request that changes the protected core passes only if:
- it carries the label ``owner-approved-protected-change`` now,
- the label was last added by the repository owner (not by a bot or by
  JARVIS's builder identity), and
- the label was added after the commit under review was pushed: the workflow
  removes the label on every new push, so an approval never carries over to
  commits the owner has not seen.

Usage (inside the workflow):
    python tools/ci/owner_approval.py --files files.json --events events.json \
        --owner OWNER --head SHA
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path

_MODULE = Path(__file__).resolve().parents[2] / "src/jarvis/improvement/protected.py"
_spec = importlib.util.spec_from_file_location("jarvis_protected", _MODULE)
protected = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(protected)

LABEL = protected.OWNER_APPROVAL_LABEL


@dataclass(frozen=True, slots=True)
class Decision:
    ok: bool
    reason: str
    touched: tuple[str, ...] = ()


def changed_paths(files: list[dict]) -> list[str]:
    """Every path a pull request touches, renamed-from paths included."""

    paths = []
    for entry in files:
        for key in ("filename", "previous_filename"):
            value = entry.get(key)
            if isinstance(value, str) and value:
                paths.append(value)
    return paths


def current_label_actor(events: list[dict]) -> str | None:
    """Who added the approval label, if it is on the pull request now."""

    actor = None
    for event in events:
        if (event.get("label") or {}).get("name") != LABEL:
            continue
        if event.get("event") == "labeled":
            actor = (event.get("actor") or {}).get("login") or ""
        elif event.get("event") == "unlabeled":
            actor = None
    return actor


def decide(files: list[dict], events: list[dict], *, owner: str) -> Decision:
    touched = tuple(protected.protected_changes(changed_paths(files)))
    if not touched:
        return Decision(True, "No protected paths changed.")
    actor = current_label_actor(events)
    if actor is None:
        return Decision(
            False,
            f"Protected core changed; the owner must review this commit and add '{LABEL}'.",
            touched,
        )
    if actor.casefold() != owner.casefold():
        return Decision(
            False,
            f"'{LABEL}' was added by {actor}, not the repository owner.",
            touched,
        )
    return Decision(
        True, "Protected core changed; approved by the owner for this commit.", touched
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    files = json.loads(args.files.read_text(encoding="utf-8"))
    events = json.loads(args.events.read_text(encoding="utf-8"))
    # --paginate --slurp gives a list of pages
    if files and isinstance(files[0], list):
        files = [item for page in files for item in page]
    if events and isinstance(events[0], list):
        events = [item for page in events for item in page]
    decision = decide(files, events, owner=args.owner)
    for path in decision.touched:
        print(f"  protected: {path}")
    print(f"{args.head[:12]}: {decision.reason}")
    if args.out:
        args.out.write_text(
            json.dumps({"ok": decision.ok, "reason": decision.reason[:140]}),
            encoding="utf-8",
        )
    return 0 if decision.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
