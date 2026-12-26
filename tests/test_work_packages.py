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


def _brief(client, headers, project, package=None, **params):
    if package is not None:
        params["package_id"] = package.rsplit("/", 1)[-1]
    return client.get(f"/api/v1/projects/{project}/resume", headers=headers, params=params).raise_for_status().json()


def test_brief_preserves_partial_rollout_after_local_completion(client, auth, project, conn, monkeypatch):
    url, _, (first, second, _), _, agent_headers, _ = _setup(client, auth, project, conn, monkeypatch)
    completion = client.post(f"/api/v1/items/{first}/complete-work", headers=auth, json={
        "result_md": "The filter accepts the new selection.",
        "files": ["src/filter.py"],
        "checks": [{"name": "Filter regression", "outcome": "passed"}],
    }).raise_for_status().json()["completion"]
    commit = "a" * 40
    checks = {"restart": {"name": "Restart", "outcome": "passed"},
              "health_check": {"name": "Readiness", "outcome": "passed"}}
    east = {"name": "east", "outcome": "passed", "commit": commit, **checks}
    west = {"name": "west", "outcome": "failed", "commit": "b" * 40, **checks}
    rollout = {"request_id": "release-1", "refs": [first], "commit": commit, "environments": [east, west]}
    client.post("/api/v1/rollouts", headers=auth, json=rollout).raise_for_status()
    retry = {**rollout, "request_id": "release-2", "environments": [east]}
    client.post("/api/v1/rollouts", headers=auth, json=retry).raise_for_status()

    before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    brief = _brief(client, agent_headers, project, url)
    assert brief["next_action"] == {"kind": "verify_rollout", "ref": first}
    assert brief["tickets"][1]["action"] == "await_previous_ticket"
    first_ticket = brief["tickets"][0]
    assert first_ticket["status"] == "completed"
    assert first_ticket["owner"] == "worker"
    assert first_ticket["local_completion"] == completion
    assert first_ticket["recovery_point"]["at"]
    assert first_ticket["rollout"]["outcome"] == "partial"
    assert first_ticket["rollout"]["latest_attempt_outcome"] == "passed"
    primary, secondary = first_ticket["rollout"]["environments"]
    assert primary["matches_commit"] is True
    assert secondary["expected_commit"] == commit
    assert secondary["observed_commit"] == west["commit"]
    assert secondary["matches_commit"] is False
    project_brief = _brief(client, agent_headers, project)
    assert any(ticket["ref"] == first for ticket in project_brief["tickets"])
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    assert client.get(f"/api/v1/items/{second}", headers=auth).json()["state"] == "todo"

    repaired_west = {**west, "outcome": "passed", "commit": commit}
    final = {**rollout, "request_id": "release-3", "environments": [repaired_west]}
    client.post("/api/v1/rollouts", headers=auth, json=final).raise_for_status()
    brief = _brief(client, agent_headers, project, url)
    assert brief["tickets"][0]["rollout"]["outcome"] == "passed"
    assert brief["next_action"] == {"kind": "review_before_start", "ref": second}


def test_brief_rechecks_scope_decisions_rights_and_expiry(client, auth, project, conn, monkeypatch):
    url, payload, (first, _, excluded), agent, agent_headers, now = _setup(client, auth, project, conn, monkeypatch)
    initial = _brief(client, agent_headers, project, url)
    assert initial["excluded_refs"] == [excluded]
    assert initial["stop_conditions"] == payload["stop_conditions"]
    assert _brief(client, agent_headers, project, url, since_revision=initial["revision"])["status"] == "unchanged"
    client.patch(f"/api/v1/items/{first}", headers=auth, json={"plan_md": "Use the updated contract."}).raise_for_status()
    changed = _brief(client, agent_headers, project, url, since_revision=initial["revision"])
    assert changed["status"] == "changed"
    assert changed["tickets"][0]["scope"] == "changed"
    assert changed["next_action"] == {"kind": "review_approval_scope", "ref": first}

    decision = client.post(f"/api/v1/projects/{project}/decisions", headers=auth, json={
        "kind": "decision", "source": "Human review", "reason": "Wait for the validation example.",
        "scope": {"kind": "project"},
    }).raise_for_status().json()
    users.admin_update(conn, agent["id"], {"api_key_scopes": ["read"], "api_key_projects": [project]})
    restricted = _brief(client, agent_headers, project, url, since_revision=changed["revision"])
    assert restricted["status"] == "changed"
    assert restricted["decisions"] == [decision]
    assert not restricted["rights"]["can_write"]
    assert not restricted["rights"]["can_assign"]
    assert client.get("/api/v1/projects/FOREIGN/resume", headers=agent_headers).status_code == 403

    client.delete(f"/api/v1/items/{first}", headers=auth).raise_for_status()
    archived = _brief(client, agent_headers, project, url)
    assert archived["tickets"][0]["scope"] == "unavailable"
    assert archived["next_action"] == {"kind": "review_archived_ticket", "ref": first}

    monkeypatch.setattr(work_packages, "_now", lambda: now + timedelta(hours=2))
    expired = _brief(client, agent_headers, project, url)
    assert expired["approval"]["expired"]
    assert expired["next_action"] == {"kind": "renew_approval", "ref": first}


def test_brief_identifies_missing_evidence_open_findings_and_human_questions(client, auth, project, conn, monkeypatch):
    url, _, (first, _, _), _, agent_headers, _ = _setup(client, auth, project, conn, monkeypatch)
    client.patch(f"/api/v1/items/{first}", headers=auth, json={"state": "in-progress"}).raise_for_status()
    finding = client.post(f"/api/v1/items/{first}/evaluations", headers=agent_headers, json={
        "category": "bug", "title": "Blank selection is not accepted",
    }).raise_for_status().json()
    brief = _brief(client, agent_headers, project, url)
    evidence = brief["tickets"][0]
    assert evidence["recovery_point"] is None
    assert evidence["rollout"]["outcome"] == "unknown"
    assert evidence["findings"] == {"count": 1, "refs": [finding["ref"]]}
    assert evidence["risks"] == ["missing_verification", "open_evaluation_findings"]
    assert brief["next_action"] == {"kind": "verify_evidence", "ref": first}

    question = client.post(f"/api/v1/items/{first}/comments", headers=agent_headers, json={
        "kind": "question", "body_md": "@person, should an empty selection be allowed?",
    }).raise_for_status().json()
    brief = _brief(client, agent_headers, project, url)
    assert brief["next_action"] == {"kind": "await_human", "ref": first}
    assert brief["tickets"][0]["human_checks"][0]["id"] == question["id"]
    assert brief["tickets"][0]["human_checks"][0]["owner"] == "person"


def test_brief_preserves_human_test_steps_for_a_legacy_handoff(client, auth, project, conn, monkeypatch):
    url, _, (first, _, _), _, agent_headers, _ = _setup(client, auth, project, conn, monkeypatch)
    client.patch(f"/api/v1/items/{first}", headers=auth, json={
        "state": "in-progress", "human_test_by": "person",
    }).raise_for_status()
    steps = "Open the filter and check that an empty selection can be saved."
    client.patch(f"/api/v1/items/{first}", headers=agent_headers, json={
        "state": "done", "handover_md": steps,
    }).raise_for_status()
    brief = _brief(client, agent_headers, project, url)
    assert brief["next_action"] == {"kind": "await_human", "ref": first}
    assert brief["tickets"][0]["human_checks"] == [
        {"kind": "human_test", "owner": "person", "status": "pending", "handover_md": steps},
    ]
