CREATE TABLE evaluation_findings (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    category TEXT NOT NULL CHECK (category IN (
        'bug', 'suspicion', 'improvement', 'design_question', 'preference', 'performance', 'limitation'
    )),
    title TEXT NOT NULL,
    notes_md TEXT,
    evidence_md TEXT,
    origin TEXT NOT NULL,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    request_id TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'rejected', 'linked', 'converted')),
    UNIQUE(item_id, created_by, request_id)
);

CREATE INDEX evaluation_findings_item ON evaluation_findings(item_id, status, id);

CREATE TABLE evaluation_decisions (
    id INTEGER PRIMARY KEY,
    finding_id INTEGER NOT NULL REFERENCES evaluation_findings(id) ON DELETE CASCADE,
    decision TEXT NOT NULL CHECK (decision IN ('open', 'rejected', 'linked', 'converted')),
    reason TEXT NOT NULL,
    followup_item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    decided_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    decided_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (decision IN ('linked', 'converted') OR followup_item_id IS NULL)
);

CREATE INDEX evaluation_decisions_finding ON evaluation_decisions(finding_id, id);
