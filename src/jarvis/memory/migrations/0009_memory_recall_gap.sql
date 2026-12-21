-- Questions recall could not answer (jarvis.memory.recall_gaps). Kept in the
-- encrypted memory database only, written only while the owner's memory
-- session is open, at most 200 rows and 30 days; the owner can list or clear
-- them. They become test cases only with the owner's approval.

CREATE TABLE memory_recall_gap (
    gap_id TEXT PRIMARY KEY NOT NULL CHECK (length(gap_id) = 32),
    recorded_at TEXT NOT NULL,
    question TEXT NOT NULL CHECK (length(question) BETWEEN 1 AND 2000),
    reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 200)
);

CREATE INDEX memory_recall_gap_recorded ON memory_recall_gap(recorded_at);
