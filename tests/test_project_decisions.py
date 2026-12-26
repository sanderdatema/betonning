"""Project decisions, audit history and queue selection."""
from betonning.repo import users
from conftest import _create


def _pause(label: str) -> dict:
    return {
        "kind": "pause", "source": "Planning review", "reason": f"Wait for {label} review",
        "scope": {"kind": "label", "label": label}, "resume_condition": f"Approve the {label} proposal",
    }


def _record(client, headers, url, body):
    return client.post(url, headers=headers, json=body).raise_for_status().json()


def test_overlapping_pauses_apply_to_new_tickets_until_each_is_resumed(client, auth, project):
    base = f"/api/v1/projects/{project}"
    url = f"{base}/decisions"
    for label in ("Interface", "Billing"):
        client.post(f"{base}/labels", headers=auth, json={"name": label}).raise_for_status()
    both = _create(client, auth, project, state="todo", labels=["Interface", "Billing"]).raise_for_status().json()
    unpaused = _create(client, auth, project, state="todo").raise_for_status().json()
    first = _record(client, auth, url, _pause("Interface"))
    second = _record(client, auth, url, _pause("Billing"))
    later = _create(client, auth, project, state="todo", labels=["Billing"]).raise_for_status().json()

    queue = client.get(f"{base}/work-queue", headers=auth).raise_for_status().json()
    assert [row["ref"] for row in queue["ready"]] == [unpaused["ref"]]
    assert queue["paused_count"] == 2
    assert [row["ref"] for row in queue["paused"]] == [both["ref"], later["ref"]]
    assert [entry["decision_id"] for entry in queue["paused"][0]["decisions"]] == [first["id"], second["id"]]
    assert queue["paused"][1]["decisions"][0]["reason"] == second["reason"]
    assert queue["paused"][1]["decisions"][0]["resume_condition"] == second["resume_condition"]
    choice = client.get(f"{base}/work-queue", headers=auth, params={"next_only": True}).raise_for_status().json()
    assert choice["item"]["ref"] == unpaused["ref"]

    resume = {"kind": "resume", "source": "Follow-up review", "reason": "Proposal approved", "condition_met": True}
    resumed_first = _record(client, auth, url, resume | {"supersedes": first["id"]})
    queue = client.get(f"{base}/work-queue", headers=auth).raise_for_status().json()
    assert queue["paused_count"] == 2
    assert all([entry["decision_id"] for entry in row["decisions"]] == [second["id"]] for row in queue["paused"])
    assert client.post(url, headers=auth, json=resume | {"supersedes": first["id"]}).status_code == 409
    assert client.get(url, headers=auth).json() == [second]

    _record(client, auth, url, resume | {"supersedes": second["id"]})
    queue = client.get(f"{base}/work-queue", headers=auth).raise_for_status().json()
    assert queue["paused_count"] == 0
    assert [row["ref"] for row in queue["ready"]] == [both["ref"], unpaused["ref"], later["ref"]]
    history = client.get(url, headers=auth, params={"effective_only": False}).raise_for_status().json()
    original = next(row for row in history if row["id"] == first["id"])
    assert original["superseded_by"] == resumed_first["id"] and not original["effective"]
    assert resumed_first["resume_condition"] == first["resume_condition"]
    assert [client.get(f"/api/v1/items/{row['ref']}", headers=auth).json()["state"] for row in (both, later)] == ["todo", "todo"]


def test_decisions_are_project_scoped_with_human_only_mutation(client, auth, conn, project):
    base = f"/api/v1/projects/{project}"
    url = f"{base}/decisions"
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).raise_for_status()
    client.post(f"{base}/labels", headers=auth, json={"name": "Interface"}).raise_for_status()
    actor, key = users.create(conn, handle="worker", display_name="Worker", agent_type="coding")
    agent_headers = {"Authorization": f"Bearer {key}"}
    users.admin_update(conn, actor["id"], {"api_key_projects": [project], "api_key_scopes": ["read", "write", "admin"]})

    general = {
        "kind": "decision", "source": "Design review", "reason": "Use the shared component",
        "scope": {"kind": "project"},
    }
    original = _record(client, auth, url, general)
    revised = _record(client, auth, url, general | {"supersedes": original["id"], "reason": "Use the compact variant"})
    paused = _record(client, auth, url, _pause("Interface"))
    resume = {
        "kind": "resume", "source": "Follow-up review", "reason": "Proposal approved",
        "supersedes": paused["id"], "condition_met": True,
    }
    assert client.get(url, headers=agent_headers).raise_for_status().json() == [paused, revised]
    assert client.get("/api/v1/projects/OTHER/decisions", headers=agent_headers).status_code == 403
    for body in (general, _pause("Interface"), resume):
        assert client.post(url, headers=agent_headers, json=body).status_code == 403
    assert client.post(url, headers=auth, json=resume | {"condition_met": False}).status_code == 422
    assert client.post(url, headers=auth, json=general | {"supersedes": paused["id"]}).status_code == 409
    assert client.post("/api/v1/projects/OTHER/decisions", headers=auth, json=resume).status_code == 409
    assert client.get(url, headers=auth).json() == [paused, revised]
