"""Migration 0008 (Hindi-aware FTS) and the backup taken before any migration.

Fictional data only.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tests.test_memory_database import FakeSqlCipherDriver, StubKeyProtector

from jarvis.memory.context_engine import _DEVANAGARI_MARKS
from jarvis.memory.database import SqlCipherMemoryDatabaseFactory
from jarvis.memory.migration_runner import (
    MemoryMigrationRunner,
    discover_memory_migrations,
)

HINDI = "बाथरूम की टाइल्स के लिए दो विकल्प हैं"


def _terms(connection, table):
    connection.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS v_{table} USING fts5vocab({table}, 'row')"
    )
    return {row[0] for row in connection.execute(f"SELECT term FROM v_{table}")}


def _event(connection, event_id, text, sequence):
    connection.execute(
        "INSERT INTO conversation_event(event_id, thread_id, sequence, revision, "
        "segment_id, request_id, role, text, accepted_at, delivery, payload_sha256) "
        "VALUES (?, 't1', ?, 1, 's', 'r', 'user', ?, '2026-12-10T00:00:00Z', "
        "'complete', ?)",
        (event_id, sequence, text, "0" * 64),
    )


def test_migration_rebuilds_conversation_search_with_whole_hindi_words():
    migrations = discover_memory_migrations()
    assert migrations[7].name == "0008_hindi_fts_tokens.sql"
    connection = sqlite3.connect(":memory:")
    MemoryMigrationRunner(migrations[:7]).apply(connection)
    _event(connection, "e1", HINDI, 1)
    before = _terms(connection, "conversation_event_fts")
    assert "बाथरूम" not in before  # the old tokenizer splits it into fragments

    assert MemoryMigrationRunner().apply(connection) == 9
    after = _terms(connection, "conversation_event_fts")
    assert {"बाथरूम", "टाइल्स", "विकल्प"} <= after
    match = (
        "SELECT rowid FROM conversation_event_fts WHERE conversation_event_fts MATCH ?"
    )
    assert connection.execute(match, ('"टाइल"*',)).fetchall()
    # Triggers still keep the index in step with the canonical rows.
    _event(connection, "e2", "किचन का काम पूरा हो गया", 2)
    assert connection.execute(match, ('"किचन"',)).fetchall()
    connection.execute("DELETE FROM conversation_event WHERE event_id = 'e2'")
    assert not connection.execute(match, ('"किचन"',)).fetchall()
    # English search behaves as before (porter stemming kept).
    _event(connection, "e3", "Website relaunch deadlines confirmed", 3)
    assert connection.execute(match, ('"deadline"',)).fetchall()


def test_migration_rebuilds_fact_search_and_keeps_secure_delete():
    connection = sqlite3.connect(":memory:")
    MemoryMigrationRunner().apply(connection)
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'semantic_assertion_fts'"
    ).fetchone()[0]
    assert "tokenchars" in sql and "porter" not in sql
    connection.execute(
        "INSERT INTO semantic_assertion_fts(rowid, normalized_text) VALUES (1, ?)",
        ("मेरी creta ग्रे रंग की है",),
    )
    assert {"मेरी", "ग्रे", "creta"} <= _terms(connection, "semantic_assertion_fts")
    secure = connection.execute(
        "SELECT v FROM semantic_assertion_fts_config WHERE k = 'secure-delete'"
    ).fetchone()
    assert secure == (1,)


def test_migration_token_characters_match_the_context_engine():
    sql = discover_memory_migrations()[7].sql
    tokenizers = [line for line in sql.splitlines() if "tokenize=" in line]
    assert len(tokenizers) == 2
    for line in tokenizers:
        assert f"tokenchars '{_DEVANAGARI_MARKS}'" in line


def _factory(path: Path, driver, migrations=None):
    return SqlCipherMemoryDatabaseFactory(
        path,
        key_protector=StubKeyProtector(),
        driver_loader=lambda: driver,
        migration_runner=MemoryMigrationRunner(migrations) if migrations else None,
        random_bytes=lambda size: b"K" * size,
    )


def test_existing_database_is_backed_up_before_migrating(tmp_path):
    path = tmp_path / "memory.db"
    driver = FakeSqlCipherDriver()
    old = _factory(path, driver, discover_memory_migrations()[:7]).open()
    old.execute("PRAGMA foreign_keys = OFF")  # one bare event row is enough here
    _event(old, "e1", HINDI, 1)
    old.execute("COMMIT")
    old.close()

    upgraded = _factory(path, driver).open()
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 9
    finally:
        upgraded.close()
    backups = sorted((tmp_path / "backups").iterdir())
    assert [b.name.split(".")[1:3] for b in backups] == [["db", "v7-before-v9"]]
    copy = sqlite3.connect(backups[0])
    try:
        assert copy.execute("PRAGMA user_version").fetchone()[0] == 7
        assert copy.execute("SELECT text FROM conversation_event").fetchall() == [
            (HINDI,)
        ]
    finally:
        copy.close()


def test_no_backup_for_a_new_or_current_database_and_only_three_are_kept(tmp_path):
    path = tmp_path / "memory.db"
    driver = FakeSqlCipherDriver()
    _factory(path, driver).open().close()  # new database: nothing to back up
    _factory(path, driver).open().close()  # current database: nothing pending
    assert not (tmp_path / "backups").exists()

    for _ in range(4):
        connection = _factory(path, driver).open()
        connection.execute("PRAGMA user_version = 8")
        connection.execute("DROP TABLE memory_recall_gap")
        connection.execute("DELETE FROM jarvis_schema_migration WHERE version = 9")
        connection.execute("COMMIT")
        connection.close()
        _factory(path, driver).open().close()
    assert len(list((tmp_path / "backups").iterdir())) == 3


def test_real_sqlcipher_backup_opens_with_the_same_key(tmp_path):
    import pytest

    pytest.importorskip("sqlcipher3")
    from jarvis.memory.database import open_existing_memory_database_read_only

    path = tmp_path / "encrypted memory.db"
    older = SqlCipherMemoryDatabaseFactory(
        path,
        key_protector=StubKeyProtector(),
        migration_runner=MemoryMigrationRunner(discover_memory_migrations()[:7]),
    )
    connection = older.open()
    connection.execute("PRAGMA foreign_keys = OFF")
    _event(connection, "e1", HINDI, 1)
    connection.commit()
    connection.close()

    current = SqlCipherMemoryDatabaseFactory(path, key_protector=StubKeyProtector())
    connection = current.open()
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 9
        match = (
            "SELECT count(*) FROM conversation_event_fts "
            "WHERE conversation_event_fts MATCH '\"बाथरूम\"'"
        )
        assert connection.execute(match).fetchone()[0] == 1
    finally:
        connection.close()

    (backup,) = (tmp_path / "backups").iterdir()
    copy = open_existing_memory_database_read_only(
        backup, key_protector=StubKeyProtector(), key_path=current.key_path
    )
    try:
        assert copy.execute("PRAGMA user_version").fetchone()[0] == 7
        assert copy.execute("SELECT text FROM conversation_event").fetchall() == [
            (HINDI,)
        ]
    finally:
        copy.close()
