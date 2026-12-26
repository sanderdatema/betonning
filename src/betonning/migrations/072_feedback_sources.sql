CREATE TABLE feedback_sources (
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    source_item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    PRIMARY KEY (item_id, source_item_id)
);
CREATE INDEX feedback_sources_source ON feedback_sources(source_item_id);
