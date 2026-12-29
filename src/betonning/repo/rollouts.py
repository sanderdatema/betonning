"""Delivery evidence shared by the tickets in a rollout."""

from __future__ import annotations

import json
import sqlite3

from .. import credential_policy
from . import events, projects

_LOCAL = "r.outcome='skipped' AND r.environments_json='[]'"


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


def original_item_ids(conn: sqlite3.Connection, rollout_id: int) -> set[int]:
    return {
        row["item_id"] for row in conn.execute(
            "SELECT item_id FROM rollout_items WHERE rollout_id=? AND is_original=1", (rollout_id,)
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
    if not environments:
        for item_id in sorted(item_ids):
            _local_event(conn, item_id, "delivery.local_recorded", row["id"], commit)
    return _serialize(row)


def _local_event(
    conn: sqlite3.Connection, item_id: int, kind: str, rollout_id: int, commit: str,
) -> None:
    conn.execute(
        f"UPDATE items SET updated_at=MAX(updated_at, {events.NOW_SQL}) WHERE id=?",
        (item_id,),
    )
    events.record(
        conn, type=kind, item_id=item_id, observe_execution=False,
        payload={"rollout_id": rollout_id, "commit": commit},
    )


def may_correct(user: sqlite3.Row, actor_id: int | None) -> bool:
    return "write" in credential_policy.scopes(user) and (
        user["kind"] == "human" or user["id"] == actor_id
    )


def item_link(conn: sqlite3.Connection, item_id: int, rollout_id: int) -> sqlite3.Row | None:
    return conn.execute(
        f"""SELECT r.id, r.actor_id, r.commit_id, ri.active
            FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
            WHERE ri.item_id=? AND ri.rollout_id=? AND {_LOCAL}""",
        (item_id, rollout_id),
    ).fetchone()


def correction_by_request(conn: sqlite3.Connection, actor_id: int, request_id: str) -> tuple | None:
    row = conn.execute(
        """SELECT rollout_id, source_item_id, target_item_id FROM rollout_link_corrections
           WHERE actor_id=? AND request_id=?""",
        (actor_id, request_id),
    ).fetchone()
    return tuple(row) if row is not None else None


def correct_link(
    conn: sqlite3.Connection, link: sqlite3.Row, source: int, target: int,
    actor_id: int, request_id: str,
) -> None:
    rollout_id = link["id"]
    conn.execute("UPDATE rollout_items SET active=0 WHERE rollout_id=? AND item_id=?", (rollout_id, source))
    conn.execute(
        """INSERT INTO rollout_items (rollout_id, item_id, is_original) VALUES (?, ?, 0)
           ON CONFLICT(rollout_id, item_id) DO UPDATE SET active=1""",
        (rollout_id, target),
    )
    conn.execute(
        """INSERT INTO rollout_link_corrections
           (actor_id, request_id, rollout_id, source_item_id, target_item_id) VALUES (?, ?, ?, ?, ?)""",
        (actor_id, request_id, rollout_id, source, target),
    )
    _local_event(conn, source, "delivery.link_removed", rollout_id, link["commit_id"])
    _local_event(conn, target, "delivery.link_corrected", rollout_id, link["commit_id"])


def local_activity(
    conn: sqlite3.Connection, item: sqlite3.Row, user: sqlite3.Row, activity: list[dict],
) -> list[dict]:
    """Project legacy registrations into the timeline without creating unread events."""
    links = conn.execute(
        f"""SELECT r.id, r.actor_id, r.commit_id, r.recorded_at, ri.is_original, ri.active
            FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
            WHERE ri.item_id=? AND {_LOCAL}
            ORDER BY r.id""",
        (item["id"],),
    ).fetchall()
    if not links:
        return activity

    recorded = {e["payload"]["rollout_id"] for e in activity if e["type"] == "delivery.local_recorded"}
    # Negative IDs keep legacy entries distinct from persisted event IDs.
    historical = [
        {"id": -link["id"], "type": "delivery.local_recorded", "actor": None,
         "payload": {"rollout_id": link["id"], "commit": link["commit_id"]},
         "created_at": link["recorded_at"]}
        for link in links if link["is_original"] and link["id"] not in recorded
    ]
    if historical:
        activity = sorted([*activity, *historical], key=lambda event: event["created_at"])

    if (
        item["archived_at"] is not None
        or (user["kind"] == "agent" and item["locked_at"] is not None)
        or projects.is_archived(conn, item["project_id"])
    ):
        return activity
    correctable = {link["id"] for link in links if link["active"] and may_correct(user, link["actor_id"])}
    for entry in reversed(activity):
        if entry["type"] in ("delivery.local_recorded", "delivery.link_corrected"):
            rollout_id = entry["payload"]["rollout_id"]
            if rollout_id in correctable:
                entry["can_correct_delivery"] = True
                correctable.remove(rollout_id)
    return activity


def list_for_item(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    limit: int,
    before_id: int | None,
) -> list[dict]:
    query = """SELECT r.* FROM rollout_items ri JOIN rollouts r ON r.id=ri.rollout_id
               WHERE ri.item_id=? AND ri.active=1"""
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
           WHERE ri.item_id=? AND ri.active=1
           ORDER BY ri.rollout_id DESC""", (item_id,),
    )
    targets = set()
    observations: dict[str, dict] = {}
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
           WHERE ri.item_id=? AND ri.active=1 AND EXISTS (
               SELECT 1 FROM json_each(r.environments_json) entry
               WHERE json_extract(entry.value, '$.outcome')='passed'
           )
           ORDER BY ri.rollout_id DESC LIMIT 1""", (item_id,),
    ).fetchone()
    return _serialize(row) if row is not None else None
