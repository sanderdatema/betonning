CREATE TABLE blind_assessments (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    reviewer_id INTEGER NOT NULL REFERENCES users(id),
    criteria TEXT NOT NULL,
    options_json TEXT NOT NULL,
    correct_option_id TEXT NOT NULL,
    selected_option_id TEXT
);
