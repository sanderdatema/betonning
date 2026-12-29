"""Structured evidence for a completed ticket or a human test handoff."""

import json
import sqlite3


def latest(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM work_completions WHERE item_id = ? ORDER BY id DESC LIMIT 1",
        (item_id,),
    ).fetchone()


def latest_verified(conn: sqlite3.Connection, item_id: int, *, before_id: int | None = None) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT * FROM work_completions c WHERE c.item_id=? AND (? IS NULL OR c.id < ?)
           AND EXISTS (SELECT 1 FROM json_each(c.request_json, '$.checks') AS check_entry
                       WHERE json_extract(check_entry.value, '$.outcome')='passed')
           ORDER BY c.id DESC LIMIT 1""", (item_id, before_id, before_id),
    ).fetchone()


def by_key(
    conn: sqlite3.Connection, item_id: int, actor_id: int, key: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM work_completions WHERE item_id = ? AND actor_id = ? AND idempotency_key = ?",
        (item_id, actor_id, key),
    ).fetchone()


def record(
    conn: sqlite3.Connection, *, item_id: int, actor_id: int, comment_id: int,
    idempotency_key: str | None, request_json: str, effective_state: str,
    human_test_pending: bool,
) -> sqlite3.Row:
    return conn.execute(
        """INSERT INTO work_completions (
               item_id, actor_id, comment_id, idempotency_key, request_json,
               effective_state, human_test_pending
           ) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING *""",
        (item_id, actor_id, comment_id, idempotency_key, request_json,
         effective_state, human_test_pending),
    ).fetchone()


def serialize(row: sqlite3.Row) -> dict:
    return {
        **json.loads(row["request_json"]),
        "id": row["id"],
        "comment_id": row["comment_id"],
        "effective_state": row["effective_state"],
        "human_test_pending": bool(row["human_test_pending"]),
        "created_at": row["created_at"],
    }
