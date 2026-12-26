"""A saved selection is advisory, ordered, and checked against live work."""
from datetime import datetime, timedelta, timezone

from betonning.repo import work_packages, users
from conftest import _create


def _setup(client, auth, project, conn, monkeypatch):
    agent, key = users.create(conn, handle="worker", display_name="Worker", agent_type="coding")
    agent_headers = {"Authorization": f"Bearer {key}"}
    first = _create(client, auth, project, title="Collect requirements", state="todo", assignee="worker").json()["ref"]
    second = _create(client, auth, project, title="Make the change", state="todo").json()["ref"]
    excluded = _create(client, auth, project, title="Follow-up", state="backlog").json()["ref"]
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(work_packages, "_now", lambda: now)
    payload = {
        "approved": True,
        "goal": "Update the ticket details.",
        "selection": [{"ref": first, "preparation": "Read the existing documentation."}, {"ref": second}],
        "excluded_refs": [excluded],
        "exclusions": ["Deployment"],
        "stop_conditions": ["Stop before changing public configuration."],
        "valid_until": (now + timedelta(hours=1)).isoformat(),
    }
    url = f"/api/v1/projects/{project}/work-packages"
    assert client.post(url, json=payload, headers=agent_headers).status_code == 403
    result = client.post(url, json=payload, headers=auth)
    assert result.status_code == 201, result.text
    return url + f"/{result.json()['id']}", payload, (first, second, excluded), agent, agent_headers, now


def test_resume_preserves_scope_and_rechecks_state_owner_and_question(client, auth, project, conn, monkeypatch):
    url, payload, (first, second, excluded), _, agent_headers, _ = _setup(
        client, auth, project, conn, monkeypatch,
    )
    resume = client.get(url, headers=agent_headers).json()
    assert resume["next_action"] == {"kind": "review_before_start", "ref": first}
    assert [entry["ref"] for entry in resume["selection"]] == [first, second]
    assert resume["selection"][1]["action"] == "await_previous_ticket"
    assert resume["approval"]["by"] == "person"
    for field in ("goal", "excluded_refs", "exclusions", "stop_conditions"):
        assert resume[field] == payload[field]
    assert client.get(f"/api/v1/items/{first}", headers=auth).json()["state"] == "todo"

    client.patch(f"/api/v1/items/{first}", json={"state": "in-progress"}, headers=auth).raise_for_status()
    active = client.get(url, headers=agent_headers).json()
    assert active["next_action"] == {"kind": "review_before_continuing", "ref": first}
    assert active["selection"][0]["owner"] == "worker"
    assert active["selection"][0]["state"] == "in-progress"
    assert client.get(url, headers=auth).json()["next_action"]["kind"] == "contact_owner"

    question = client.post(f"/api/v1/items/{first}/comments", headers=agent_headers,
                           json={"kind": "question", "body_md": "@person, which layout?"})
    question.raise_for_status()
    waiting = client.get(url, headers=agent_headers).json()
    assert waiting["next_action"] == {"kind": "await_human", "ref": first}
    assert waiting["selection"][0]["open_check"] == {
        "kind": "question", "question_id": question.json()["id"], "owner": "person",
    }
    assert not waiting["selection"][0]["preparation"]["available"]

    client.post(f"/api/v1/comments/{question.json()['id']}/answer", headers=auth,
                json={"text": "Use the compact layout."}).raise_for_status()
    client.patch(f"/api/v1/items/{first}", json={"state": "done"}, headers=auth).raise_for_status()
    resumed = client.get(url, headers=agent_headers).json()
    assert resumed["selection"][0]["status"] == "completed"
    assert resumed["selection"][0]["open_check"] is None
    assert resumed["next_action"] == {"kind": "review_before_start", "ref": second}

    client.patch(f"/api/v1/items/{second}", json={"state": "backlog"}, headers=auth).raise_for_status()
    assert client.get(url, headers=agent_headers).json()["next_action"] == {
        "kind": "await_backlog_release", "ref": second,
    }
    assert client.get(f"/api/v1/items/{excluded}", headers=auth).json()["state"] == "backlog"


def test_resume_preparation_cannot_bypass_hard_blocker_permissions_or_expiry(client, auth, project, conn, monkeypatch):
    url, payload, (first, second, _), agent, agent_headers, now = _setup(client, auth, project, conn, monkeypatch)
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).raise_for_status()
    blocker = _create(client, auth, "OTHER", title="Prerequisite", state="todo").json()["ref"]
    client.post(f"/api/v1/items/{first}/relations", headers=auth,
                json={"type": "blocked_by", "target": blocker}).raise_for_status()
    users.admin_update(conn, agent["id"], {"api_key_projects": [project]})
    blocked = client.get(url, headers=agent_headers).json()
    assert blocked["next_action"] == {"kind": "prepare", "ref": first}
    assert blocked["selection"][0]["action"] == "await_dependencies"
    assert blocked["selection"][0]["blocker"] == {"waiting_for": [], "restricted_blocker": True}
    assert blocked["selection"][1]["action"] == "await_previous_ticket"
    assert blocker not in str(blocked)
    assert blocked["selection"][0]["preparation"]["available"]
    assert client.get(f"/api/v1/items/{first}", headers=auth).json()["state"] == "todo"

    users.admin_update(conn, agent["id"], {"api_key_scopes": ["read"]})
    read_only = client.get(url, headers=agent_headers).json()
    assert read_only["selection"][0]["action"] == "review_assignment"
    assert not read_only["selection"][0]["preparation"]["available"]
    assert client.get(url.replace(f"/{project}/", "/OTHER/"), headers=agent_headers).status_code == 403

    monkeypatch.setattr(work_packages, "_now", lambda: now + timedelta(hours=2))
    expired = client.get(url, headers=agent_headers).json()
    assert expired["approval"]["expired"]
    assert expired["next_action"] == {"kind": "renew_approval", "ref": first}
    assert not expired["selection"][0]["preparation"]["available"]
    assert client.post(url.rsplit("/", 1)[0], json=payload, headers=auth).status_code == 422
