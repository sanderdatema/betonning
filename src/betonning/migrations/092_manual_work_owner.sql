ALTER TABLE items ADD COLUMN manual_work_owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL;

CREATE TRIGGER items_release_manual_work
AFTER UPDATE OF state_id, project_id, archived_at, deferred_until, human_test_pending ON items
WHEN NEW.manual_work_owner_id IS NOT NULL AND (
    NEW.project_id != OLD.project_id OR NEW.archived_at IS NOT NULL
    OR NEW.deferred_until IS NOT NULL OR NEW.human_test_pending
    OR NOT EXISTS (SELECT 1 FROM states WHERE id = NEW.state_id AND grp = 'started' AND NOT blocks_work)
)
BEGIN
    UPDATE items SET manual_work_owner_id = NULL WHERE id = NEW.id;
END;
