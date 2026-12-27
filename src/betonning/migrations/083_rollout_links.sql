ALTER TABLE rollout_items ADD COLUMN is_original INTEGER NOT NULL DEFAULT 1
    CHECK (is_original IN (0, 1));
ALTER TABLE rollout_items ADD COLUMN active INTEGER NOT NULL DEFAULT 1
    CHECK (active IN (0, 1));

CREATE TABLE rollout_link_corrections (
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    request_id TEXT NOT NULL,
    rollout_id INTEGER NOT NULL REFERENCES rollouts(id) ON DELETE CASCADE,
    source_item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    target_item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    UNIQUE (actor_id, request_id)
);

-- Bring the modification date forward for legacy observations on writable projects.
UPDATE items SET updated_at=legacy.recorded_at
FROM (
    SELECT ri.item_id, MAX(r.recorded_at) AS recorded_at
    FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
    WHERE r.outcome='skipped' AND r.environments_json='[]'
    GROUP BY ri.item_id
) AS legacy
WHERE items.id=legacy.item_id AND items.updated_at < legacy.recorded_at
  AND EXISTS (SELECT 1 FROM projects p WHERE p.id=items.project_id AND p.archived_at IS NULL);
