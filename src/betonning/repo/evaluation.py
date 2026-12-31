"""Ticket observations and their append-only human decisions."""
from __future__ import annotations

import json

from .. import credential_policy, db
from ..outbound import outbound
from . import attachments, events, items, projects, relations


class EvaluationError(Exception):
    pass


_FINDINGS = """
    SELECT f.*, u.handle AS reporter, p.key AS proposed_project,
           p.key || '-' || i.seq AS proposed_ref, i.title AS proposed_title,
           s.name AS proposed_state
    FROM evaluation_findings f
    LEFT JOIN users u ON u.id = f.created_by
    LEFT JOIN items i ON i.id = f.proposed_item_id
    LEFT JOIN projects p ON p.id = i.project_id
    LEFT JOIN states s ON s.id = i.state_id
    WHERE f.item_id = ?
"""

_DECISIONS = """
    SELECT d.*, u.handle AS reviewer, target.key AS target_project,
           target.key || '-' || i.seq AS followup_ref, i.title AS followup_title,
           s.name AS followup_state
    FROM evaluation_decisions d
    LEFT JOIN users u ON u.id = d.decided_by
    LEFT JOIN items i ON i.id = d.followup_item_id
    LEFT JOIN projects target ON target.id = i.project_id
    LEFT JOIN states s ON s.id = i.state_id
"""


def _ref(ticket_ref, finding_id):
    return f"{ticket_ref}/evaluation/{finding_id}"


def _ticket_ref(conn, item):
    project = conn.execute("SELECT key FROM projects WHERE id = ?", (item["project_id"],)).fetchone()
    return f"{project['key']}-{item['seq']}"


def _source(conn, ref, user, *, write=False):
    try:
        item = items.get_by_ref(conn, ref)
    except (ValueError, OverflowError):
        raise EvaluationError("ticket_missing") from None
    if not items.is_task(item):
        raise EvaluationError("ticket_missing")
    if write:
        projects.require_writable(conn, item["project_id"])
        if item["archived_at"]:
            raise EvaluationError("archived")
        if user["kind"] == "agent" and item["locked_at"]:
            raise EvaluationError("locked")
    return item


def _can_read(user, project):
    allowed = credential_policy.projects(user)
    return (
        project is not None
        and "read" in credential_policy.scopes(user)
        and (allowed is None or project.upper() in allowed)
    )


def _visible_decision(row, user):
    follows_ticket = row["decision"] in ("linked", "converted")
    visible = not follows_ticket or _can_read(user, row["target_project"])
    return {
        "decision": row["decision"],
        "reason": row["reason"] if visible else None,
        "followup_ref": row["followup_ref"] if visible else None,
        "followup_title": row["followup_title"] if visible else None,
        "followup_state": row["followup_state"] if visible else None,
        "decided_by": row["reviewer"],
        "decided_at": row["decided_at"],
    }


def _visible_proposal(finding, user):
    raw = finding["followup_proposal"]
    if raw is None:
        return None
    proposal = json.loads(raw)
    if proposal["kind"] == "draft":
        return proposal
    visible = _can_read(user, finding["proposed_project"])
    return {
        "kind": "existing",
        "ref": finding["proposed_ref"] if visible else None,
        "title": finding["proposed_title"] if visible else None,
        "state": finding["proposed_state"] if visible else None,
    }


def _evidence(conn, findings):
    evidence: dict[int, list[tuple[int, dict | None]]] = {finding["id"]: [] for finding in findings}
    if evidence:
        placeholders = ", ".join("?" for finding in evidence)
        for row in conn.execute(
            f"""SELECT e.finding_id, e.requested_attachment_id, a.id, a.filename, a.sha256, a.content_type
                FROM evaluation_evidence_attachments e
                JOIN evaluation_findings f ON f.id = e.finding_id
                LEFT JOIN attachments a ON a.id = e.attachment_id AND a.item_id = f.item_id
                WHERE e.finding_id IN ({placeholders}) ORDER BY e.finding_id, e.position""",
            tuple(evidence),
        ):
            metadata = None
            if row["id"] is not None:
                metadata = {field: row[field] for field in ("id", "filename", "sha256", "content_type")}
                metadata["url"] = attachments.url_for(row["sha256"])
            evidence[row["finding_id"]].append((row["requested_attachment_id"], metadata))
    return evidence


