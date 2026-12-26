"""Freshness is advisory and ignores automated activity for review age."""

from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from betonning.repo import freshness, work_context
from conftest import _create


def _ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


@pytest.fixture
def history():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE users (id INTEGER, kind TEXT);
        CREATE TABLE comments (item_id INTEGER, author_id INTEGER, answered_by INTEGER,
            created_at TEXT, updated_at TEXT, answered_at TEXT);
        CREATE TABLE events (item_id INTEGER, actor_id INTEGER, type TEXT, payload TEXT, created_at TEXT);
        CREATE TABLE item_content_revisions (item_id INTEGER, created_at TEXT);
        INSERT INTO users VALUES (1, 'human'), (2, 'agent');
    """)
    yield conn
    conn.close()


def test_old_and_fresh_tickets_and_content_change(history):
    item = {"id": 1, "created_at": _ago(45), "updated_at": _ago(45)}
    assert freshness.for_item(history, item)["review_recommended"] is True
    history.execute("INSERT INTO events VALUES (1, 2, 'item.updated', ?, ?)",
                    ('{"plan_md": {"changed": true}}', _ago(1)))
    advice = freshness.for_item(history, item)
    assert advice["age_days"] == 45
    assert advice["review_recommended"] is False
    assert advice["last_content_change_at"] == advice["last_activity_at"]
    item["created_at"] = _ago(2)
    assert freshness.for_item(history, item)["review_recommended"] is False


def test_review_boundary(history):
    item = {"id": 1, "created_at": _ago(14), "updated_at": _ago(14)}
    assert freshness.for_item(history, item)["review_recommended"] is True
    item["created_at"] = _ago(13)
    assert freshness.for_item(history, item)["review_recommended"] is False


def test_agent_activity_and_answers_do_not_reset_review(history):
    item = {"id": 1, "created_at": _ago(45), "updated_at": _ago(1)}
    history.execute("INSERT INTO comments VALUES (1, 2, 2, ?, ?, ?)", (_ago(2), _ago(1), _ago(1)))
    latest = _ago(1)
    history.execute("INSERT INTO events VALUES (1, 2, 'item.updated', ?, ?)", ('{"state": {}}', latest))
    advice = freshness.for_item(history, item)
    assert advice["review_recommended"] is True
    assert advice["last_human_interaction_at"] is None
    assert advice["last_activity_at"] == latest


def test_human_answer_to_agent_question_resets_review(history):
    item = {"id": 1, "created_at": _ago(45), "updated_at": _ago(45)}
    answer = _ago(2)
    history.execute("INSERT INTO comments VALUES (1, 2, 1, ?, ?, ?)", (_ago(40), _ago(40), answer))
    advice = freshness.for_item(history, item)
    assert advice["last_human_interaction_at"] == answer
    assert advice["review_recommended"] is False


def test_snapshot_freshness_does_not_change_revision(client, conn, auth, project, monkeypatch):
    ref = _create(client, auth, project).json()["ref"]
    endpoint = f"/api/v1/items/{ref}/work-context"
    first = client.get(endpoint, headers=auth).json()
    advice = {**first["freshness"], "age_days": first["freshness"]["age_days"] + 1}
    monkeypatch.setattr(work_context.freshness, "for_item", lambda conn, item: advice)
    second = client.get(endpoint, headers=auth, params={"previous_revision": first["revision"]}).json()
    assert second["status"] == "unchanged"
    assert second["revision"] == first["revision"]
    assert second["freshness"] == advice
