CREATE TABLE work_packages (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    goal TEXT NOT NULL,
    selection TEXT NOT NULL,
    excluded_refs TEXT NOT NULL,
    exclusions TEXT NOT NULL,
    stop_conditions TEXT NOT NULL,
    valid_until TEXT NOT NULL,
    approved_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    approved_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX work_packages_project ON work_packages(project_id, id);
