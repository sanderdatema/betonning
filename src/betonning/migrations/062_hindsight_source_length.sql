-- Keep enough catalogue information to budget an original without fetching it.
ALTER TABLE wiki_pages ADD COLUMN hindsight_chars INTEGER;
CREATE TRIGGER remember_hindsight_chars AFTER UPDATE OF hindsight_digest ON wiki_pages
WHEN OLD.hindsight_digest IS NULL AND NEW.hindsight_digest IS NOT NULL
BEGIN
    UPDATE wiki_pages SET hindsight_chars=length(OLD.body_md) WHERE id=NEW.id;
END;
