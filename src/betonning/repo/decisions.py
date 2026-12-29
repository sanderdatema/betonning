"""Project decisions and explicit, label-scoped topic pauses."""
from __future__ import annotations

import sqlite3
from collections import defaultdict

from . import labels


class SupersessionConflict(Exception):
    """The named predecessor is no longer effective or does not match."""


_WITH_SUCCESSOR = """SELECT d.*, u.handle AS author, successor.id AS superseded_by
    FROM project_decisions d
    LEFT JOIN users u ON u.id = d.created_by
    LEFT JOIN project_decisions successor ON successor.supersedes = d.id"""


def _scope(label: str | None) -> dict:
    return {"kind": "project"} if label is None else {"kind": "label", "label": label}


def _serialize(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "source": row["source"],
        "reason": row["reason"],
        "scope": _scope(row["scope_label"]),
        "resume_condition": row["resume_condition"],
        "supersedes": row["supersedes"],
        "superseded_by": row["superseded_by"],
        "effective": row["kind"] != "resume" and row["superseded_by"] is None,
        "created_by": row["author"],
        "created_at": row["created_at"],
    }


def list_for_project(
    conn: sqlite3.Connection, project_id: int, *, effective_only: bool, limit: int, offset: int,
) -> list[dict]:
    condition = " AND successor.id IS NULL AND d.kind != 'resume'" if effective_only else ""
    rows = conn.execute(
        _WITH_SUCCESSOR + " WHERE d.project_id = ?" + condition + " ORDER BY d.id DESC LIMIT ? OFFSET ?",
        (project_id, limit, offset),
    )
    return [_serialize(row) for row in rows]


def recall_rows(conn: sqlite3.Connection, project_id: int, item_id: int | None):
    """Return canonical records, with current topic applicability when directed."""
    return conn.execute(f"""
        SELECT d.*, i.id IS NOT NULL AS applies_to_item FROM ({_WITH_SUCCESSOR}) d
        JOIN projects p ON p.id = d.project_id
        LEFT JOIN labels l ON l.project_id = d.project_id AND l.name = d.scope_label
        LEFT JOIN item_labels il ON il.label_id = l.id AND il.item_id = :item_id
        LEFT JOIN items i ON i.id = il.item_id AND i.project_id = d.project_id AND i.archived_at IS NULL
        WHERE p.id = :project_id AND p.archived_at IS NULL
    """, {"project_id": project_id, "item_id": item_id})


def get_row(conn: sqlite3.Connection, project_id: int, decision_id: int):
    return conn.execute(
        _WITH_SUCCESSOR + " WHERE d.project_id = ? AND d.id = ?", (project_id, decision_id),
    ).fetchone()


def get(conn: sqlite3.Connection, project_id: int, decision_id: int) -> dict | None:
    row = get_row(conn, project_id, decision_id)
    return _serialize(row) if row is not None else None


def create(
    conn: sqlite3.Connection, project_id: int, *, kind: str, source: str, reason: str,
    scope_label: str | None, resume_condition: str | None, supersedes: int | None, actor_id: int,
) -> dict:
    """Create an immutable record under the caller's write transaction."""
    if scope_label is not None:
        label = labels.get_by_name(conn, project_id, scope_label)
        if label is None:
            raise LookupError("Unknown topic label")
        scope_label = label["name"]
    if supersedes is not None:
        prior = conn.execute(
            _WITH_SUCCESSOR + " WHERE d.project_id = ? AND d.id = ? AND successor.id IS NULL",
            (project_id, supersedes),
        ).fetchone()
        if prior is None:
            raise SupersessionConflict("The previous decision is unavailable or already superseded")
        if kind == "resume":
            if prior["kind"] != "pause":
                raise SupersessionConflict("Resuming requires an active pause")
            scope_label = prior["scope_label"]
            resume_condition = prior["resume_condition"]
        elif prior["kind"] != kind or prior["scope_label"] != scope_label:
            raise SupersessionConflict("The previous decision has a different kind or scope")
    cur = conn.execute(
        """INSERT INTO project_decisions
           (project_id, kind, source, reason, scope_label, resume_condition, supersedes, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (project_id, kind, source, reason, scope_label, resume_condition, supersedes, actor_id),
    )
    row = conn.execute(_WITH_SUCCESSOR + " WHERE d.id = ?", (cur.lastrowid,)).fetchone()
    return _serialize(row)


def pauses_by_item(
    conn: sqlite3.Connection, project_id: int, item_ids: list[int],
) -> dict[int, list[dict]]:
    matched = defaultdict(list)
    for start in range(0, len(item_ids), 500):
        batch = item_ids[start:start + 500]
        placeholders = ",".join("?" for _ in batch)
        rows = conn.execute(
            f"""SELECT il.item_id, d.id, d.scope_label, d.reason, d.resume_condition
                FROM project_decisions d
                JOIN labels l ON l.project_id = d.project_id AND d.scope_label = l.name
                JOIN item_labels il ON il.label_id = l.id
                JOIN items i ON i.id = il.item_id AND i.project_id = d.project_id
                WHERE d.project_id = ? AND d.kind = 'pause' AND il.item_id IN ({placeholders})
                  AND NOT EXISTS (SELECT 1 FROM project_decisions successor WHERE successor.supersedes = d.id)
                ORDER BY d.id""",
            (project_id, *batch),
        )
        for row in rows:
            matched[row["item_id"]].append({
                "decision_id": row["id"],
                "scope": _scope(row["scope_label"]),
                "reason": row["reason"],
                "resume_condition": row["resume_condition"],
            })
    return dict(matched)


def pauses_for_item(conn: sqlite3.Connection, project_id: int, item_id: int) -> list[dict]:
    return pauses_by_item(conn, project_id, [item_id]).get(item_id, [])