def _serialize(finding, ticket_ref, decisions, evidence, user):
    latest = decisions[-1] if decisions else {}
    return {
        "id": finding["id"],
        "ref": _ref(ticket_ref, finding["id"]),
        "category": finding["category"],
        "title": finding["title"],
        "notes_md": finding["notes_md"],
        "evidence_md": finding["evidence_md"],
        "evidence_attachment_ids": [attachment_id for attachment_id, _ in evidence],
        "evidence_attachments": [metadata for _, metadata in evidence if metadata is not None],
        "origin": finding["origin"],
        "created_by": finding["reporter"],
        "created_at": finding["created_at"],
        "status": finding["status"],
        "followup_proposal": _visible_proposal(finding, user),
        "followup_ref": latest.get("followup_ref"),
        "followup_title": latest.get("followup_title"),
        "followup_state": latest.get("followup_state"),
        "decisions": decisions,
    }


def list_findings(conn, ref, user, *, status, limit, offset):
    item = _source(conn, ref, user)
    query = _FINDINGS
    params = [item["id"]]
    if status is not None:
        query += " AND f.status = ?"
        params.append(status)
    page = conn.execute(query + " ORDER BY f.id DESC LIMIT ? OFFSET ?", (*params, limit + 1, offset)).fetchall()
    findings = page[:limit]
    decisions: dict[int, list[dict]] = {finding["id"]: [] for finding in findings}
    if findings:
        placeholders = ", ".join("?" for finding in findings)
        for row in conn.execute(
            _DECISIONS + f" WHERE d.finding_id IN ({placeholders}) ORDER BY d.id", tuple(decisions),
        ):
            decisions[row["finding_id"]].append(_visible_decision(row, user))
    ticket_ref = _ticket_ref(conn, item)
    evidence = _evidence(conn, findings)
    return {
        "items": [
            _serialize(row, ticket_ref, decisions[row["id"]], evidence[row["id"]], user)
            for row in findings
        ],
        "next_offset": offset + limit if len(page) > limit else None,
    }


def outstanding(conn, item_id):
    refs = [
        _ref(row["ticket_ref"], row["id"])
        for row in conn.execute(
            """SELECT f.id, p.key || '-' || i.seq AS ticket_ref
               FROM evaluation_findings f
               JOIN items i ON i.id = f.item_id JOIN projects p ON p.id = i.project_id
               WHERE f.item_id = ? AND f.status = 'open' ORDER BY f.id""",
            (item_id,),
        )
    ]
    return {"count": len(refs), "refs": refs}


def recent_reviewed_for_project(conn, project_id, *, limit):
    rows = conn.execute(
        """SELECT f.id, f.item_id, p.key || '-' || i.seq AS source_ref, f.title,
                  f.notes_md, f.evidence_md, f.status,
                  CASE WHEN target.project_id = i.project_id AND target.archived_at IS NULL
                       THEN p.key || '-' || target.seq END AS followup_ref
           FROM items i
           JOIN projects p ON p.id = i.project_id
           JOIN evaluation_findings f ON f.item_id = i.id
           JOIN evaluation_decisions d ON d.finding_id = f.id AND d.decision = f.status
           LEFT JOIN items target ON target.id = d.followup_item_id
           WHERE i.project_id = ? AND i.archived_at IS NULL AND p.archived_at IS NULL
             AND f.status IN ('linked', 'converted')
           ORDER BY d.id DESC LIMIT ?""",
        (project_id, limit),
    )
    return [dict(row) | {"finding_ref": _ref(row["source_ref"], row["id"])} for row in rows]


