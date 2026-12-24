-- Convert both versions of each legacy rule in one transaction. Replaying
-- after a committed conversion finds no rule or proposal left on a task.
BEGIN IMMEDIATE;

CREATE TEMP TABLE rule_map (
    source_id INTEGER PRIMARY KEY,
    rule_id INTEGER NOT NULL UNIQUE,
    project_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    UNIQUE (project_id, seq)
);
INSERT INTO rule_map
SELECT i.id, (SELECT max(id) FROM items) + row_number() OVER (ORDER BY i.id),
       i.project_id, p.next_seq - 1 + row_number() OVER (PARTITION BY i.project_id ORDER BY i.seq)
FROM items i JOIN projects p ON p.id = i.project_id
LEFT JOIN item_guardrail_proposals c ON c.item_id = i.id
WHERE i.item_type = 'task' AND (i.guardrail_md IS NOT NULL OR c.item_id IS NOT NULL);

-- Never merge into a previously created rule or silently broaden a scope.
CREATE TEMP TABLE rule_check (
    valid INTEGER CONSTRAINT conflicting_guardrail_origin_or_scope CHECK (valid = 1)
);
INSERT OR ROLLBACK INTO rule_check
SELECT 0 FROM rule_map m
WHERE EXISTS (SELECT 1 FROM items WHERE guardrail_origin_id = m.source_id)
   OR EXISTS (
       SELECT 1 FROM item_guardrail_labels g
       JOIN items i ON i.id = g.item_id LEFT JOIN labels l ON l.id = g.label_id
       WHERE g.item_id = m.source_id AND
             (l.project_id IS NOT m.project_id OR i.guardrail_scope_kind <> 'labels')
   ) OR EXISTS (
       SELECT 1 FROM item_guardrail_proposal_labels g
       JOIN item_guardrail_proposals c ON c.item_id = g.item_id
       LEFT JOIN labels l ON l.id = g.label_id
       WHERE g.item_id = m.source_id AND
             (l.project_id IS NOT m.project_id OR c.scope_kind <> 'labels')
   );

-- Only this transaction sees the temporary restore. Keep all read-only
-- triggers installed, and restore the exact project timestamps before commit.
CREATE TEMP TABLE rule_archives AS
SELECT id, archived_at FROM projects
WHERE archived_at IS NOT NULL AND id IN (SELECT project_id FROM rule_map);
UPDATE projects SET archived_at = NULL WHERE id IN (SELECT id FROM rule_archives);
UPDATE projects SET next_seq = (
    SELECT max(seq) + 1 FROM rule_map WHERE project_id = projects.id
) WHERE id IN (SELECT project_id FROM rule_map);

INSERT OR ROLLBACK INTO items (
    id, project_id, seq, title, created_by, created_at, updated_at, archived_at,
    item_type, guardrail_origin_id, guardrail_origin_ref, guardrail_md,
    guardrail_review_by, guardrail_set_by, guardrail_set_at, guardrail_lifted_at,
    guardrail_review_asked_at, guardrail_scope_kind
)
SELECT m.rule_id, i.project_id, m.seq, i.title, coalesce(i.guardrail_set_by, c.proposed_by),
       coalesce(i.guardrail_set_at, c.proposed_at, i.created_at),
       coalesce(c.proposed_at, i.guardrail_lifted_at, i.guardrail_set_at, i.updated_at),
       i.archived_at, 'guardrail', i.id, p.key || '-' || i.seq, i.guardrail_md,
       i.guardrail_review_by, i.guardrail_set_by, i.guardrail_set_at, i.guardrail_lifted_at,
       i.guardrail_review_asked_at, i.guardrail_scope_kind
FROM rule_map m JOIN items i ON i.id = m.source_id JOIN projects p ON p.id = i.project_id
LEFT JOIN item_guardrail_proposals c ON c.item_id = i.id;

-- Keep pending review IDs and options so existing answer links still work.
-- Completed reviews and unrelated discussion remain on the original task.
UPDATE comments SET item_id = m.rule_id
FROM rule_map m
WHERE comments.item_id = m.source_id AND comments.kind = 'question'
  AND comments.answered_at IS NULL AND comments.withdrawn_at IS NULL
  AND comments.author_id = (SELECT id FROM users WHERE handle = 'triage')
  AND ltrim(comments.body_md, char(9, 10, 11, 12, 13, 32)) GLOB '[[]Guardrail-review]*';

-- Undo only the temporary assignment to the addressed reviewer. Another
-- open question or a subsequent reassignment keeps the task with its owner.
UPDATE items SET assignee_id = c.prior_assignee_id
FROM rule_map m JOIN comments c ON c.item_id = m.rule_id
JOIN users u ON u.active = 1 AND u.kind = 'human'
WHERE items.id = m.source_id AND items.assignee_id = u.id
  AND c.prior_assignee_id IS NOT NULL
  AND instr(c.body_md, '@' || u.handle || ' ') > 0
  AND NOT EXISTS (
      SELECT 1 FROM comments q WHERE q.item_id = m.source_id
      AND q.kind = 'question' AND q.answered_at IS NULL AND q.withdrawn_at IS NULL
  );

UPDATE item_guardrail_labels SET item_id = m.rule_id
FROM rule_map m WHERE item_id = m.source_id;

-- Both proposal parents must exist while reparenting their scope rows.
INSERT INTO item_guardrail_proposals
    (item_id, kind, guardrail_md, review_by, reason, proposed_by, proposed_at, scope_kind)
SELECT m.rule_id, c.kind, c.guardrail_md, c.review_by, c.reason, c.proposed_by,
       c.proposed_at, c.scope_kind
FROM item_guardrail_proposals c JOIN rule_map m ON m.source_id = c.item_id;
UPDATE item_guardrail_proposal_labels SET item_id = m.rule_id
FROM rule_map m WHERE item_id = m.source_id;
DELETE FROM item_guardrail_proposals WHERE item_id IN (SELECT source_id FROM rule_map);

UPDATE items SET guardrail_md = NULL, guardrail_review_by = NULL, guardrail_set_by = NULL,
    guardrail_set_at = NULL, guardrail_lifted_at = NULL, guardrail_review_asked_at = NULL,
    guardrail_scope_kind = 'project'
WHERE id IN (SELECT source_id FROM rule_map);

UPDATE projects SET archived_at = a.archived_at FROM rule_archives a WHERE projects.id = a.id;
DROP TABLE rule_archives;
DROP TABLE rule_check;
DROP TABLE rule_map;
COMMIT;
