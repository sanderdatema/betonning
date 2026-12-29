CREATE TABLE wiki_recovery (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    installation TEXT NOT NULL,
    tenant TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('local', 'offline-legacy')),
    records_json TEXT NOT NULL
);
