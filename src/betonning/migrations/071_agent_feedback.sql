-- Anonymous-to-the-reader counts. No source project names or raw session IDs.
CREATE TABLE feedback_reports (
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    agent_id INTEGER NOT NULL REFERENCES users(id),
    session_hash TEXT NOT NULL,
    source_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    reported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (item_id, agent_id, session_hash)
);
CREATE TABLE feedback_matches (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    PRIMARY KEY (project_id, fingerprint)
);
CREATE INDEX feedback_matches_item ON feedback_matches(item_id);
ALTER TABLE items ADD COLUMN feedback_category TEXT
    CHECK (feedback_category IN ('bug','usability','feature','instructions'));
