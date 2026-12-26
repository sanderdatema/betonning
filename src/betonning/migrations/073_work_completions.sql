CREATE TABLE work_completions (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    comment_id INTEGER REFERENCES comments(id) ON DELETE SET NULL,
    idempotency_key TEXT,
    request_json TEXT NOT NULL,
    effective_state TEXT NOT NULL,
    human_test_pending INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (item_id, actor_id, idempotency_key)
);

CREATE INDEX work_completions_item ON work_completions(item_id, id DESC);
