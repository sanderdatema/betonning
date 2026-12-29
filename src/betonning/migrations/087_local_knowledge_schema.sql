-- The startup preflight verifies the transfer before starting the migration.
-- Recheck the disposable storage state under the migration's write lock.
CREATE TEMP TABLE knowledge_transfer_check (ready INTEGER NOT NULL CHECK (ready = 1));
INSERT INTO knowledge_transfer_check
SELECT (SELECT mode FROM wiki_storage WHERE id=1) = 'local'
   AND NOT EXISTS (SELECT 1 FROM wiki_pages WHERE hindsight_digest IS NOT NULL)
   AND NOT EXISTS (SELECT 1 FROM wiki_revisions WHERE hindsight_digest IS NOT NULL)
   AND NOT EXISTS (SELECT 1 FROM hindsight_outbox)
   AND NOT EXISTS (SELECT 1 FROM hindsight_ticket_feed)
   AND NOT EXISTS (SELECT 1 FROM hindsight_ticket_sources WHERE generation != delivered OR attempts != 0)
   AND NOT EXISTS (SELECT 1 FROM wiki_recovery WHERE phase != 'local')
   AND ((SELECT user_version FROM pragma_user_version) < 60
        OR EXISTS (SELECT 1 FROM wiki_recovery WHERE id=1 AND phase='local'));
DROP TABLE knowledge_transfer_check;

DROP TRIGGER hindsight_ticket_added;
DROP TRIGGER hindsight_ticket_changed;
DROP TRIGGER hindsight_ticket_comment_added;
DROP TRIGGER hindsight_ticket_comment_changed;
DROP TRIGGER hindsight_ticket_comment_deleted;
DROP TRIGGER hindsight_ticket_enqueue;
DROP VIEW hindsight_ticket_touch;
DROP TABLE hindsight_ticket_sources;
DROP TABLE hindsight_ticket_feed;

DROP TRIGGER remove_hindsight_revision;
DROP TRIGGER remove_hindsight_page;
DROP TRIGGER remember_hindsight_chars;
DROP TRIGGER wiki_passages_insert;
DROP TRIGGER wiki_passages_update;
DROP TRIGGER archived_wiki_pages_update;
DROP TRIGGER archived_wiki_revisions_update;
DROP TABLE hindsight_outbox;
DROP TABLE wiki_storage;
DROP TABLE wiki_recovery;
ALTER TABLE wiki_pages DROP COLUMN hindsight_digest;
ALTER TABLE wiki_pages DROP COLUMN hindsight_chars;
ALTER TABLE wiki_revisions DROP COLUMN hindsight_digest;

DROP INDEX idx_items_wiki_compiled;
ALTER TABLE items DROP COLUMN wiki_compiled_at;
ALTER TABLE items DROP COLUMN wiki_compile_attempts;
ALTER TABLE items DROP COLUMN wiki_compile_error_at;
ALTER TABLE projects RENAME COLUMN wiki_compile_enabled TO knowledge_ticket_reuse;
DELETE FROM llm_daily_usage WHERE category = 'wiki-compiler';

CREATE TRIGGER wiki_passages_insert AFTER INSERT ON wiki_pages BEGIN
    INSERT INTO wiki_passages(page_id, title, slug, heading, heading_start, body_md, body_start)
    SELECT NEW.id, NEW.title, NEW.slug, value->>0, value->>1, value->>2, value->>3
    FROM json_each(wiki_passages_json(NEW.body_md));
END;

CREATE TRIGGER wiki_passages_update AFTER UPDATE OF title, slug, body_md ON wiki_pages
WHEN NEW.title IS NOT OLD.title OR NEW.slug IS NOT OLD.slug OR NEW.body_md IS NOT OLD.body_md BEGIN
    DELETE FROM wiki_passages WHERE page_id = NEW.id;
    INSERT INTO wiki_passages(page_id, title, slug, heading, heading_start, body_md, body_start)
    SELECT NEW.id, NEW.title, NEW.slug, value->>0, value->>1, value->>2, value->>3
    FROM json_each(wiki_passages_json(NEW.body_md));
END;

CREATE TRIGGER archived_wiki_pages_update BEFORE UPDATE ON wiki_pages
WHEN EXISTS (
    SELECT 1 FROM projects p WHERE p.archived_at IS NOT NULL
      AND (p.id = OLD.project_id OR p.id = NEW.project_id)
)
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;

CREATE TRIGGER archived_wiki_revisions_update BEFORE UPDATE ON wiki_revisions
WHEN EXISTS (
    SELECT 1 FROM projects p JOIN wiki_pages w ON w.project_id = p.id
    WHERE p.archived_at IS NOT NULL AND (w.id = OLD.page_id OR w.id = NEW.page_id)
)
BEGIN
    SELECT RAISE(ABORT, 'archived_project_readonly');
END;
