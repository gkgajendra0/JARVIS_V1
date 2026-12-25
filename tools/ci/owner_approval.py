"""CI: the owner's approval of a protected-core change, bound to one commit.

Run only from the trusted workflow (.github/workflows/owner-approval.yml):
this file and ``protected.py`` come from main, never from the pull request,
and the pull request is read as data from the GitHub API, never executed.

Approval names the exact commit (review 25 Dec, second round): the repository
owner comments on the pull request

    /approve-protected <full 40-character SHA of the reviewed head commit>

A pull request that changes the protected core passes only if such a comment
exists for the CURRENT head commit, written by the repository owner (author
association OWNER) and never edited. A new push makes a new head SHA, so an
earlier approval cannot carry over. The workflow reads the live pull request
before and after collecting the files and comments and posts a result only
if the head did not move and matches the event it is answering.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
from dataclasses import dataclass
from pathlib import Path

_MODULE = Path(__file__).resolve().parents[2] / "src/jarvis/improvement/protected.py"
_spec = importlib.util.spec_from_file_location("jarvis_protected", _MODULE)
protected = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(protected)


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


_APPROVAL = re.compile(r"^\s*/approve-protected\s+([0-9a-f]{40})\s*$", re.IGNORECASE)


def approved_shas(comments: list[dict], *, owner: str) -> set[str]:
    """Commit SHAs the owner approved by an unedited /approve-protected comment."""

    shas = set()
    for comment in comments:
        user = (comment.get("user") or {}).get("login") or ""
        if user.casefold() != owner.casefold():
            continue
        if comment.get("author_association") != "OWNER":
            continue
        if comment.get("updated_at") != comment.get("created_at"):
            continue  # edited: an old comment could have been changed to a new SHA
        match = _APPROVAL.match(str(comment.get("body") or ""))
        if match:
            shas.add(match.group(1).casefold())
    return shas


def decide(
    files: list[dict],
    comments: list[dict],
    *,
    owner: str,
    head: str,
    live_heads: tuple[str, ...] = (),
) -> Decision:
    head = head.casefold()
    if any(h.casefold() != head for h in live_heads):
        return Decision(
            False, "The pull request head moved while checking; the newer run decides."
        )
    touched = tuple(protected.protected_changes(changed_paths(files)))
    if not touched:
        return Decision(True, "No protected paths changed.")
    if head in approved_shas(comments, owner=owner):
        return Decision(
            True, f"Protected core changed; owner approved commit {head[:12]}.", touched
        )
    return Decision(
        False,
        f"Protected core changed; the owner must review and comment /approve-protected {head}",
        touched,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=Path, required=True)
    parser.add_argument("--comments", type=Path, required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument(
        "--head", required=True, help="head SHA of the event being answered"
    )
    parser.add_argument(
        "--live", action="append", default=[], help="live head SHA (repeat)"
    )
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    def pages(path: Path) -> list:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data and isinstance(data[0], list):  # --paginate --slurp
            data = [item for page in data for item in page]
        return data

    decision = decide(
        pages(args.files),
        pages(args.comments),
        owner=args.owner,
        head=args.head,
        live_heads=tuple(args.live),
    )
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
