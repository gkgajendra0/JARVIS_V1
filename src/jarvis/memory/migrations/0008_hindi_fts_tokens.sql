-- Hindi-aware full-text search: rebuild both derived FTS5 indexes so that
-- Devanagari vowel signs, virama, nukta, anusvara and candrabindu are token
-- characters. The default unicode61 tokenizer treats them as separators, so
-- "बाथरूम" was indexed as "ब", "थर", "म" and Hindi words could not be matched.
-- Only derived index data changes: conversation_event and semantic_assertion
-- (the canonical rows) are not touched, and both indexes are rebuilt from
-- them. The tokenchars list matches jarvis.memory.context_engine (tested).
-- The database file is copied to the backups folder before any migration.

DROP TRIGGER conversation_event_fts_insert;
DROP TRIGGER conversation_event_fts_delete;
DROP TRIGGER conversation_event_fts_update;
DROP TABLE conversation_event_fts;

CREATE VIRTUAL TABLE conversation_event_fts USING fts5(
    text,
    content='conversation_event',
    content_rowid='rowid',
    tokenize="porter unicode61 remove_diacritics 2 tokenchars 'ऀँंःऺऻ़ऽािीुूृॄॅॆेैॉॊोौ्ॎॏ॒॑॓॔ॕॖॗॢॣ'"
);

INSERT INTO conversation_event_fts(conversation_event_fts) VALUES ('rebuild');

CREATE TRIGGER conversation_event_fts_insert
AFTER INSERT ON conversation_event
BEGIN
    INSERT INTO conversation_event_fts(rowid, text) VALUES (new.rowid, new.text);
END;

CREATE TRIGGER conversation_event_fts_delete
AFTER DELETE ON conversation_event
BEGIN
    INSERT INTO conversation_event_fts(conversation_event_fts, rowid, text)
    VALUES ('delete', old.rowid, old.text);
END;

CREATE TRIGGER conversation_event_fts_update
AFTER UPDATE OF text ON conversation_event
BEGIN
    INSERT INTO conversation_event_fts(conversation_event_fts, rowid, text)
    VALUES ('delete', old.rowid, old.text);
    INSERT INTO conversation_event_fts(rowid, text) VALUES (new.rowid, new.text);
END;

DROP TRIGGER semantic_assertion_ai;
DROP TRIGGER semantic_assertion_ad;
DROP TRIGGER semantic_assertion_au;
DROP TABLE semantic_assertion_fts;

CREATE VIRTUAL TABLE semantic_assertion_fts USING fts5(
    normalized_text,
    content='semantic_assertion',
    content_rowid='assertion_rowid',
    tokenize="unicode61 remove_diacritics 2 tokenchars 'ऀँंःऺऻ़ऽािीुूृॄॅॆेैॉॊोौ्ॎॏ॒॑॓॔ॕॖॗॢॣ'"
);

INSERT INTO semantic_assertion_fts(semantic_assertion_fts, rank)
VALUES('secure-delete', 1);

INSERT INTO semantic_assertion_fts(semantic_assertion_fts) VALUES ('rebuild');

CREATE TRIGGER semantic_assertion_ai
AFTER INSERT ON semantic_assertion
BEGIN
    INSERT INTO semantic_assertion_fts(rowid, normalized_text)
    VALUES (new.assertion_rowid, new.normalized_text);
END;

CREATE TRIGGER semantic_assertion_ad
AFTER DELETE ON semantic_assertion
BEGIN
    INSERT INTO semantic_assertion_fts(
        semantic_assertion_fts,
        rowid,
        normalized_text
    ) VALUES (
        'delete',
        old.assertion_rowid,
        old.normalized_text
    );
END;

CREATE TRIGGER semantic_assertion_au
AFTER UPDATE OF normalized_text ON semantic_assertion
BEGIN
    INSERT INTO semantic_assertion_fts(
        semantic_assertion_fts,
        rowid,
        normalized_text
    ) VALUES (
        'delete',
        old.assertion_rowid,
        old.normalized_text
    );
    INSERT INTO semantic_assertion_fts(rowid, normalized_text)
    VALUES (new.assertion_rowid, new.normalized_text);
END;
