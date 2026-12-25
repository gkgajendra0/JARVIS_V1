"""Owner notices from the improvement loop: few, deduplicated, spoken once.

Owner decision 25 Dec 2026: tell the owner when a fix is ready for review,
when a critical issue occurs, or when their intervention is required, and
avoid unnecessary notifications. Nothing else becomes a notice.

Durable across processes and crashes (review 25 Dec): notices live in an
SQLite database (``notices.db`` in the improvement folder) shared by the voice
runtime, the supervisor and the builder; every change is one transaction.
Delivery is claim -> speak -> confirm: a claimed notice that is not confirmed
(speech failed, JARVIS stopped) returns to pending when its lease ends, so it
is never lost and never spoken twice on purpose. The same key is not queued
again while it is pending, nor repeated within ``REPEAT_AFTER_SECONDS`` of
delivery.
"""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

LOGGER = logging.getLogger(__name__)

KINDS = ("critical", "intervention", "review")  # spoken in this order
MAX_PER_WAKE = 2
REPEAT_AFTER_SECONDS = 7 * 86_400
LEASE_SECONDS = 120.0
_ORDER = (
    "CASE kind WHEN 'critical' THEN 0 WHEN 'intervention' THEN 1 ELSE 2 END, created"
)


@dataclass(slots=True)
class Notice:
    key: str
    kind: str
    text: str
    created: float
    delivered: float = 0.0


@dataclass(slots=True)
class Claim:
    token: str
    notices: list[Notice]


def _open_shared(path: Path) -> sqlite3.Connection:
    """A connection safe for several processes and threads: WAL is switched on
    once (retrying while another writer holds the file), every write is one
    BEGIN IMMEDIATE transaction that waits for its turn."""

    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    db.execute("PRAGMA busy_timeout=30000")
    for attempt in range(200):
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0].casefold() != "wal":
                db.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError:
            if attempt == 199:
                db.close()
                raise
            time.sleep(0.05)
    return db


def default_notices_path() -> Path:
    from jarvis.self_awareness import default_incident_store_path

    return default_incident_store_path().parent / "improvement" / "notices.db"


@contextmanager
def _transaction(path: Path):
    with closing(_open_shared(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute(
                """CREATE TABLE IF NOT EXISTS notices (
                    id INTEGER PRIMARY KEY,
                    key TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created REAL NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    claim TEXT,
                    lease_until REAL,
                    delivered REAL NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0
                )"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS notices_key ON notices(key)")
            yield db
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")


def _waiting_clause() -> str:
    return "(state = 'pending' OR (state = 'claimed' AND lease_until < ?))"


def notify(
    kind: str,
    key: str,
    text: str,
    *,
    path: Path | None = None,
    now: float | None = None,
) -> bool:
    """Queue one notice; False when it is a duplicate."""

    if kind not in KINDS:
        raise ValueError(f"notice kind must be one of {KINDS}")
    path = path or default_notices_path()
    now = time.time() if now is None else now
    with _transaction(path) as db:
        open_ = db.execute(
            "SELECT 1 FROM notices WHERE key = ? AND state != 'delivered'", (key,)
        ).fetchone()
        recent = db.execute(
            "SELECT 1 FROM notices WHERE key = ? AND state = 'delivered' AND delivered > ?",
            (key, now - REPEAT_AFTER_SECONDS),
        ).fetchone()
        if open_ or recent:
            return False
        db.execute(
            "INSERT INTO notices (key, kind, text, created) VALUES (?, ?, ?, ?)",
            (key, kind, " ".join(text.split())[:400], now),
        )
        db.execute(
            "DELETE FROM notices WHERE state = 'delivered' AND delivered < ?",
            (now - 4 * REPEAT_AFTER_SECONDS,),
        )
    LOGGER.info("Owner notice queued | kind=%s | key=%s", kind, key)
    return True


def _row(row) -> Notice:
    return Notice(
        key=row[0], kind=row[1], text=row[2], created=row[3], delivered=row[4]
    )


def pending(*, path: Path | None = None, now: float | None = None) -> list[Notice]:
    path = path or default_notices_path()
    now = time.time() if now is None else now
    with _transaction(path) as db:
        rows = db.execute(
            f"SELECT key, kind, text, created, delivered FROM notices "
            f"WHERE {_waiting_clause()} ORDER BY {_ORDER}",
            (now,),
        ).fetchall()
    return [_row(r) for r in rows]


def claim(
    *,
    path: Path | None = None,
    now: float | None = None,
    limit: int = MAX_PER_WAKE,
    lease_seconds: float = LEASE_SECONDS,
) -> Claim | None:
    """Reserve the notices to speak now; confirm() after they were spoken."""

    path = path or default_notices_path()
    now = time.time() if now is None else now
    token = uuid.uuid4().hex
    with _transaction(path) as db:
        rows = db.execute(
            f"SELECT id, key, kind, text, created, delivered FROM notices "
            f"WHERE {_waiting_clause()} ORDER BY {_ORDER} LIMIT ?",
            (now, limit),
        ).fetchall()
        if not rows:
            return None
        db.executemany(
            "UPDATE notices SET state = 'claimed', claim = ?, lease_until = ?, "
            "attempts = attempts + 1 WHERE id = ?",
            [(token, now + lease_seconds, r[0]) for r in rows],
        )
    return Claim(token, [_row(r[1:]) for r in rows])


def confirm(token: str, *, path: Path | None = None, now: float | None = None) -> None:
    path = path or default_notices_path()
    now = time.time() if now is None else now
    with _transaction(path) as db:
        db.execute(
            "UPDATE notices SET state = 'delivered', delivered = ?, claim = NULL "
            "WHERE claim = ? AND state = 'claimed'",
            (now, token),
        )


def release(token: str, *, path: Path | None = None) -> None:
    """Not spoken after all: back to pending at once."""

    path = path or default_notices_path()
    with _transaction(path) as db:
        db.execute(
            "UPDATE notices SET state = 'pending', claim = NULL, lease_until = NULL "
            "WHERE claim = ? AND state = 'claimed'",
            (token,),
        )


def spoken_text(notices: list[Notice]) -> str:
    if not notices:
        return ""
    return "Before we start, an update from my self-improvement work: " + " ".join(
        n.text for n in notices
    )
