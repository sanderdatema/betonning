CREATE TABLE feedback_reviews (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    decision TEXT NOT NULL CHECK (decision IN ('open', 'rejected', 'linked')),
    rationale TEXT NOT NULL,
    followup_item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    reviewed_by INTEGER NOT NULL REFERENCES users(id),
    reviewed_at TEXT NOT NULL,
    CHECK (decision = 'linked' OR followup_item_id IS NULL)
);
