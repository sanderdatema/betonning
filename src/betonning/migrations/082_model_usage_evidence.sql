-- Historical executions lack a decision-time snapshot.
ALTER TABLE execution_runs ADD COLUMN model_decision TEXT;

CREATE TABLE execution_outcomes (
    event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
    run_id INTEGER NOT NULL REFERENCES execution_runs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('correction', 'reopening', 'regression')),
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    rationale TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX execution_outcomes_run ON execution_outcomes(run_id);
