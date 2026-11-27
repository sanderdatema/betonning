-- Bodies move to Hindsight only after the original text has been verified.
ALTER TABLE wiki_pages ADD COLUMN hindsight_digest TEXT;
ALTER TABLE wiki_revisions ADD COLUMN hindsight_digest TEXT;

CREATE TABLE hindsight_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER,
    document_id TEXT NOT NULL,
    history INTEGER NOT NULL CHECK(history IN (0, 1)),
    operation TEXT NOT NULL CHECK(operation IN ('upsert', 'delete')),
    payload TEXT
);
-- Cascades (including project deletion) must also remove remote originals.
CREATE TRIGGER remove_hindsight_revision BEFORE DELETE ON wiki_revisions
WHEN OLD.hindsight_digest IS NOT NULL OR EXISTS (
    SELECT 1 FROM hindsight_outbox WHERE document_id = 'revision-' || OLD.id AND history = 1
)
BEGIN
    INSERT INTO hindsight_outbox(project_id, document_id, history, operation)
    VALUES ((SELECT project_id FROM wiki_pages WHERE id=OLD.page_id), 'revision-' || OLD.id, 1, 'delete');
END;
CREATE TRIGGER remove_hindsight_page BEFORE DELETE ON wiki_pages
BEGIN
    -- Run before the page disappears so the revision trigger can find its scope.
    DELETE FROM wiki_revisions WHERE page_id=OLD.id;
    INSERT INTO hindsight_outbox(project_id, document_id, history, operation)
    SELECT OLD.project_id, 'page-' || OLD.id, 0, 'delete'
    WHERE OLD.hindsight_digest IS NOT NULL OR EXISTS (
        SELECT 1 FROM hindsight_outbox WHERE document_id = 'page-' || OLD.id AND history = 0
    );
END;
