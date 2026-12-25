"""Owner notices from the improvement loop: few, deduplicated, spoken once.

Owner decision 25 Dec 2026: tell the owner when a fix is ready for review,
when a critical issue occurs, or when their intervention is required, and
avoid unnecessary notifications. Nothing else becomes a notice.

Notices live in ``notices.json`` next to the improvement report (the same
folder the supervisor writes at each start). JARVIS speaks undelivered
notices at the start of the next conversation, critical first, at most
``MAX_PER_WAKE``; the same notice key is never queued twice while it is
pending, and a delivered key is not repeated for ``REPEAT_AFTER_SECONDS``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

LOGGER = logging.getLogger(__name__)

KINDS = ("critical", "intervention", "review")  # spoken in this order
MAX_PER_WAKE = 2
REPEAT_AFTER_SECONDS = 7 * 86_400
MAX_KEPT = 200
_LOCK = threading.Lock()


@dataclass(slots=True)
class Notice:
    key: str
    kind: str
    text: str
    created: float
    delivered: float = 0.0


def default_notices_path() -> Path:
    from jarvis.self_awareness import default_incident_store_path

    return default_incident_store_path().parent / "improvement" / "notices.json"


def _load(path: Path) -> list[Notice]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        try:
            out.append(Notice(**row))
        except TypeError:
            continue
    return out


def _save(path: Path, notices: list[Notice]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            [asdict(n) for n in notices[-MAX_KEPT:]], ensure_ascii=False, indent=1
        ),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def notify(
    kind: str,
    key: str,
    text: str,
    *,
    path: Path | None = None,
    now: float | None = None,
) -> bool:
    """Queue one notice; False when it is a duplicate (or kind is not allowed)."""

    if kind not in KINDS:
        raise ValueError(f"notice kind must be one of {KINDS}")
    path = path or default_notices_path()
    now = time.time() if now is None else now
    with _LOCK:
        notices = _load(path)
        for existing in notices:
            if existing.key != key:
                continue
            if not existing.delivered:
                return False
            if now - existing.delivered < REPEAT_AFTER_SECONDS:
                return False
        notices.append(
            Notice(key=key, kind=kind, text=" ".join(text.split())[:400], created=now)
        )
        _save(path, notices)
    LOGGER.info("Owner notice queued | kind=%s | key=%s", kind, key)
    return True


def pending(*, path: Path | None = None) -> list[Notice]:
    path = path or default_notices_path()
    with _LOCK:
        waiting = [n for n in _load(path) if not n.delivered]
    return sorted(waiting, key=lambda n: (KINDS.index(n.kind), n.created))


def take_for_wake(
    *, path: Path | None = None, now: float | None = None
) -> list[Notice]:
    """The notices to speak now (marked delivered)."""

    path = path or default_notices_path()
    now = time.time() if now is None else now
    with _LOCK:
        notices = _load(path)
        waiting = sorted(
            (n for n in notices if not n.delivered),
            key=lambda n: (KINDS.index(n.kind), n.created),
        )[:MAX_PER_WAKE]
        if not waiting:
            return []
        keys = {n.key for n in waiting}
        for notice in notices:
            if notice.key in keys and not notice.delivered:
                notice.delivered = now
        _save(path, notices)
    return waiting


def spoken_text(notices: list[Notice]) -> str:
    if not notices:
        return ""
    return "Before we start, an update from my self-improvement work: " + " ".join(
        n.text for n in notices
    )
