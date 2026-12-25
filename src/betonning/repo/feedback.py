"""Transactional product feedback intake. Never route an agent's work to itself."""
from __future__ import annotations

import hashlib
import re
import unicodedata

from .. import credential_policy, db
from ..config import env
from . import events, items, labels, projects, states

CATEGORY_LABEL = {"bug": "bug", "usability": "usability", "feature": "feature", "instructions": "docs"}


def normalize(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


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


def submit(conn, user, report):
    destination = env("HEGEMONE_FEEDBACK_PROJECT", "").strip().upper()
    if not destination:
        return {"status": "disabled"}
    allowed = credential_policy.projects(user)
    readable = "read" in credential_policy.scopes(user) and (allowed is None or destination in allowed)
    title = normalize(report.title)
    fingerprint = hashlib.sha256((title + "\0" + normalize(report.description)).encode()).hexdigest()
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
        item = conn.execute(
            """SELECT i.id, i.seq FROM feedback_matches f JOIN items i ON i.id=f.item_id
               WHERE f.project_id=? AND f.fingerprint=? AND i.project_id=f.project_id
               AND i.archived_at IS NULL AND i.item_type='task'""", (pid, fingerprint),
        ).fetchone()
        if item is None:
            candidates = conn.execute(
                """SELECT id,seq,title FROM items WHERE project_id=? AND archived_at IS NULL
                   AND item_type='task' ORDER BY id DESC""", (pid,),
            ).fetchall()
            item = next((r for r in candidates if normalize(r["title"]) == title), None)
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
        if not readable:
            return {"status": "received"}
        return {"status": "created" if created else "matched" if added else "already_reported",
                "ref": f"{destination}-{item['seq']}", "reports": summary(conn, item["id"])["reports"]}
