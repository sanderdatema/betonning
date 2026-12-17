CREATE TABLE model_classes_new (
    harness TEXT NOT NULL,
    class TEXT NOT NULL CHECK (class IN ('routine', 'standaard', 'complex', 'zeer-complex')),
    model TEXT NOT NULL,
    PRIMARY KEY (harness, class)
);
INSERT INTO model_classes_new SELECT harness, class, model FROM model_classes;
DROP TABLE model_classes;
ALTER TABLE model_classes_new RENAME TO model_classes;

INSERT INTO labels (project_id, name, color)
SELECT p.id, 'zeer-complex', '#95a5a6' FROM projects p
WHERE p.archived_at IS NULL AND NOT EXISTS (
    SELECT 1 FROM labels l WHERE l.project_id = p.id AND l.name = 'zeer-complex' COLLATE NOCASE
);
