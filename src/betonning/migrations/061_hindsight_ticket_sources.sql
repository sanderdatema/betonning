-- Track remote sources separately from tickets so cleanup survives a transfer or cascade.
CREATE TABLE hindsight_ticket_sources (
    project_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 1,
    delivered INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    changed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY(project_id, item_id)
);

-- Arm change capture only when the Hindsight ticket feed is running and enabled.
-- An empty starting queue prevents a backend switch from sending old tickets.
CREATE TABLE hindsight_ticket_feed (enabled INTEGER PRIMARY KEY CHECK(enabled=1));
CREATE VIEW hindsight_ticket_touch AS SELECT item_id FROM hindsight_ticket_sources WHERE 0;
CREATE TRIGGER hindsight_ticket_enqueue INSTEAD OF INSERT ON hindsight_ticket_touch
WHEN EXISTS (SELECT 1 FROM hindsight_ticket_feed)
BEGIN
    INSERT INTO hindsight_ticket_sources(project_id,item_id)
    SELECT i.project_id,i.id FROM items i
    JOIN projects p ON p.id=i.project_id JOIN states s ON s.id=i.state_id
    WHERE i.id=NEW.item_id AND i.archived_at IS NULL AND p.archived_at IS NULL
      AND p.wiki_compile_enabled=1 AND s.grp IN ('completed','cancelled')
    ON CONFLICT(project_id,item_id) DO UPDATE SET generation=generation+1,
        attempts=0, changed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now');
END;

CREATE TRIGGER hindsight_ticket_added AFTER INSERT ON items
BEGIN
    INSERT INTO hindsight_ticket_touch VALUES(NEW.id);
END;

CREATE TRIGGER hindsight_ticket_changed
AFTER UPDATE OF title, description_md, seq, project_id, state_id, archived_at ON items
WHEN NEW.title IS NOT OLD.title OR NEW.description_md IS NOT OLD.description_md
  OR NEW.seq IS NOT OLD.seq OR NEW.project_id IS NOT OLD.project_id
  OR NEW.state_id IS NOT OLD.state_id OR NEW.archived_at IS NOT OLD.archived_at
BEGIN
    INSERT INTO hindsight_ticket_touch VALUES(NEW.id);
END;

CREATE TRIGGER hindsight_ticket_comment_added AFTER INSERT ON comments
BEGIN
    INSERT INTO hindsight_ticket_touch VALUES(NEW.item_id);
END;

CREATE TRIGGER hindsight_ticket_comment_changed
AFTER UPDATE OF body_md, answer_text, answer_option_index, question_options, withdrawn_at ON comments
BEGIN
    INSERT INTO hindsight_ticket_touch VALUES(NEW.item_id);
END;

CREATE TRIGGER hindsight_ticket_comment_deleted AFTER DELETE ON comments
BEGIN
    INSERT INTO hindsight_ticket_touch VALUES(OLD.item_id);
END;
