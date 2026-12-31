from betonning.repo import execution, items

from conftest import _create


def test_plan_completion_and_execution_are_independent(client, auth, project, conn):
    plan = _create(client, auth, project, title="Design the rollout", item_type="plan", state="todo")
    assert plan.status_code == 201
    assert plan.json()["item_type"] == "plan"
    plan_ref = plan.json()["ref"]
    plan_url = f"/api/v1/items/{plan_ref}"
    task = _create(client, auth, project, title="Run the rollout", state="todo", plan_md="Run the checks.")
    assert task.status_code == 201
    assert task.json()["item_type"] == "task"
    task_ref = task.json()["ref"]
    task_url = f"/api/v1/items/{task_ref}"
    assert client.get(f"{task_url}/plan", headers=auth).json()["plan_md"] == "Run the checks."
    cards = client.get(f"/api/v1/projects/{project}/items", headers=auth).json()
    assert {card["ref"]: card["item_type"] for card in cards} == {plan_ref: "plan", task_ref: "task"}

    def get_plan():
        return client.get(plan_url, headers=auth).json()

    response = client.post(f"{plan_url}/relations", headers=auth,
                           json={"type": "relates_to", "target": task_ref})
    assert response.status_code == 201
    assert get_plan()["execution_status"] == "unscheduled"

    task_revision = execution.revision(conn, items.get_by_ref(conn, task_ref))
    response = client.post(f"{task_url}/relations", headers=auth,
                           json={"type": "implements", "target": plan_ref})
    assert response.status_code == 201
    assert response.json()["implements"] == [plan_ref]
    assert get_plan()["relations"]["implemented_by"] == [task_ref]
    assert get_plan()["execution_status"] == "open"

    response = client.patch(plan_url, headers=auth, json={"state": "done"})
    assert response.status_code == 200
    assert get_plan()["state"] == "done"
    assert get_plan()["execution_status"] == "open"
    assert client.get(task_url, headers=auth).json()["state"] == "todo"
    assert execution.revision(conn, items.get_by_ref(conn, task_ref)) == task_revision

    response = client.patch(task_url, headers=auth, json={"state": "done"})
    assert response.status_code == 200
    assert get_plan()["execution_status"] == "complete"

    response = client.request("DELETE", f"{plan_url}/relations", headers=auth,
                              json={"type": "implemented_by", "target": task_ref})
    assert response.status_code == 200
    assert get_plan()["execution_status"] == "unscheduled"
    assert get_plan()["relations"]["relates_to"] == [task_ref]


def test_batch_requires_execution_links_from_plan_to_task(client, auth, project):
    url = f"/api/v1/projects/{project}/items/batch"
    response = client.post(url, headers=auth, json=[
        {"key": "proposal", "title": "Plan the delivery", "item_type": "plan",
         "implemented_by": ["delivery"]},
        {"key": "delivery", "title": "Deliver the change"},
    ])
    assert response.status_code == 201
    plan, task = response.json()
    assert plan["item_type"] == "plan"
    assert plan["relations"]["implemented_by"] == [task["ref"]]
    assert task["relations"]["implements"] == [plan["ref"]]
    response = client.post(f"/api/v1/items/{task['ref']}/relations", headers=auth,
                           json={"type": "implemented_by", "target": plan["ref"]})
    assert response.status_code == 422


def test_plan_migration_keeps_legacy_relation_reasons(db_path, monkeypatch):
    from contextlib import closing

    from betonning import db
    from betonning.repo import projects, relations

    migrations = db._migration_files()
    plan_version = next(version for version, sql in migrations if "ADD COLUMN ticket_type" in sql)
    previous_migrations = [(version, sql) for version, sql in migrations if version < plan_version]
    with closing(db.connect(db_path)) as conn:
        with monkeypatch.context() as legacy:
            legacy.setattr(db, "_migration_files", lambda: previous_migrations)
            db.migrate(conn)
        project = projects.create(conn, key="TEST", name="Test")["id"]
        first = items.create(conn, project_id=project, title="First")
        second = items.create(conn, project_id=project, title="Second")
        row = relations.create(conn, item_id=first["id"], related_item_id=second["id"],
                               stored_type="prefer_before", reason="Shared setup")
        projects.archive(conn, project)
        db.migrate(conn)
        assert conn.execute("SELECT * FROM relations").fetchone() == row
        assert items.item_type(items.get_required(conn, first["id"])) == "task"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
