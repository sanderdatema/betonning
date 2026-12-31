"""Atomic work evidence, retries, and the human test handoff."""

import pytest

from betonning.repo import users
from conftest import _create


@pytest.fixture
def worker(conn):
    actor, key = users.create(conn, handle="worker", display_name="Worker", kind="agent")
    return actor, {"Authorization": f"Bearer {key}"}


@pytest.fixture
def evidence():
    return {
        "result_md": "Added keyboard navigation.",
        "files": ["ui/src/navigation.js"],
        "checks": [
            {"name": "Focused test", "outcome": "passed", "criterion": "Keyboard navigation"},
            {"name": "Browser test", "outcome": "skipped", "skip_reason": "No browser needed"},
        ],
    }


def create_ticket(client, auth, project, **extra):
    response = _create(client, auth, project, state="in-progress", assignee="worker", **extra)
    assert response.status_code == 201
    return f"/api/v1/items/{response.json()['ref']}"


def test_completion_is_visible_and_retry_does_not_repeat_writes(client, auth, project, worker, evidence):
    _, agent = worker
    path = create_ticket(client, auth, project)
    assert "completion" not in client.get(path, headers=auth).json()
    payload = {**evidence, "idempotency_key": "navigation"}
    first = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert first.status_code == 200
    assert first.json()["item"]["state"] == "done"
    assert first.json()["completion"]["effective_state"] == "done"
    retry = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert retry.status_code == 200
    assert retry.json()["completion"] == first.json()["completion"]
    automatic_retry = client.post(f"{path}/complete-work", headers=agent, json=evidence)
    assert automatic_retry.json()["completion"] == first.json()["completion"]
    conflicting = client.post(f"{path}/complete-work", headers=agent, json={**payload, "result_md": "Different"})
    assert conflicting.status_code == 409
    detail = client.get(path, headers=auth).json()
    assert detail["completion"] == first.json()["completion"]
    assert len(detail["comments"]) == 1
    assert detail["completion"]["checks"][1]["skip_reason"] == "No browser needed"


def test_agent_completion_rolls_back_until_human_test_steps_are_provided(
    client, auth, project, worker, evidence,
):
    _, agent = worker
    path = create_ticket(client, auth, project, human_test_by="person")
    response = client.post(f"{path}/complete-work", headers=agent, json=evidence)
    assert response.status_code == 422
    detail = client.get(path, headers=auth).json()
    assert detail["state"] == "in-progress"
    assert detail["comments"] == []
    assert "completion" not in detail

    payload = {**evidence, "handover_md": "Tab to the new control and press Enter."}
    response = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert response.status_code == 200
    waiting = response.json()
    assert waiting["item"]["assignee"] == "person"
    assert waiting["completion"]["effective_state"] == "todo"
    assert waiting["completion"]["human_test_pending"] is True
    assert waiting["completion"]["handover_md"] == payload["handover_md"]
    retry = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert retry.json()["completion"] == waiting["completion"]
    reclose = client.post(f"{path}/complete-work", headers=agent, json={**payload, "result_md": "Checked again."})
    assert reclose.status_code == 409
    assert len(client.get(path, headers=auth).json()["comments"]) == 2
    approval = client.patch(path, headers=auth, json={"state": "done"})
    assert approval.json()["state"] == "done"
    assert approval.json()["human_test_pending"] is False


@pytest.mark.parametrize("policies", [
    {"api_key_scopes": ["read"]},
    {"api_key_projects": ["OTHER"]},
])
def test_completion_requires_write_and_project_rights(client, auth, project, conn, worker, evidence, policies):
    actor, agent = worker
    path = create_ticket(client, auth, project)
    users.admin_update(conn, actor["id"], policies)
    assert client.post(f"{path}/complete-work", headers=agent, json=evidence).status_code == 403
    detail = client.get(path, headers=auth).json()
    assert detail["state"] == "in-progress"
    assert detail["comments"] == []


def test_completion_requires_reason_for_skipped_checks(client, auth, project, worker, evidence):
    _, agent = worker
    path = create_ticket(client, auth, project)
    evidence["checks"][1].pop("skip_reason")
    assert client.post(f"{path}/complete-work", headers=agent, json=evidence).status_code == 422
    assert client.get(path, headers=auth).json()["comments"] == []


def test_completion_applies_comment_limit_after_creating_the_test_handoff(
    client, auth, project, worker, evidence,
):
    _, agent = worker
    path = create_ticket(client, auth, project, human_test_by="person")
    for index in range(19):
        comment = client.post(f"{path}/comments", headers=auth, json={"body_md": f"Work note {index}"})
        assert comment.status_code == 201

    response = client.post(
        f"{path}/complete-work", headers=agent,
        json={**evidence, "handover_md": "Tab to the new control and press Enter."},
    )
    assert response.status_code == 200
    assert response.json()["item"]["human_test_pending"] is True
    assert response.json()["item"]["locked_at"] is not None
    activity = client.get(f"{path}/activity", headers=auth).json()
    assert [event["type"] for event in activity].count("item.locked") == 1
