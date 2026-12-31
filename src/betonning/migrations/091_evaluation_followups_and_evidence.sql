ALTER TABLE evaluation_findings ADD COLUMN followup_proposal TEXT;
ALTER TABLE evaluation_findings ADD COLUMN proposed_item_id INTEGER REFERENCES items(id) ON DELETE SET NULL;

-- Preserve the requested ID for repeat submissions and missing evidence. The
-- nullable link prevents a deleted attachment from resolving to a reused ID.
CREATE TABLE evaluation_evidence_attachments (
    finding_id INTEGER NOT NULL REFERENCES evaluation_findings(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    requested_attachment_id INTEGER NOT NULL,
    attachment_id INTEGER REFERENCES attachments(id) ON DELETE SET NULL,
    PRIMARY KEY (finding_id, position),
    UNIQUE (finding_id, requested_attachment_id)
);

CREATE INDEX evaluation_proposed_items ON evaluation_findings(proposed_item_id) WHERE proposed_item_id IS NOT NULL;
CREATE INDEX evaluation_evidence_attachment ON evaluation_evidence_attachments(attachment_id) WHERE attachment_id IS NOT NULL;
