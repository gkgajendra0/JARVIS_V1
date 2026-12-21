from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from jarvis.memory.migration_runner import (
    MemoryMigrationIntegrityError,
    MemoryMigrationRunner,
    MemorySchemaTooNewError,
    discover_memory_migrations,
)


def connection() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA secure_delete = ON")
    return conn


def insert_source(conn: sqlite3.Connection, source_id: str = "source-1") -> None:
    conn.execute(
        """
        INSERT INTO memory_source (
            source_id,
            source_class,
            canonical_ref,
            observed_at,
            authority_class,
            sensitivity,
            created_at
        ) VALUES (?, 'owner_explicit', ?, ?, 'owner_explicit', 'standard', ?)
        """,
        (
            source_id,
            "conversation:session-1:turn-1",
            "2026-09-05T05:00:00Z",
            "2026-09-05T05:00:00Z",
        ),
    )


def insert_assertion(
    conn: sqlite3.Connection,
    *,
    assertion_id: str = "assertion-1",
    normalized_text: str = "Jimny mountain setup",
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO semantic_assertion (
            assertion_id,
            subject_scope,
            subject,
            predicate,
            value_type,
            value_json,
            normalized_text,
            source_id,
            valid_from,
            system_from,
            state,
            verification_state,
            freshness_class,
            sensitivity,
            created_at,
            updated_at
        ) VALUES (
            ?, 'owner', 'owner', 'vehicle_preference', 'text', ?, ?, 'source-1',
            '2026-09-05T05:00:00Z', '2026-09-05T05:00:00Z', 'active',
            'verified', 'stable', 'standard',
            '2026-09-05T05:00:00Z', '2026-09-05T05:00:00Z'
        )
        """,
        (assertion_id, '"235/75 R15"', normalized_text),
    )
    return int(cursor.lastrowid)


def test_migrations_create_versioned_canonical_and_embedding_schema() -> None:
    conn = connection()
    runner = MemoryMigrationRunner(
        clock=lambda: datetime(2026, 9, 5, 5, 30, tzinfo=UTC)
    )

    version = runner.apply(conn)

    assert version == 9
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
    ledger = conn.execute(
        """
        SELECT version, name, length(sha256), applied_at
        FROM jarvis_schema_migration
        ORDER BY version
        """
    ).fetchall()
    assert ledger == [
        (1, "0001_initial.sql", 64, "2026-09-05T05:30:00Z"),
        (2, "0002_semantic_retrieval.sql", 64, "2026-09-05T05:30:00Z"),
        (3, "0003_personal_learning.sql", 64, "2026-09-05T05:30:00Z"),
        (4, "0004_conversation_topic_checkpoint.sql", 64, "2026-09-05T05:30:00Z"),
        (5, "0005_project_conversations.sql", 64, "2026-09-05T05:30:00Z"),
        (6, "0006_project_conversation_search.sql", 64, "2026-09-05T05:30:00Z"),
        (7, "0007_conversation_event_provenance.sql", 64, "2026-09-05T05:30:00Z"),
        (8, "0008_hindi_fts_tokens.sql", 64, "2026-09-05T05:30:00Z"),
        (9, "0009_memory_recall_gap.sql", 64, "2026-09-05T05:30:00Z"),
    ]
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        )
    }
    assert {
        "memory_source",
        "semantic_assertion",
        "memory_operation",
        "semantic_assertion_fts",
        "semantic_assertion_embedding",
        "current_semantic_assertion",
        "conversation_topic_checkpoint",
        "conversation_topic_tombstone",
        "conversation_workspace",
        "conversation_thread",
        "conversation_event",
        "conversation_selection",
        "conversation_event_fts",
        "conversation_event_dependency",
    } <= tables


def test_migration_is_idempotent_and_checksum_protected() -> None:
    conn = connection()
    migrations = discover_memory_migrations()
    runner = MemoryMigrationRunner(migrations)
    assert runner.apply(conn) == 9
    assert runner.apply(conn) == 9

    tampered = replace(migrations[0], sha256="0" * 64)
    with pytest.raises(MemoryMigrationIntegrityError, match="checksum"):
        MemoryMigrationRunner((tampered, *migrations[1:])).apply(conn)


def test_newer_database_and_ledger_drift_fail_closed() -> None:
    conn = connection()
    runner = MemoryMigrationRunner()
    runner.apply(conn)

    conn.execute("PRAGMA user_version = 99")
    with pytest.raises(MemorySchemaTooNewError):
        runner.apply(conn)

    conn.execute("PRAGMA user_version = 2")
    conn.execute("DELETE FROM jarvis_schema_migration")
    with pytest.raises(MemoryMigrationIntegrityError, match="ledger count"):
        runner.apply(conn)


def test_fts_triggers_track_insert_update_delete_and_rebuild() -> None:
    conn = connection()
    MemoryMigrationRunner().apply(conn)
    insert_source(conn)
    rowid = insert_assertion(conn, normalized_text="mountainjimny setup")

    assert conn.execute(
        "SELECT rowid FROM semantic_assertion_fts WHERE semantic_assertion_fts MATCH ?",
        ("mountainjimny",),
    ).fetchall() == [(rowid,)]

    conn.execute(
        "UPDATE semantic_assertion SET normalized_text = ? WHERE assertion_id = ?",
        ("cityjimny setup", "assertion-1"),
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM semantic_assertion_fts WHERE semantic_assertion_fts MATCH ?",
            ("mountainjimny",),
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM semantic_assertion_fts WHERE semantic_assertion_fts MATCH ?",
            ("cityjimny",),
        ).fetchone()[0]
        == 1
    )

    conn.execute(
        "INSERT INTO semantic_assertion_fts(semantic_assertion_fts, rowid, normalized_text) "
        "VALUES('delete', ?, ?)",
        (rowid, "cityjimny setup"),
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM semantic_assertion_fts WHERE semantic_assertion_fts MATCH ?",
            ("cityjimny",),
        ).fetchone()[0]
        == 0
    )

    conn.execute(
        "INSERT INTO semantic_assertion_fts(semantic_assertion_fts) VALUES('rebuild')"
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM semantic_assertion_fts WHERE semantic_assertion_fts MATCH ?",
            ("cityjimny",),
        ).fetchone()[0]
        == 1
    )

    conn.execute(
        "DELETE FROM semantic_assertion WHERE assertion_id = ?", ("assertion-1",)
    )
    assert (
        conn.execute(
            "SELECT count(*) FROM semantic_assertion_fts WHERE semantic_assertion_fts MATCH ?",
            ("cityjimny",),
        ).fetchone()[0]
        == 0
    )


def test_embedding_row_cascades_on_canonical_assertion_delete() -> None:
    conn = connection()
    MemoryMigrationRunner().apply(conn)
    insert_source(conn)
    insert_assertion(conn)
    payload = bytes(256 * 4)

    conn.execute(
        """
        INSERT INTO semantic_assertion_embedding (
            assertion_id,
            model_id,
            model_revision,
            dimension,
            dtype,
            byte_order,
            normalized,
            content_sha256,
            embedding_blob,
            created_at,
            updated_at
        ) VALUES (?, ?, ?, 256, 'float32', 'little', 1, ?, ?, ?, ?)
        """,
        (
            "assertion-1",
            "Qwen/Qwen3-Embedding-0.6B",
            "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
            "a" * 64,
            payload,
            "2026-09-05T05:00:00Z",
            "2026-09-05T05:00:00Z",
        ),
    )
    assert (
        conn.execute("SELECT count(*) FROM semantic_assertion_embedding").fetchone()[0]
        == 1
    )

    conn.execute(
        "DELETE FROM semantic_assertion WHERE assertion_id = ?", ("assertion-1",)
    )

    assert (
        conn.execute("SELECT count(*) FROM semantic_assertion_embedding").fetchone()[0]
        == 0
    )


def test_embedding_schema_rejects_wrong_blob_length() -> None:
    conn = connection()
    MemoryMigrationRunner().apply(conn)
    insert_source(conn)
    insert_assertion(conn)

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO semantic_assertion_embedding (
                assertion_id,
                model_id,
                model_revision,
                dimension,
                dtype,
                byte_order,
                normalized,
                content_sha256,
                embedding_blob,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, 256, 'float32', 'little', 1, ?, ?, ?, ?)
            """,
            (
                "assertion-1",
                "Qwen/Qwen3-Embedding-0.6B",
                "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
                "a" * 64,
                bytes(4),
                "2026-09-05T05:00:00Z",
                "2026-09-05T05:00:00Z",
            ),
        )


def test_fts_and_core_secure_delete_are_enabled() -> None:
    conn = connection()
    MemoryMigrationRunner().apply(conn)

    assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
    config = dict(
        conn.execute("SELECT k, v FROM semantic_assertion_fts_config").fetchall()
    )
    assert int(config["secure-delete"]) == 1


def test_current_view_excludes_closed_lifecycle_states() -> None:
    conn = connection()
    MemoryMigrationRunner().apply(conn)
    insert_source(conn)
    insert_assertion(conn)

    assert (
        conn.execute("SELECT count(*) FROM current_semantic_assertion").fetchone()[0]
        == 1
    )

    conn.execute(
        """
        UPDATE semantic_assertion
        SET state = 'superseded',
            valid_to = '2026-09-06T00:00:00Z',
            system_to = '2026-09-06T00:00:00Z',
            updated_at = '2026-09-06T00:00:00Z'
        WHERE assertion_id = 'assertion-1'
        """
    )
    assert (
        conn.execute("SELECT count(*) FROM current_semantic_assertion").fetchone()[0]
        == 0
    )
