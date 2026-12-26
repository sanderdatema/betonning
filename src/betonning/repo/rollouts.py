"""Delivery evidence shared by the tickets in a rollout."""

from __future__ import annotations

import json
import sqlite3


def _serialize(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "commit": row["commit_id"],
        "outcome": row["outcome"],
        "environments": json.loads(row["environments_json"]),
        "recorded_at": row["recorded_at"],
    }


def by_request(conn: sqlite3.Connection, actor_id: int, request_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM rollouts WHERE actor_id=? AND request_id=?",
        (actor_id, request_id),
    ).fetchone()
    return _serialize(row) if row is not None else None


def item_ids(conn: sqlite3.Connection, rollout_id: int) -> set[int]:
    return {
        row["item_id"] for row in conn.execute(
            "SELECT item_id FROM rollout_items WHERE rollout_id=?", (rollout_id,)
        )
    }


def create(
    conn: sqlite3.Connection,
    *,
    actor_id: int,
    request_id: str,
    commit: str,
    environments: list[dict],
    outcome: str,
    item_ids: set[int],
) -> dict:
    row = conn.execute(
        """INSERT INTO rollouts (actor_id, request_id, commit_id, environments_json, outcome)
           VALUES (?, ?, ?, ?, ?) RETURNING *""",
        (actor_id, request_id, commit, json.dumps(environments), outcome),
    ).fetchone()
    conn.executemany(
        "INSERT INTO rollout_items (rollout_id, item_id) VALUES (?, ?)",
        ((row["id"], item_id) for item_id in sorted(item_ids)),
    )
    return _serialize(row)


def list_for_item(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    limit: int,
    before_id: int | None,
) -> list[dict]:
    query = """SELECT r.* FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
               WHERE ri.item_id=?"""
    params = [item_id]
    if before_id is not None:
        query += " AND ri.rollout_id<?"
        params.append(before_id)
    return [
        _serialize(row) for row in conn.execute(
            query + " ORDER BY ri.rollout_id DESC LIMIT ?", (*params, limit),
        )
    ]


def observations_for_commit(conn: sqlite3.Connection, item_id: int, commit: str) -> list[dict]:
    """Keep the newest observation for each environment targeted by this commit."""
    rows = conn.execute(
        """SELECT r.id, r.recorded_at, r.commit_id, entry.value AS environment
           FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
           JOIN json_each(r.environments_json) entry
           WHERE ri.item_id=?
           ORDER BY ri.rollout_id DESC""", (item_id,),
    )
    targets = set()
    observations = {}
    for row in rows:
        env = json.loads(row["environment"])
        key = env["name"].casefold()
        if row["commit_id"] == commit:
            targets.add(key)
        observations.setdefault(key, {
            **env, "rollout_id": row["id"], "recorded_at": row["recorded_at"],
        })
    return [observations[key] for key in sorted(targets)]


def latest_verified(conn: sqlite3.Connection, item_id: int) -> dict | None:
    row = conn.execute(
        """SELECT r.* FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
           WHERE ri.item_id=? AND EXISTS (
               SELECT 1 FROM json_each(r.environments_json) entry
               WHERE json_extract(entry.value, '$.outcome')='passed'
           )
           ORDER BY ri.rollout_id DESC LIMIT 1""", (item_id,),
    ).fetchone()
    return _serialize(row) if row is not None else None
