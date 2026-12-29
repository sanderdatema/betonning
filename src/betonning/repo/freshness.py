"""Advisory freshness signals derived from existing task history."""

from __future__ import annotations

from datetime import datetime, timezone
import sqlite3


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _latest(*values: str | None) -> str | None:
    return max((value for value in values if value), key=_time, default=None)


def for_item(conn: sqlite3.Connection, item: sqlite3.Row) -> dict:
    """Return advice without treating state changes or agent discussion as review."""
    item_id = item["id"]
    comment = conn.execute(
        """SELECT MAX(c.updated_at) AS activity, MAX(c.answered_at) AS answer_activity,
                  MAX(CASE WHEN author.kind='human' THEN c.created_at END) AS human_comment,
                  MAX(CASE WHEN answerer.kind='human' THEN c.answered_at END) AS human_answer
           FROM comments c LEFT JOIN users author ON author.id=c.author_id
           LEFT JOIN users answerer ON answerer.id=c.answered_by WHERE c.item_id=?""",
        (item_id,),
    ).fetchone()
    event = conn.execute(
        """SELECT MAX(e.created_at) AS activity,
                  MAX(CASE WHEN e.type='item.updated' AND (
                      json_type(e.payload, '$.title') IS NOT NULL OR
                      json_type(e.payload, '$.description_md') IS NOT NULL OR
                      json_type(e.payload, '$.plan_md') IS NOT NULL
                  ) THEN e.created_at END) AS content,
                  MAX(CASE WHEN u.kind='human' AND e.type IN
                      ('comment.created', 'comment.updated', 'question.answered')
                      THEN e.created_at END) AS human
           FROM events e LEFT JOIN users u ON u.id=e.actor_id WHERE e.item_id=?""",
        (item_id,),
    ).fetchone()
    revision = conn.execute(
        "SELECT MAX(created_at) AS last FROM item_content_revisions WHERE item_id=?", (item_id,),
    ).fetchone()["last"]
    created = item["created_at"]
    content = _latest(created, event["content"], revision)
    human = _latest(comment["human_comment"], comment["human_answer"], event["human"])
    activity = _latest(item["updated_at"], created, comment["activity"], comment["answer_activity"], event["activity"])
    last_review_activity = _latest(content, human)
    assert last_review_activity is not None
    now = datetime.now(timezone.utc)
    return {
        "created_at": created,
        "age_days": max(0, (now - _time(created)).days),
        "last_activity_at": activity,
        "last_content_change_at": content,
        "last_human_interaction_at": human,
        "review_recommended": (now - _time(last_review_activity)).days >= 14,
    }
