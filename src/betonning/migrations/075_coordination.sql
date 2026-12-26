CREATE TABLE item_coordination (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    owner TEXT,
    scope TEXT,
    files_json TEXT NOT NULL DEFAULT '[]',
    interface_version TEXT,
    integration_status TEXT
);
