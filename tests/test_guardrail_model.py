import sqlite3
from contextlib import closing

import pytest

from betonning import db
from betonning.repo import comments, guardrails, items, labels, projects, users


def test_standalone_rule_keeps_origin_ref_and_review_history(conn):
    source_project = projects.create(conn, key="RULE", name="Rules")["id"]
    target_project = projects.create(conn, key="NEXT", name="Next")["id"]
    person, _ = users.create(conn, handle="person", display_name="Person", kind="human")
    task = items.create(conn, project_id=source_project, title="Origin task")
    rule = guardrails.create_rule(
        conn, project_id=source_project, title="Repository rule", actor_id=person["id"], origin=task
    )
    assert task["item_type"] == "task"
    assert rule["item_type"] == "guardrail"
    assert rule["state_id"] is None
    assert rule["seq"] == task["seq"] + 1
    assert guardrails.list_rules(conn, source_project) == [rule]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE items SET state_id = ? WHERE id = ?", (task["state_id"], rule["id"]))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE items SET guardrail_origin_ref = NULL WHERE id = ?", (rule["id"],))

    guardrails.set_guardrail(
        conn, rule["id"], text="Keep review notes", review_by="2030-01-01", set_by=person["id"]
    )
    data = items.serialize(conn, items.get_required(conn, rule["id"]))
    assert data["guardrail_status"] == "active"
    review = comments.create(
        conn, item_id=rule["id"], author_id=person["id"], body_md="Review concluded."
    )
    guardrails.lift(conn, rule["id"])
    items.move_to_project(conn, task["id"], target_project)
    projects.archive(conn, source_project)
    items.hard_delete(conn, task["id"])

    rule = items.get_required(conn, rule["id"])
    assert rule["guardrail_origin_id"] is None
    data = items.serialize(conn, rule)
    assert data["guardrail_origin_ref"] == "RULE-1"
    assert data["guardrail_status"] == "lifted"
    assert comments.list_for_item(conn, rule["id"]) == [review]


def test_deleting_last_label_does_not_make_rule_or_concept_project_wide(conn):
    project_id = projects.create(conn, key="RULE", name="Rules")["id"]
    person, _ = users.create(conn, handle="person", display_name="Person", kind="human")
    task = items.create(conn, project_id=project_id, title="Labelled task")
    label_id = labels.create(conn, project_id=project_id, name="release")["id"]
    labels.add_to_item(conn, task["id"], label_id)
    active = guardrails.create_rule(
        conn, project_id=project_id, title="Existing rule", actor_id=person["id"]
    )
    guardrails.set_guardrail(
        conn, active["id"], text="Rule text", review_by="2030-01-01", set_by=person["id"]
    )
    guardrails.set_scope(conn, active["id"], [label_id])
    concept = guardrails.create_rule(
        conn, project_id=project_id, title="Proposed rule", actor_id=person["id"]
    )
    guardrails.propose(
        conn, concept["id"], kind="set", text="Proposed rule text", review_by="2030-01-01",
        proposed_by=person["id"], label_ids=[label_id],
    )
    applicable = guardrails.applicable_for_item(conn, task["id"])
    assert [rule["ref"] for rule in applicable] == ["RULE-2"]

    labels.delete(conn, label_id)
    assert guardrails.applicable_for_item(conn, task["id"]) == []
    assert guardrails.project_wide(conn, project_id) == []
    assert guardrails.project_wide_count(conn, project_id) == 0
    data = items.serialize(conn, items.get_required(conn, active["id"]))
    assert data["guardrail_scope_kind"] == "labels"
    assert data["guardrail_scope"] == []
    data = items.serialize(conn, items.get_required(conn, concept["id"]))
    assert data["guardrail_status"] == "concept"
    assert data["guardrail_proposal"]["scope_kind"] == "labels"
    assert data["guardrail_proposal"]["scope"] == []

    proposal = guardrails.proposal(conn, concept["id"])
    guardrails.set_guardrail(
        conn, concept["id"], text=proposal["guardrail_md"],
        review_by=proposal["review_by"], set_by=person["id"],
    )
    guardrails.set_scope(
        conn, concept["id"], guardrails.proposal_scope_label_ids(conn, concept["id"]),
        scope_kind=proposal["scope_kind"],
    )
    guardrails.delete_proposal(conn, concept["id"])
    assert guardrails.project_wide_count(conn, project_id) == 0
    guardrails.set_scope(conn, concept["id"], [])
    assert guardrails.project_wide_count(conn, project_id) == 1


def test_rule_scope_backfill_in_archived_project(db_path, monkeypatch):
    with closing(db.connect(db_path)) as conn:
        previous_migrations = [
            (version, sql) for version, sql in db._migration_files() if version <= 68
        ]
        with monkeypatch.context() as patch:
            patch.setattr(db, "_migration_files", lambda: previous_migrations)
            db.migrate(conn)
        project_id = projects.create(conn, key="RULE", name="Rules")["id"]
        task = items.create(conn, project_id=project_id, title="Legacy task")
        label_id = labels.create(conn, project_id=project_id, name="release")["id"]
        conn.execute(
            "INSERT INTO item_guardrail_labels (item_id, label_id) VALUES (?, ?)",
            (task["id"], label_id),
        )
        conn.execute(
            """INSERT INTO item_guardrail_proposals (item_id, kind, proposed_at)
               VALUES (?, 'set', '2030-01-01')""",
            (task["id"],),
        )
        conn.execute(
            "INSERT INTO item_guardrail_proposal_labels (item_id, label_id) VALUES (?, ?)",
            (task["id"], label_id),
        )
        projects.archive(conn, project_id)

        through_model = [(v, sql) for v, sql in db._migration_files() if v <= 69]
        with monkeypatch.context() as patch:
            patch.setattr(db, "_migration_files", lambda: through_model)
            assert db.migrate(conn) == 69
        assert items.get_required(conn, task["id"])["guardrail_scope_kind"] == "labels"
        assert guardrails.proposal(conn, task["id"])["scope_kind"] == "labels"
        with pytest.raises(sqlite3.IntegrityError, match="archived_project_readonly"):
            conn.execute("UPDATE items SET title = 'New title' WHERE id = ?", (task["id"],))
        with pytest.raises(sqlite3.IntegrityError, match="archived_project_readonly"):
            conn.execute(
                "UPDATE item_guardrail_proposals SET scope_kind = 'project' WHERE item_id = ?",
                (task["id"],),
            )
