BEGIN IMMEDIATE;

ALTER TABLE items ADD COLUMN item_type TEXT NOT NULL DEFAULT 'task'
    CHECK (item_type IN ('task', 'guardrail')
           AND (item_type = 'task' OR state_id IS NULL));
ALTER TABLE items ADD COLUMN guardrail_origin_ref TEXT
    CHECK (guardrail_origin_ref IS NULL OR item_type = 'guardrail');
ALTER TABLE items ADD COLUMN guardrail_origin_id INTEGER
    REFERENCES items(id) ON DELETE SET NULL
    CHECK (guardrail_origin_id IS NULL OR guardrail_origin_ref IS NOT NULL);
ALTER TABLE items ADD COLUMN guardrail_scope_kind TEXT NOT NULL DEFAULT 'project'
    CHECK (guardrail_scope_kind IN ('project', 'labels'));
ALTER TABLE item_guardrail_proposals ADD COLUMN scope_kind TEXT NOT NULL DEFAULT 'project'
    CHECK (scope_kind IN ('project', 'labels'));

-- Label deletion cascades to scope entries. Remember that a rule or concept
-- used label scope even when none of its labels remain.
DROP TRIGGER archived_items_update;
DROP TRIGGER archived_item_guardrail_proposals_update;

UPDATE items SET guardrail_scope_kind = 'labels'
WHERE id IN (SELECT item_id FROM item_guardrail_labels);
UPDATE item_guardrail_proposals SET scope_kind = 'labels'
WHERE item_id IN (SELECT item_id FROM item_guardrail_proposal_labels);

-- A source task can move to another project and be deleted there. Allow
-- SQLite to clear the missing foreign key even on an archived rule.
CREATE TRIGGER archived_items_update
BEFORE UPDATE ON items
WHEN EXISTS (
    SELECT 1 FROM projects p
    WHERE p.archived_at IS NOT NULL AND p.id IN (OLD.project_id, NEW.project_id)
) AND NOT (
    OLD.guardrail_origin_id IS NOT NULL AND NEW.guardrail_origin_id IS NULL
    AND NOT EXISTS (SELECT 1 FROM items WHERE id = OLD.guardrail_origin_id)
)
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;

CREATE TRIGGER archived_item_guardrail_proposals_update
BEFORE UPDATE ON item_guardrail_proposals
WHEN EXISTS (
    SELECT 1 FROM projects p JOIN items i ON i.project_id = p.id
    WHERE p.archived_at IS NOT NULL AND i.id IN (OLD.item_id, NEW.item_id)
)
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;

CREATE INDEX idx_items_guardrail_origin ON items(guardrail_origin_id)
WHERE guardrail_origin_id IS NOT NULL;

CREATE TRIGGER items_guardrail_origin_ref_immutable
BEFORE UPDATE OF guardrail_origin_ref ON items
WHEN NEW.guardrail_origin_ref IS NOT OLD.guardrail_origin_ref
BEGIN
    SELECT RAISE(ABORT, 'The guardrail origin reference is immutable');
END;

COMMIT;
