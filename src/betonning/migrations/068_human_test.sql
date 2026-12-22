ALTER TABLE items ADD COLUMN human_test_by_id INTEGER REFERENCES users(id);
ALTER TABLE items ADD COLUMN human_test_pending INTEGER NOT NULL DEFAULT 0
    CHECK (human_test_pending IN (0, 1));