def _saved(conn, item, finding, user):
    decisions = conn.execute(_DECISIONS + " WHERE d.finding_id = ? ORDER BY d.id", (finding["id"],))
    ticket_ref = _ticket_ref(conn, item)
    project, _ = items.parse_ref(ticket_ref)
    evidence = _evidence(conn, [finding])[finding["id"]] if _can_read(user, project) else []
    return _serialize(
        finding, ticket_ref, [_visible_decision(row, user) for row in decisions], evidence, user,
    )


def record_finding(
    conn, ref, user, *, category, title, notes_md, evidence_md, origin, request_id,
    followup_proposal=None, evidence_attachment_ids=(),
):
    origin = origin or user["kind"]
    if followup_proposal is not None and followup_proposal["kind"] == "existing":
        key, seq = items.parse_ref(followup_proposal["ref"])
        followup_proposal = {"kind": "existing", "ref": f"{key.upper()}-{seq}"}
    proposal_json = json.dumps(followup_proposal, sort_keys=True) if followup_proposal is not None else None
    fields = (category, title, notes_md, evidence_md, origin, proposal_json)
    evidence_ids = list(evidence_attachment_ids)
    with db.transaction(conn):
        item = _source(conn, ref, user, write=True)
        if evidence_ids and not _can_read(user, items.parse_ref(ref)[0]):
            raise EvaluationError("target_forbidden")
        if request_id:
            previous = conn.execute(
                _FINDINGS + " AND f.created_by = ? AND f.request_id = ?",
                (item["id"], user["id"], request_id),
            ).fetchone()
            if previous is not None:
                previous_fields = tuple(previous[name] for name in (
                    "category", "title", "notes_md", "evidence_md", "origin", "followup_proposal",
                ))
                if fields != previous_fields:
                    raise EvaluationError("request_reuse")
                saved = _saved(conn, item, previous, user)
                if saved["evidence_attachment_ids"] != evidence_ids:
                    raise EvaluationError("request_reuse")
                return saved
        proposed_item_id = None
        if followup_proposal is not None and followup_proposal["kind"] == "existing":
            proposed_item_id = _link_target(conn, item, followup_proposal["ref"], user)["id"]
        if evidence_ids:
            placeholders = ", ".join("?" for attachment_id in evidence_ids)
            count = conn.execute(
                f"SELECT COUNT(*) FROM attachments WHERE item_id = ? AND id IN ({placeholders})",
                (item["id"], *evidence_ids),
            ).fetchone()[0]
            if count != len(evidence_ids):
                raise EvaluationError("invalid_evidence")
        finding_id = conn.execute(
            """INSERT INTO evaluation_findings
               (item_id, category, title, notes_md, evidence_md, origin, followup_proposal,
                proposed_item_id, created_by, request_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (item["id"], *fields, proposed_item_id, user["id"], request_id),
        ).lastrowid
        conn.executemany(
            """INSERT INTO evaluation_evidence_attachments
               (finding_id, position, requested_attachment_id, attachment_id) VALUES (?, ?, ?, ?)""",
            ((finding_id, position, attachment_id, attachment_id) for position, attachment_id in enumerate(evidence_ids)),
        )
        finding = conn.execute(_FINDINGS + " AND f.id = ?", (item["id"], finding_id)).fetchone()
        events.record(
            conn, type="evaluation.recorded", item_id=item["id"], actor_id=user["id"],
            payload={"finding_id": finding_id}, observe_execution=False,
        )
        return _saved(conn, item, finding, user)


def _link_target(conn, source, ref, user, *, retry=False):
    key, _ = items.parse_ref(ref)
    if not _can_read(user, key):
        raise EvaluationError("target_forbidden")
    target = items.get_by_ref(conn, ref)
    return _validate_target(conn, source, target, retry=retry)


def _validate_target(conn, source, target, *, retry=False):
    if not items.is_task(target) or target["id"] == source["id"]:
        raise EvaluationError("invalid_target")
    if not retry:
        projects.require_writable(conn, target["project_id"])
        if target["archived_at"]:
            raise EvaluationError("invalid_target")
    return target


def _create_followup(conn, source, finding, user, proposal):
    backlog = conn.execute(
        """SELECT id FROM states WHERE project_id = ? AND grp = 'backlog'
           AND blocks_work = 1 AND name != 'deferred' COLLATE NOCASE
           ORDER BY (name = 'backlog' COLLATE NOCASE) DESC, is_default DESC, sort_order, id
           LIMIT 1""",
        (source["project_id"],),
    ).fetchone()
    if backlog is None:
        raise EvaluationError("missing_backlog")
    if proposal is None:
        source_ref = _ref(_ticket_ref(conn, source), finding["id"])
        description = [outbound("evaluation.followup_origin", ref=source_ref)]
        if finding["notes_md"]:
            description.append(finding["notes_md"])
        if finding["evidence_md"]:
            description.append(outbound("evaluation.followup_evidence", evidence=finding["evidence_md"]))
        fields = {"title": finding["title"], "description_md": "\n\n".join(description)}
    else:
        fields = {field: proposal[field] for field in ("title", "description_md", "plan_md")}
    target = items.create(
        conn, project_id=source["project_id"], state_id=backlog["id"], created_by=user["id"], **fields,
    )
    payload = {"ref": _ticket_ref(conn, target), "title": target["title"]}
    if proposal is not None:
        payload["plan_md"] = {"changed": True, "cleared": False}
    events.record(
        conn, type="item.created", item_id=target["id"], actor_id=user["id"],
        payload=payload, observe_execution=False,
    )
    return target


def decide(conn, ref, finding_id, user, *, decision, reason, followup_ref):
    if user["kind"] != "human":
        raise EvaluationError("human_only")
    with db.transaction(conn):
        item = _source(conn, ref, user, write=True)
        finding = conn.execute(_FINDINGS + " AND f.id = ?", (item["id"], finding_id)).fetchone()
        if finding is None:
            raise EvaluationError("finding_missing")
        previous = conn.execute(
            _DECISIONS + " WHERE d.finding_id = ? ORDER BY d.id DESC LIMIT 1", (finding_id,),
        ).fetchone()
        is_resolved = finding["status"] != "open"
        proposal = json.loads(finding["followup_proposal"]) if finding["followup_proposal"] is not None else None
        target = None
        if decision == "linked":
            if followup_ref is not None:
                target = _link_target(conn, item, followup_ref, user, retry=is_resolved)
            elif finding["proposed_item_id"] is not None:
                if not _can_read(user, finding["proposed_project"]):
                    raise EvaluationError("target_forbidden")
                target = _validate_target(conn, item, items.get(conn, finding["proposed_item_id"]), retry=is_resolved)
            else:
                raise EvaluationError("invalid_target")
        if (
            previous is not None and previous["decision"] == decision and previous["reason"] == reason
            and (target is None or previous["followup_item_id"] == target["id"])
            and (decision != "open" or previous["decided_by"] == user["id"])
        ):
            return _saved(conn, item, finding, user)
        if is_resolved:
            raise EvaluationError("already_resolved")
        if decision == "converted":
            if proposal is not None and proposal["kind"] == "existing":
                raise EvaluationError("proposal_requires_link")
            target = _create_followup(conn, item, finding, user, proposal)
        if target is not None:
            relations.create(conn, item_id=item["id"], related_item_id=target["id"], stored_type="relates_to")
        conn.execute(
            """INSERT INTO evaluation_decisions (finding_id, decision, reason, followup_item_id, decided_by)
               VALUES (?, ?, ?, ?, ?)""",
            (finding_id, decision, reason, target["id"] if target is not None else None, user["id"]),
        )
        conn.execute("UPDATE evaluation_findings SET status = ? WHERE id = ?", (decision, finding_id))
        events.record(
            conn, type="evaluation.decided", item_id=item["id"], actor_id=user["id"],
            payload={"finding_id": finding_id, "decision": decision}, observe_execution=False,
        )
        saved = conn.execute(_FINDINGS + " AND f.id = ?", (item["id"], finding_id)).fetchone()
        return _saved(conn, item, saved, user)
