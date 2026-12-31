-- Distinguish Plan from Task within workflow items. Standalone guardrails
-- retain their existing type and constraints.
ALTER TABLE items ADD COLUMN ticket_type TEXT NOT NULL DEFAULT 'task'
    CHECK (ticket_type IN ('task', 'plan') AND (item_type = 'task' OR ticket_type = 'task'));

CREATE TABLE relations_new (
    id              INTEGER PRIMARY KEY,
    item_id         INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    related_item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    type            TEXT NOT NULL CHECK (type IN ('duplicate_of', 'blocks', 'relates_to', 'prefer_before', 'implemented_by')),
    reason          TEXT,
    CHECK (CASE WHEN type = 'prefer_before' THEN reason IS NOT NULL AND length(trim(reason)) BETWEEN 1 AND 300
                ELSE reason IS NULL END),
    UNIQUE (item_id, related_item_id, type)
);

INSERT INTO relations_new (id, item_id, related_item_id, type, reason)
SELECT id, item_id, related_item_id, type, reason FROM relations;
DROP TABLE relations;
ALTER TABLE relations_new RENAME TO relations;
CREATE INDEX idx_relations_item ON relations(item_id);
CREATE INDEX idx_relations_related ON relations(related_item_id);

CREATE TRIGGER archived_relations_insert
BEFORE INSERT ON relations
WHEN EXISTS (SELECT 1 FROM projects p WHERE p.archived_at IS NOT NULL AND ((p.id IN (SELECT project_id FROM items WHERE id IN (NEW.item_id, NEW.related_item_id)))))
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;

CREATE TRIGGER archived_relations_update
BEFORE UPDATE ON relations
WHEN EXISTS (SELECT 1 FROM projects p WHERE p.archived_at IS NOT NULL AND ((p.id IN (SELECT project_id FROM items WHERE id IN (OLD.item_id, OLD.related_item_id))) OR (p.id IN (SELECT project_id FROM items WHERE id IN (NEW.item_id, NEW.related_item_id)))))
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;

CREATE TRIGGER archived_relations_delete
BEFORE DELETE ON relations
WHEN EXISTS (SELECT 1 FROM projects p WHERE p.archived_at IS NOT NULL AND ((p.id IN (SELECT project_id FROM items WHERE id IN (OLD.item_id, OLD.related_item_id)))))
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;
