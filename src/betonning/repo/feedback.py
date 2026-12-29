"""Transactional product feedback intake. Never route an agent's work to itself."""
from __future__ import annotations

from difflib import SequenceMatcher
import hashlib
import json
import re
import unicodedata

from .. import credential_policy, db
from ..config import env
from . import comments, events, items, labels, projects, states, users

CATEGORY_LABEL = {"bug": "bug", "usability": "usability", "feature": "feature", "instructions": "docs"}
_PEER_ACTOR_HANDLE = "system:feedback-relay"
_PEER_ACTOR_KEY_SENTINEL = "virtual:" + _PEER_ACTOR_HANDLE


def normalize(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


class InvalidDecision(Exception):
    pass


def pending_sql(alias="i"):
    return (f"({alias}.feedback_category IS NOT NULL AND EXISTS "
            f"(SELECT 1 FROM states fs WHERE fs.id={alias}.state_id AND fs.grp='backlog'))")


def pending(conn, item_id):
    return conn.execute(
        f"SELECT 1 FROM items i WHERE i.id=? AND {pending_sql()}", (item_id,),
    ).fetchone() is not None


def _candidates(conn, destination, title, description, *, peer):
    """Shortlist by informative words. Similarity is advice, never permission to merge."""
    words = {w for w in title.split() if len(w) >= 3} - {
        "the", "with", "and", "voor", "het", "een", "van", "bij", "met", "niet", "werkt",
    }
    ranked = []
    exact = []
    excerpt = "NULL" if peer else "substr(i.description_md,1,1200)"
    for row in conn.execute(
        f"SELECT i.id,i.seq,i.title,{excerpt} AS excerpt "
        + (_PEER_TASKS if peer else _DESTINATION_TASKS) + " ORDER BY i.id DESC",
        (destination,),
    ):
        other = normalize(row["title"])
        if title == other:
            exact.append(row)
            continue
        # Verbatim reports with different headings still deserve a review.
        if (row["excerpt"] and len(description) >= 40
                and normalize(row["excerpt"].split("\n\n", 1)[0]) == description):
            ranked.append((1.0, row, other))
            continue
        overlap = words.intersection(other.split())
        if len(overlap) >= 2:
            ranked.append((len(overlap) / max(len(words), len(set(other.split()))), row, other))
    suggestions = list(exact[:3])
    for score, row, other in sorted(ranked, key=lambda hit: hit[0], reverse=True)[:20]:
        if score >= 0.6 or SequenceMatcher(None, title, other).ratio() >= 0.78:
            suggestions.append(row)
    return exact, suggestions[:3]


def summary(conn, item_id):
    row = conn.execute(
        """SELECT count(*) AS reports, count(DISTINCT agent_id) AS agents,
                  count(DISTINCT source_project_id) AS projects,
                  min(reported_at) AS first_at, max(reported_at) AS last_at
           FROM feedback_reports WHERE item_id=?""", (item_id,),
    ).fetchone()
    return dict(row) if row["reports"] else None


def _create(conn, project, backlog, user, report):
    parts = [report.description]
    if report.tool:
        parts.append(f"Tool: `{report.tool}`")
    if report.suggestion:
        parts.append(report.suggestion)
    if report.distinct_reason:
        parts.append(report.distinct_reason)
    item = items.create(conn, project_id=project["id"], state_id=backlog["id"],
                        title=report.title, description_md="\n\n".join(parts), created_by=user["id"])
    conn.execute("UPDATE items SET feedback_category=? WHERE id=?", (report.category, item["id"]))
    for name in ("agent-feedback", CATEGORY_LABEL[report.category]):
        label = labels.get_by_name(conn, project["id"], name)
        if label is None:
            label_id = labels.create(conn, project_id=project["id"], name=name)["id"]
        else:
            label_id = label["id"]
        labels.add_to_item(conn, item["id"], label_id)
    events.record(conn, type="item.created", item_id=item["id"], actor_id=user["id"],
                  payload={"ref": f"{project['key']}-{item['seq']}", "title": item["title"]},
                  observe_execution=False)
    return item


def destination_key():
    return env("HEGEMONE_FEEDBACK_PROJECT", "").strip().upper()


def can_read(user, destination):
    allowed = credential_policy.projects(user)
    return "read" in credential_policy.scopes(user) and (allowed is None or destination in allowed)


def visible_source_refs(conn, item_id, user):
    rows = conn.execute(
        """SELECT p.key, i.seq
           FROM feedback_sources fs
           JOIN items i ON i.id=fs.source_item_id
           JOIN projects p ON p.id=i.project_id
           WHERE fs.item_id=? AND i.archived_at IS NULL AND p.archived_at IS NULL
           ORDER BY p.key, i.seq""", (item_id,),
    )
    return [f"{row['key']}-{row['seq']}" for row in rows if can_read(user, row["key"])]


def _resolve_sources(conn, user, source_refs):
    source_ids = set()
    for ref in source_refs:
        key, _ = items.parse_ref(ref)
        if not can_read(user, key.upper()):
            raise PermissionError
        project = projects.get_by_key(conn, key)
        item = items.get_by_ref(conn, ref)
        if not project or project["archived_at"] or not item or item["archived_at"]:
            raise PermissionError
        source_ids.add(item["id"])
    return source_ids


def _record_evidence(conn, item_id, user, body, *, peer):
    item = conn.execute(
        """SELECT i.*, s.grp, i.deferred_until > strftime('%Y-%m-%dT%H:%M:%fZ','now') AS deferred_active
           FROM items i LEFT JOIN states s ON s.id=i.state_id WHERE i.id=?""",
        (item_id,),
    ).fetchone()
    if (item["locked_at"] or states.is_closed_group(item["grp"]) or item["deferred_active"]
            or comments.open_questions_for_item(conn, item_id)):
        return False
    if (projects.auto_lock_enabled(conn, item["project_id"])
            and comments.count_chatter(conn, item_id) >= item["comment_limit"] - 1):
        return False
    evidence = normalize(body)
    if any(
        normalize(row["body_md"]) == evidence for row in comments.list_for_item(conn, item_id)
        if not peer or row["author_id"] == user["id"]
    ):
        return False
    note = comments.create(conn, item_id=item_id, author_id=user["id"], body_md=body)
    events.record(conn, type="comment.created", item_id=item_id, actor_id=user["id"],
                  payload={"comment_id": note["id"]}, observe_execution=False)
    return True


_DESTINATION_TASKS = """
    FROM items i JOIN projects p ON p.id=i.project_id
    LEFT JOIN states s ON s.id=i.state_id
    WHERE p.key=? COLLATE NOCASE AND p.archived_at IS NULL
      AND i.archived_at IS NULL AND i.item_type='task'
"""
_HAS_LABEL = """EXISTS (SELECT 1 FROM item_labels il JOIN labels l ON l.id=il.label_id
                        WHERE il.item_id=i.id AND l.project_id=p.id AND l.name='agent-feedback' COLLATE NOCASE)"""
_TAGGED = _DESTINATION_TASKS + " AND " + _HAS_LABEL
_PEER_TASKS = _TAGGED + " AND i.feedback_category IS NOT NULL"
_FINDINGS = _DESTINATION_TASKS + f"""
    AND (i.feedback_category IS NOT NULL OR {_HAS_LABEL}
         OR EXISTS (SELECT 1 FROM feedback_reports WHERE item_id=i.id))
"""

_REVIEWS = """
    SELECT r.item_id, r.decision, r.rationale, r.reviewed_at, u.handle AS reviewed_by,
           p.key AS followup_project, p.key || '-' || i.seq AS followup_ref
    FROM feedback_reviews r
    JOIN users u ON u.id=r.reviewed_by
    LEFT JOIN items i ON i.id=r.followup_item_id AND i.archived_at IS NULL
    LEFT JOIN projects p ON p.id=i.project_id AND p.archived_at IS NULL
"""


def list_feedback(conn, user, limit, offset):
    destination = destination_key()
    if not destination:
        return {"status": "disabled", "items": []}
    if not can_read(user, destination):
        raise PermissionError
    return _list_feedback(conn, destination, limit, offset, peer=False)


def list_peer_feedback(conn, limit, offset):
    """List relay-visible summaries. Ticket descriptions can be edited."""
    destination = destination_key()
    if not destination:
        return {"status": "disabled", "items": []}
    return _list_feedback(conn, destination, limit, offset, peer=True)


def _list_feedback(conn, destination, limit, offset, *, peer):
    project = projects.get_by_key(conn, destination)
    if not project or project["archived_at"]:
        return {"status": "disabled", "items": []}
    rows = conn.execute(
        """SELECT p.key || '-' || i.seq AS ref, i.title, s.name AS state,
                  (SELECT count(*) FROM feedback_reports WHERE item_id=i.id) AS reports """
        + (", i.feedback_category AS category " + _PEER_TASKS if peer else _TAGGED)
        + " ORDER BY i.seq DESC LIMIT ? OFFSET ?", (destination, limit + 1, offset),
    ).fetchall()
    return {"status": "ok", "items": [dict(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None}


def _cause_groups(conn, project_id, findings):
    """Only explicit duplicate relations establish a shared cause."""
    neighbors: dict[int, list[int]] = {finding_id: [] for finding_id in findings}
    duplicates = set()
    for source, target in conn.execute(
        """SELECT r.item_id, r.related_item_id FROM relations r
           JOIN items i ON i.id=r.item_id WHERE i.project_id=? AND r.type='duplicate_of'""",
        (project_id,),
    ):
        if source in neighbors and target in neighbors:
            neighbors[source].append(target)
            neighbors[target].append(source)
            duplicates.add(source)

    visited = set()
    groups = []
    for finding_id in findings:
        if finding_id in visited:
            continue
        component = {finding_id}
        pending = [finding_id]
        while pending:
            for other in neighbors[pending.pop()]:
                if other not in component:
                    component.add(other)
                    pending.append(other)
        visited.update(component)
        # A chain normally ends at the original finding. Resolve ambiguous
        # roots and legacy cycles by the oldest ref.
        cause_id = min(component - duplicates or component, key=lambda member: findings[member]["seq"])
        groups.append((cause_id, sorted(component, key=lambda member: findings[member]["seq"])))
    return sorted(groups, key=lambda group: findings[group[0]]["seq"], reverse=True)


def _visible_review(row, user):
    result = {key: row[key] for key in ("decision", "reviewed_at", "reviewed_by")}
    if row["decision"] != "linked" or (
        row["followup_project"] and can_read(user, row["followup_project"])
    ):
        result["rationale"] = row["rationale"]
        if row["followup_ref"] is not None:
            result["followup_ref"] = row["followup_ref"]
    return result


def list_findings(conn, user, limit, offset):
    destination = destination_key()
    if not destination:
        return {"status": "disabled", "groups": [], "next_offset": None}
    if not can_read(user, destination):
        raise PermissionError
    project = projects.get_by_key(conn, destination)
    if not project or project["archived_at"]:
        return {"status": "disabled", "groups": [], "next_offset": None}
    findings = {row["id"]: dict(row) for row in conn.execute(
        """SELECT i.id, i.seq, p.key || '-' || i.seq AS ref, i.title, s.name AS state,
                  (SELECT count(*) FROM feedback_reports WHERE item_id=i.id) AS reports """
        + _FINDINGS, (destination,),
    )}
    groups = _cause_groups(conn, project["id"], findings)
    page = groups[offset:offset + limit]
    ids = json.dumps([member for _, members in page for member in members])
    reviews = {row["item_id"]: _visible_review(row, user) for row in conn.execute(
        _REVIEWS + " WHERE r.item_id IN (SELECT value FROM json_each(?))", (ids,),
    )}

    results = []
    for cause_id, members in page:
        impact = conn.execute(
            """SELECT count(*) AS reports, count(DISTINCT agent_id) AS agents,
                      count(DISTINCT source_project_id) AS projects,
                      min(reported_at) AS first_at, max(reported_at) AS last_at
               FROM feedback_reports WHERE item_id IN (SELECT value FROM json_each(?))""",
            (json.dumps(members),),
        ).fetchone()
        results.append({
            "cause_ref": findings[cause_id]["ref"],
            "impact": dict(impact),
            "findings": [
                {key: findings[member][key] for key in ("ref", "title", "state", "reports")}
                | {"review": reviews.get(member)}
                for member in members
            ],
        })
    return {"status": "ok", "groups": results,
            "next_offset": offset + limit if offset + limit < len(groups) else None}


def review_finding(conn, user, ref, review):
    destination = destination_key()
    if not destination:
        raise LookupError
    if not can_read(user, destination):
        raise PermissionError
    with db.transaction(conn):
        item = conn.execute(
            "SELECT i.id " + _FINDINGS + " AND p.key || '-' || i.seq = ?",
            (destination, ref.upper()),
        ).fetchone()
        if item is None:
            raise LookupError
        followup_id = None
        if review.followup_ref:
            followup_id, = _resolve_sources(conn, user, [review.followup_ref])
            if followup_id == item["id"]:
                raise InvalidDecision
        conn.execute(
            """INSERT INTO feedback_reviews(item_id, decision, rationale, followup_item_id, reviewed_by, reviewed_at)
               VALUES(?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))
               ON CONFLICT(item_id) DO UPDATE SET decision=excluded.decision, rationale=excluded.rationale,
                   followup_item_id=excluded.followup_item_id, reviewed_by=excluded.reviewed_by,
                   reviewed_at=excluded.reviewed_at""",
            (item["id"], review.decision, review.rationale, followup_id, user["id"]),
        )
        return _visible_review(conn.execute(_REVIEWS + " WHERE r.item_id=?", (item["id"],)).fetchone(), user)


def get_peer_actor(conn):
    row = users.get_by_handle(conn, _PEER_ACTOR_HANDLE)
    if (row is not None and row["kind"] == "agent" and row["is_virtual"] and not row["active"]
            and row["api_key_hash"] == _PEER_ACTOR_KEY_SENTINEL):
        return row
    return None


def peer_actor(conn):
    """Get or create the non-login relay actor inside a write transaction."""
    # The handle is outside the public handle syntax and the sentinel cannot
    # be obtained by hashing a credential. Never modify a conflicting row.
    conn.execute(
        """INSERT INTO users (handle, display_name, kind, api_key_hash, is_virtual, active)
           VALUES (?, 'Feedback relay', 'agent', ?, 1, 0) ON CONFLICT(handle) DO NOTHING""",
        (_PEER_ACTOR_HANDLE, _PEER_ACTOR_KEY_SENTINEL),
    )
    row = get_peer_actor(conn)
    if row is None:
        raise PermissionError
    return row


def _peer_match(conn, destination, fingerprint):
    # The peer mapping is separate from local intake decisions. Include the
    # target in its key so losing visibility never causes a rewrite.
    query = "SELECT i.id, i.seq " + _PEER_TASKS + """
        AND i.id IN (SELECT item_id FROM feedback_matches
                     WHERE project_id=p.id AND fingerprint GLOB ?)
        ORDER BY i.id DESC LIMIT 1
    """
    return (
        conn.execute(query, (destination, f"peer:{fingerprint}:*")).fetchone()
        or conn.execute(query, (destination, fingerprint)).fetchone()
    )


def submit(conn, user, report):
    return _submit(conn, user, report, peer=False)


def submit_peer_feedback(conn, report):
    if report.source_project or report.source_refs or report.source_refs_consent:
        raise PermissionError
    return _submit(conn, None, report, peer=True)


def _submit(conn, user, report, *, peer):
    destination = destination_key()
    if not destination:
        return {"status": "disabled"}
    readable = peer or can_read(user, destination)
    title = normalize(report.title)
    description = normalize(report.description)
    fingerprint = hashlib.sha256((title + "\0" + description).encode()).hexdigest()
    session = hashlib.sha256(report.session_id.bytes).hexdigest()
    with db.transaction(conn):
        project = projects.get_by_key(conn, destination)
        if not project or project["archived_at"]:
            return {"status": "disabled"}
        pid = project["id"]
        backlog = states.get_by_name(conn, pid, "backlog")
        if not backlog or backlog["grp"] != "backlog" or not backlog["blocks_work"]:
            return {"status": "disabled"}
        source = None
        if report.source_project:
            allowed = credential_policy.projects(user)
            if allowed is not None and report.source_project.upper() not in allowed:
                raise PermissionError
            source = projects.get_by_key(conn, report.source_project)
            if not source or source["archived_at"]:
                raise PermissionError
        source_ids = _resolve_sources(conn, user, report.source_refs)
        item = _peer_match(conn, destination, fingerprint) if peer else conn.execute(
            """SELECT i.id, i.seq FROM feedback_matches f JOIN items i ON i.id=f.item_id
               WHERE f.project_id=? AND f.fingerprint=? AND i.project_id=f.project_id
               AND i.archived_at IS NULL AND i.item_type='task'""", (pid, fingerprint),
        ).fetchone()
        if report.existing_ref and (not readable or report.distinct_reason):
            raise InvalidDecision
        # A reader may recognize a paraphrase outside the algorithmic shortlist.
        # A previously confirmed fingerprint still wins over a conflicting choice.
        if item is None and report.existing_ref:
            item = conn.execute(
                "SELECT i.id, i.seq " + (_PEER_TASKS if peer else _TAGGED) + " AND p.key || '-' || i.seq = ?",
                (destination, report.existing_ref.upper()),
            ).fetchone()
        if item is None:
            exact, candidates = _candidates(conn, destination, title, description, peer=peer)
            if not peer and len(exact) == 1 and (
                not readable or not exact[0]["excerpt"] or normalize(exact[0]["excerpt"]) == description
            ):
                item = exact[0]
            elif readable and candidates:
                by_ref = {f"{destination}-{r['seq']}": r for r in candidates}
                if report.existing_ref:
                    item = by_ref.get(report.existing_ref.upper())
                    if item is None:
                        raise InvalidDecision
                elif not report.distinct_reason:
                    return {"status": "possible_duplicate", "candidates": [
                        {"ref": ref, "title": row["title"]} for ref, row in by_ref.items()
                    ]}
            elif report.existing_ref:
                raise InvalidDecision
        if report.existing_ref and (not item or report.existing_ref.upper() != f"{destination}-{item['seq']}"):
            raise InvalidDecision
        if peer:
            user = peer_actor(conn)
        created = item is None
        if created:
            item = _create(conn, project, backlog, user, report)
        mapping_sql = "INSERT INTO feedback_matches(project_id,fingerprint,item_id) VALUES(?,?,?)"
        if peer:
            conn.execute(mapping_sql + " ON CONFLICT(project_id,fingerprint) DO NOTHING",
                         (pid, f"peer:{fingerprint}:{item['id']}", item["id"]))
        else:
            conn.execute(mapping_sql + " ON CONFLICT(project_id,fingerprint) DO UPDATE SET item_id=excluded.item_id",
                         (pid, fingerprint, item["id"]))
        added = conn.execute(
            """INSERT INTO feedback_reports(item_id,agent_id,session_hash,source_project_id)
               VALUES(?,?,?,?) ON CONFLICT(item_id,agent_id,session_hash) DO NOTHING""",
            (item["id"], user["id"], session, source["id"] if source else None),
        ).rowcount
        conn.executemany(
            """INSERT INTO feedback_sources(item_id,source_item_id) VALUES(?,?)
               ON CONFLICT(item_id,source_item_id) DO NOTHING""",
            ((item["id"], source_id) for source_id in source_ids if source_id != item["id"]),
        )
        if not readable:
            return {"status": "received"}
        result = {"status": "created" if created else "matched" if added else "already_reported",
                  "ref": f"{destination}-{item['seq']}", "reports": summary(conn, item["id"])["reports"]}
        if report.additional_evidence:
            result["evidence_saved"] = bool(added and _record_evidence(
                conn, item["id"], user, report.additional_evidence, peer=peer,
            ))
        return result
