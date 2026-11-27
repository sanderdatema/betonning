-- Verified storage moves preserve the logical contents of archived sources.
DROP TRIGGER archived_wiki_pages_update;
CREATE TRIGGER archived_wiki_pages_update
BEFORE UPDATE ON wiki_pages
WHEN NOT verified_storage_move('wiki_pages', OLD.id)
 AND EXISTS (SELECT 1 FROM projects p WHERE p.archived_at IS NOT NULL AND ((p.id = OLD.project_id) OR (p.id = NEW.project_id)))
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;

DROP TRIGGER archived_wiki_revisions_update;
CREATE TRIGGER archived_wiki_revisions_update
BEFORE UPDATE ON wiki_revisions
WHEN NOT verified_storage_move('wiki_revisions', OLD.id)
 AND EXISTS (SELECT 1 FROM projects p WHERE p.archived_at IS NOT NULL AND ((p.id IN (SELECT project_id FROM wiki_pages WHERE id = OLD.page_id)) OR (p.id IN (SELECT project_id FROM wiki_pages WHERE id = NEW.page_id))))
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;
