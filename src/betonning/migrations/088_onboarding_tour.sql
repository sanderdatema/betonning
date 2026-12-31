CREATE TABLE onboarding_tour_completions (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE
);
