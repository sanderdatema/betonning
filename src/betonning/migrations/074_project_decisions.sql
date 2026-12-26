CREATE TABLE project_decisions (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('decision', 'pause', 'resume')),
    source TEXT NOT NULL,
    reason TEXT NOT NULL,
    scope_label TEXT COLLATE NOCASE,
    resume_condition TEXT,
    supersedes INTEGER UNIQUE,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, supersedes) REFERENCES project_decisions(project_id, id),
    CHECK (kind = 'decision' OR (scope_label IS NOT NULL AND resume_condition IS NOT NULL)),
    CHECK (kind != 'resume' OR supersedes IS NOT NULL)
);

CREATE INDEX project_decisions_pause_scope ON project_decisions(project_id, scope_label)
    WHERE kind = 'pause';
