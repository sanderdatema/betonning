ALTER TABLE items ADD COLUMN coordination_only INTEGER NOT NULL DEFAULT 0
    CHECK (coordination_only IN (0, 1));
