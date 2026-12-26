"""Private assessment options and answer keys for human test handovers."""

from __future__ import annotations

import json
import sqlite3


def get(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM blind_assessments WHERE item_id = ?", (item_id,),
    ).fetchone()


def save(
    conn: sqlite3.Connection, item_id: int, reviewer_id: int, criteria: str,
    options: list[dict], correct_option_id: str,
) -> None:
    conn.execute(
        """INSERT INTO blind_assessments
               (item_id, reviewer_id, criteria, options_json, correct_option_id)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(item_id) DO UPDATE SET
               reviewer_id = excluded.reviewer_id,
               criteria = excluded.criteria,
               options_json = excluded.options_json,
               correct_option_id = excluded.correct_option_id,
               selected_option_id = NULL""",
        (item_id, reviewer_id, criteria, json.dumps(options), correct_option_id),
    )


def options(row: sqlite3.Row) -> list[dict]:
    return json.loads(row["options_json"])


def submit(conn: sqlite3.Connection, item_id: int, option_id: str) -> bool:
    return conn.execute(
        """UPDATE blind_assessments SET selected_option_id = ?
           WHERE item_id = ? AND selected_option_id IS NULL""",
        (option_id, item_id),
    ).rowcount == 1


def discard_unanswered(conn: sqlite3.Connection, item_id: int) -> None:
    conn.execute(
        "DELETE FROM blind_assessments WHERE item_id = ? AND selected_option_id IS NULL",
        (item_id,),
    )


def prepare_handoff(conn: sqlite3.Connection, item_id: int, reviewer_id: int) -> None:
    conn.execute(
        """DELETE FROM blind_assessments WHERE item_id = ?
           AND (reviewer_id != ? OR selected_option_id IS NOT NULL)""",
        (item_id, reviewer_id),
    )


def attachment(conn: sqlite3.Connection, item_id: int, attachment_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT content_type, sha256 FROM attachments WHERE item_id = ? AND id = ?",
        (item_id, attachment_id),
    ).fetchone()
