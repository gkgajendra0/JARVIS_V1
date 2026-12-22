"""Questions recall could not answer, kept for finding memory gaps.

Rows live in the encrypted memory database (migration 0009) on the canonical
SQLCipher workers. A row is written only while the caller's ``authorized()``
check passes (the voice runtime passes the owner's open memory session, so
nothing is kept without the session's Windows Hello). At most ``MAX_ROWS``
rows and ``MAX_AGE_DAYS`` days are kept; older rows are deleted on every write.
The owner lists or clears them with ``python -m jarvis.memory.recall_gaps``.
Turning them into test cases is an owner decision; nothing here sends them
anywhere.
"""

from __future__ import annotations

import argparse
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .worker import SerialConnectionWorker

MAX_ROWS = 200
MAX_AGE_DAYS = 30
SETTING = "JARVIS_MEMORY_RECALL_GAPS"


@dataclass(frozen=True)
class RecallGapRow:
    recorded_at: str
    question: str
    reason: str


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).isoformat(timespec="seconds")


class RecallGapStore:
    def __init__(
        self,
        *,
        writer: SerialConnectionWorker,
        reader: SerialConnectionWorker,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._writer = writer
        self._reader = reader
        self._clock = clock or (lambda: datetime.now(UTC))

    async def add(
        self,
        question: str,
        reason: str,
        *,
        authorized: Callable[[], Awaitable[bool]],
    ) -> bool:
        question = str(question or "").strip()[:2000]
        reason = str(reason or "nothing_saved").strip()[:200] or "nothing_saved"
        if not question or not await authorized():
            return False
        now = self._clock()
        cutoff = _stamp(now - timedelta(days=MAX_AGE_DAYS))

        def write(connection) -> bool:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT INTO memory_recall_gap(gap_id, recorded_at, question, reason)"
                    " VALUES (?, ?, ?, ?)",
                    (secrets.token_hex(16), _stamp(now), question, reason),
                )
                connection.execute(
                    "DELETE FROM memory_recall_gap WHERE recorded_at < ?", (cutoff,)
                )
                connection.execute(
                    "DELETE FROM memory_recall_gap WHERE gap_id NOT IN ("
                    " SELECT gap_id FROM memory_recall_gap"
                    " ORDER BY recorded_at DESC, rowid DESC LIMIT ?)",
                    (MAX_ROWS,),
                )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return True

        return await self._writer.run(write)

    async def recent(self, limit: int = MAX_ROWS) -> tuple[RecallGapRow, ...]:
        def read(connection):
            rows = connection.execute(
                "SELECT recorded_at, question, reason FROM memory_recall_gap"
                " ORDER BY recorded_at DESC, rowid DESC LIMIT ?",
                (max(1, min(int(limit), MAX_ROWS)),),
            ).fetchall()
            return tuple(RecallGapRow(str(a), str(b), str(c)) for a, b, c in rows)

        return await self._reader.run(read)

    async def clear(self) -> int:
        def write(connection) -> int:
            connection.execute("BEGIN IMMEDIATE")
            try:
                count = connection.execute("DELETE FROM memory_recall_gap").rowcount
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            return int(count)

        return await self._writer.run(write)


def main(argv=None) -> int:  # pragma: no cover - owner command on Windows
    """List or clear the recall gap list of the installed memory database."""

    import asyncio
    import json

    from .runtime import build_default_memory_runtime

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("action", choices=("list", "clear"))
    args = parser.parse_args(argv)

    async def run():
        runtime = build_default_memory_runtime()
        await runtime.start()
        try:
            if args.action == "clear":
                print(f"Cleared {await runtime.recall_gaps.clear()} recall gaps.")
            else:
                for row in await runtime.recall_gaps.recent():
                    print(json.dumps(row.__dict__, ensure_ascii=False))
        finally:
            await runtime.close()

    asyncio.run(run())
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
