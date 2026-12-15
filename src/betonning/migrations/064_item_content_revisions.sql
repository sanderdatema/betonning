ALTER TABLE items ADD COLUMN content_revision INTEGER NOT NULL DEFAULT 0;

CREATE TABLE item_content_revisions (
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reason TEXT NOT NULL,
    changes TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (item_id, revision)
);
