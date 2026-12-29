CREATE TABLE wiki_passages (
    id INTEGER PRIMARY KEY,
    page_id INTEGER NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    slug TEXT NOT NULL,
    heading TEXT NOT NULL,
    heading_start INTEGER NOT NULL,
    body_md TEXT NOT NULL,
    body_start INTEGER NOT NULL
);
CREATE INDEX wiki_passages_page ON wiki_passages(page_id);

CREATE VIRTUAL TABLE wiki_passages_fts USING fts5(
    title, slug, heading, body_md, content='wiki_passages', content_rowid='id'
);

CREATE TRIGGER wiki_passages_fts_insert AFTER INSERT ON wiki_passages BEGIN
    INSERT INTO wiki_passages_fts(rowid, title, slug, heading, body_md)
    VALUES (NEW.id, NEW.title, NEW.slug, NEW.heading, NEW.body_md);
END;
CREATE TRIGGER wiki_passages_fts_delete AFTER DELETE ON wiki_passages BEGIN
    INSERT INTO wiki_passages_fts(wiki_passages_fts, rowid, title, slug, heading, body_md)
    VALUES ('delete', OLD.id, OLD.title, OLD.slug, OLD.heading, OLD.body_md);
END;

CREATE TRIGGER wiki_passages_insert AFTER INSERT ON wiki_pages
WHEN NEW.hindsight_digest IS NULL BEGIN
    INSERT INTO wiki_passages(page_id, title, slug, heading, heading_start, body_md, body_start)
    SELECT NEW.id, NEW.title, NEW.slug, value->>0, value->>1, value->>2, value->>3
    FROM json_each(wiki_passages_json(NEW.body_md));
END;

CREATE TRIGGER wiki_passages_update AFTER UPDATE OF title, slug, body_md, hindsight_digest ON wiki_pages
WHEN NEW.title IS NOT OLD.title OR NEW.slug IS NOT OLD.slug OR NEW.body_md IS NOT OLD.body_md
     OR NEW.hindsight_digest IS NOT OLD.hindsight_digest BEGIN
    DELETE FROM wiki_passages WHERE page_id = NEW.id;
    INSERT INTO wiki_passages(page_id, title, slug, heading, heading_start, body_md, body_start)
    SELECT NEW.id, NEW.title, NEW.slug, value->>0, value->>1, value->>2, value->>3
    FROM json_each(wiki_passages_json(NEW.body_md))
    WHERE NEW.hindsight_digest IS NULL;
END;

INSERT INTO wiki_passages(page_id, title, slug, heading, heading_start, body_md, body_start)
SELECT w.id, w.title, w.slug, value->>0, value->>1, value->>2, value->>3
FROM wiki_pages w, json_each(wiki_passages_json(w.body_md))
WHERE w.hindsight_digest IS NULL;

DROP TRIGGER wiki_fts_insert;
DROP TRIGGER wiki_fts_delete;
DROP TRIGGER wiki_fts_update;
DROP TABLE wiki_fts;
