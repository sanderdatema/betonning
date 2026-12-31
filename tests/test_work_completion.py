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
    assert first.json()["replayed"] is False
    retry = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert retry.status_code == 200
    assert retry.json() == {**first.json(), "replayed": True}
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

    reviewed = client.get(f"{path}/work-context", headers=agent).json()
    payload = {
        **evidence, "handover_md": "Tab to the new control and press Enter.",
        "expected_revision": reviewed["revision"], "idempotency_key": "test-handoff",
    }
    response = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert response.status_code == 200
    waiting = response.json()
    assert waiting["item"]["assignee"] == "person"
    assert waiting["completion"]["effective_state"] == "todo"
    assert waiting["completion"]["human_test_pending"] is True
    assert waiting["completion"]["handover_md"] == payload["handover_md"]
    assert waiting["human_test_handoff"] == {
        "id": waiting["item"]["human_test_handoff_id"],
        "tester": "person",
        "handover_md": payload["handover_md"],
    }
    assert waiting["item"]["last_event_id"] == client.get(path, headers=auth).json()["last_event_id"]
    retry = client.post(f"{path}/complete-work", headers=agent, json=payload)
    assert retry.json()["completion"] == waiting["completion"]
    reclose = client.post(f"{path}/complete-work", headers=agent,
                          json={**payload, "result_md": "Checked again.", "idempotency_key": "different-result"})
    assert reclose.status_code == 409
    assert len(client.get(path, headers=auth).json()["comments"]) == 2
    approval = client.patch(path, headers=auth, json={"state": "done"})
    assert approval.json()["state"] == "done"
    assert approval.json()["human_test_pending"] is False
    confirmed = client.post(f"{path}/complete-work", headers=agent, json=payload).json()
    assert confirmed["replayed"] is True
    assert confirmed["human_test_handoff"] is None
    assert confirmed["completion"] == waiting["completion"]
    assert confirmed["item"]["state"] == "done"
    assert confirmed["item"]["human_test_pending"] is False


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


def test_reviewed_completion_rejects_stale_context_and_project_pause(client, auth, project, worker, evidence):
    _, agent = worker
    label = client.post(f"/api/v1/projects/{project}/labels", headers=auth, json={"name": "topic"})
    assert label.status_code == 201
    path = create_ticket(client, auth, project, labels=["topic"])
    reviewed = client.get(f"{path}/work-context", headers=agent).json()
    pause = client.post(f"/api/v1/projects/{project}/decisions", headers=auth, json={
        "kind": "pause", "scope": {"kind": "label", "label": "topic"}, "source": "Fixture review",
        "reason": "Wait for examples.", "resume_condition": "Fixtures are ready.",
    })
    assert pause.status_code == 201

    response = client.post(f"{path}/complete-work", headers=agent,
                           json={**evidence, "expected_revision": reviewed["revision"]})
    assert response.status_code == 409
    current = client.get(f"{path}/work-context", headers=agent).json()
    assert current["revision"] != reviewed["revision"]
    response = client.post(f"{path}/complete-work", headers=agent,
                           json={**evidence, "expected_revision": current["revision"]})
    assert response.status_code == 409
    assert response.json()["detail"]["stop_conditions"][0]["code"] == "project_pause"
    detail = client.get(path, headers=auth).json()
    assert detail["state"] == "in-progress"
    assert detail["comments"] == []
    assert "completion" not in detail
