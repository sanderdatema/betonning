"""Transactional product feedback intake. Never route an agent's work to itself."""
from __future__ import annotations

from difflib import SequenceMatcher
import hashlib
import re
import unicodedata

from .. import credential_policy, db
from ..config import env
from . import comments, events, items, labels, projects, states

CATEGORY_LABEL = {"bug": "bug", "usability": "usability", "feature": "feature", "instructions": "docs"}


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


def _candidates(conn, project_id, title, description):
    """Shortlist by informative words. Similarity is advice, never permission to merge."""
    words = {w for w in title.split() if len(w) >= 3} - {
        "the", "with", "and", "voor", "het", "een", "van", "bij", "met", "niet", "werkt",
    }
    ranked = []
    exact = []
    for row in conn.execute(
        "SELECT id,seq,title,feedback_category,substr(description_md,1,1200) AS excerpt "
        "FROM items WHERE project_id=? "
        "AND archived_at IS NULL AND item_type='task' ORDER BY id DESC", (project_id,),
    ):
        other = normalize(row["title"])
        if title == other:
            exact.append(row)
            continue
        # Verbatim reports with different headings still deserve a review.
        if len(description) >= 40 and normalize(row["excerpt"].split("\n\n", 1)[0]) == description:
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
            label = labels.create(conn, project_id=project["id"], name=name)
        labels.add_to_item(conn, item["id"], label["id"])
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


def _record_evidence(conn, item_id, user, body):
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
    if any(normalize(row["body_md"]) == evidence for row in comments.list_for_item(conn, item_id)):
        return False
    note = comments.create(conn, item_id=item_id, author_id=user["id"], body_md=body)
    events.record(conn, type="comment.created", item_id=item_id, actor_id=user["id"],
                  payload={"comment_id": note["id"]}, observe_execution=False)
    return True


_TAGGED = """
    FROM items i JOIN projects p ON p.id=i.project_id
    LEFT JOIN states s ON s.id=i.state_id
    WHERE p.key=? COLLATE NOCASE AND p.archived_at IS NULL
      AND i.archived_at IS NULL AND i.item_type='task'
      AND EXISTS (SELECT 1 FROM item_labels il JOIN labels l ON l.id=il.label_id
                  WHERE il.item_id=i.id AND l.project_id=p.id AND l.name='agent-feedback' COLLATE NOCASE)
"""


def list_feedback(conn, user, limit, offset):
    destination = destination_key()
    if not destination:
        return {"status": "disabled", "items": []}
    if not can_read(user, destination):
        raise PermissionError
    project = projects.get_by_key(conn, destination)
    if not project or project["archived_at"]:
        return {"status": "disabled", "items": []}
    rows = conn.execute(
        """SELECT p.key || '-' || i.seq AS ref, i.title, s.name AS state,
                  (SELECT count(*) FROM feedback_reports WHERE item_id=i.id) AS reports """
        + _TAGGED + " ORDER BY i.seq DESC LIMIT ? OFFSET ?", (destination, limit + 1, offset),
    ).fetchall()
    return {"status": "ok", "items": [dict(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None}


def submit(conn, user, report):
    destination = destination_key()
    if not destination:
        return {"status": "disabled"}
    allowed = credential_policy.projects(user)
    readable = can_read(user, destination)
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
            if allowed is not None and report.source_project.upper() not in allowed:
                raise PermissionError
            source = projects.get_by_key(conn, report.source_project)
            if not source or source["archived_at"]:
                raise PermissionError
        source_ids = _resolve_sources(conn, user, report.source_refs)
        item = conn.execute(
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
                "SELECT i.id, i.seq " + _TAGGED + " AND p.key || '-' || i.seq = ?",
                (destination, report.existing_ref.upper()),
            ).fetchone()
        if item is None:
            exact, candidates = _candidates(conn, pid, title, description)
            if len(exact) == 1 and (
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
        created = item is None
        if created:
            item = _create(conn, project, backlog, user, report)
        conn.execute(
            """INSERT INTO feedback_matches(project_id,fingerprint,item_id) VALUES(?,?,?)
               ON CONFLICT(project_id,fingerprint) DO UPDATE SET item_id=excluded.item_id""",
            (pid, fingerprint, item["id"]),
        )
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
                conn, item["id"], user, report.additional_evidence,
            ))
        return result
