CREATE TABLE wiki_storage (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL CHECK (mode IN ('local', 'hindsight'))
);

INSERT INTO wiki_storage(id, mode)
SELECT 1, CASE WHEN legacy_wiki_configured()
    OR EXISTS (SELECT 1 FROM wiki_pages WHERE hindsight_digest IS NOT NULL)
    OR EXISTS (SELECT 1 FROM wiki_revisions WHERE hindsight_digest IS NOT NULL)
    OR EXISTS (SELECT 1 FROM hindsight_outbox)
    OR EXISTS (SELECT 1 FROM hindsight_ticket_sources)
    OR EXISTS (SELECT 1 FROM hindsight_ticket_feed)
    THEN 'hindsight' ELSE 'local' END;

CREATE VIRTUAL TABLE wiki_fts USING fts5(
    slug, title, body_md, content='wiki_pages', content_rowid='id'
);
INSERT INTO wiki_fts(wiki_fts) VALUES('rebuild');

CREATE TRIGGER wiki_fts_insert AFTER INSERT ON wiki_pages BEGIN
    INSERT INTO wiki_fts(rowid, slug, title, body_md)
    VALUES (NEW.id, NEW.slug, NEW.title, NEW.body_md);
END;
CREATE TRIGGER wiki_fts_delete AFTER DELETE ON wiki_pages BEGIN
    INSERT INTO wiki_fts(wiki_fts, rowid, slug, title, body_md)
    VALUES ('delete', OLD.id, OLD.slug, OLD.title, OLD.body_md);
END;
CREATE TRIGGER wiki_fts_update AFTER UPDATE OF slug, title, body_md ON wiki_pages BEGIN
    INSERT INTO wiki_fts(wiki_fts, rowid, slug, title, body_md)
    VALUES ('delete', OLD.id, OLD.slug, OLD.title, OLD.body_md);
    INSERT INTO wiki_fts(rowid, slug, title, body_md)
    VALUES (NEW.id, NEW.slug, NEW.title, NEW.body_md);
END;

DROP TRIGGER remove_hindsight_revision;
CREATE TRIGGER remove_hindsight_revision BEFORE DELETE ON wiki_revisions
WHEN (SELECT mode FROM wiki_storage WHERE id=1) = 'hindsight' AND (
    OLD.hindsight_digest IS NOT NULL OR EXISTS (
        SELECT 1 FROM hindsight_outbox WHERE document_id = 'revision-' || OLD.id AND history = 1
    )
)
BEGIN
    INSERT INTO hindsight_outbox(project_id, document_id, history, operation)
    VALUES ((SELECT project_id FROM wiki_pages WHERE id=OLD.page_id), 'revision-' || OLD.id, 1, 'delete');
END;

DROP TRIGGER remove_hindsight_page;
CREATE TRIGGER remove_hindsight_page BEFORE DELETE ON wiki_pages
WHEN (SELECT mode FROM wiki_storage WHERE id=1) = 'hindsight'
BEGIN
    DELETE FROM wiki_revisions WHERE page_id=OLD.id;
    INSERT INTO hindsight_outbox(project_id, document_id, history, operation)
    SELECT OLD.project_id, 'page-' || OLD.id, 0, 'delete'
    WHERE OLD.hindsight_digest IS NOT NULL OR EXISTS (
        SELECT 1 FROM hindsight_outbox WHERE document_id = 'page-' || OLD.id AND history = 0
    );
END;
