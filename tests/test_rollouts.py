"""Batch rollout evidence is scoped, retry-safe and independent of work state."""

from __future__ import annotations

import pytest

from betonning.repo import users

from conftest import _create


_COMMIT = "a" * 40
_PRIOR_COMMIT = "b" * 40


@pytest.fixture
def rollout_body(client, auth, project):
    closed = _create(client, auth, project, title="Completed work", state="done")
    assert closed.status_code == 201
    assert client.post(
        "/api/v1/projects", headers=auth, json={"key": "PLAZA", "name": "Plaza"}
    ).status_code == 201
    active = _create(client, auth, "PLAZA", title="Active work", state="in-progress")
    assert active.status_code == 201
    return {
        "request_id": "release-1",
        "refs": [closed.json()["ref"], active.json()["ref"]],
        "commit": _COMMIT,
        "environments": [
            {
                "name": "primary",
                "outcome": "passed",
                "commit": _COMMIT,
                "restart": {"name": "Service restart", "outcome": "passed"},
                "health_check": {"name": "Readiness check", "outcome": "passed", "detail": "HTTP 200"},
            },
            {
                "name": "secondary",
                "outcome": "failed",
                "commit": _PRIOR_COMMIT,
                "restart": {"name": "Service restart", "outcome": "failed", "detail": "Rolled back"},
                "health_check": {
                    "name": "Readiness check", "outcome": "skipped",
                    "skip_reason": "The intended revision never started",
                },
            },
        ],
    }


def _record(client, headers, body):
    return client.post("/api/v1/rollouts", headers=headers, json=body)


def _for_item(client, headers, ref):
    return client.get(f"/api/v1/items/{ref}/rollouts", headers=headers)


def test_local_commit_on_closed_ticket_preserves_state_and_permissions(client, auth, conn, project):
    ref = _create(client, auth, project, title="Completed work", state="done").json()["ref"]
    actor, key = users.create(conn, handle="recorder", display_name="Recorder", kind="agent")
    headers = {"Authorization": f"Bearer {key}"}
    body = {"request_id": "local-1", "refs": [ref], "commit": _COMMIT, "environments": []}

    denied_comment = client.post(f"/api/v1/items/{ref}/comments", headers=headers, json={"body_md": "Commit recorded"})
    assert denied_comment.status_code == 409
    assert "record_delivery" in denied_comment.json()["detail"]["message"]
    assert denied_comment.json()["error_code"] == "closed_comment_forbidden"
    users.admin_update(conn, actor["id"], {"api_key_scopes": ["read"]})
    assert _record(client, headers, body).status_code == 403
    users.admin_update(conn, actor["id"], {"api_key_scopes": ["read", "write"], "api_key_projects": ["OTHER"]})
    assert _record(client, headers, body).status_code == 403
    users.admin_update(conn, actor["id"], {"api_key_projects": [project]})
    saved = _record(client, headers, body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["outcome"] == "skipped"
    assert saved.json()["environments"] == []
    assert _record(client, headers, body).json()["replayed"] is True
    assert _for_item(client, headers, ref).json()["rollouts"][0]["commit"] == _COMMIT
    assert conn.execute("SELECT actor_id FROM rollouts WHERE id=?", (saved.json()["id"],)).fetchone()[0] == actor["id"]
    assert client.get(f"/api/v1/items/{ref}", headers=auth).json()["state"] == "done"
    assert client.delete(f"/api/v1/projects/{project}", headers=auth).status_code == 204
    assert _record(client, headers, {**body, "request_id": "local-2"}).status_code == 409
    assert len(_for_item(client, auth, ref).json()["rollouts"]) == 1


def test_mixed_delivery_is_shared_and_keeps_work_status(client, auth, rollout_body):
    closed, active = rollout_body["refs"]
    response = _record(client, auth, rollout_body)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["outcome"] == "partial"
    assert saved["commit"] == _COMMIT
    assert saved["replayed"] is False
    passed, failed = saved["environments"]
    assert (passed["name"], passed["outcome"], passed["commit"]) == ("primary", "passed", _COMMIT)
    assert (failed["name"], failed["outcome"], failed["commit"]) == ("secondary", "failed", _PRIOR_COMMIT)
    assert failed["restart"]["detail"] == "Rolled back"
    assert failed["health_check"]["skip_reason"] == "The intended revision never started"

    for ref, state in ((closed, "done"), (active, "in-progress")):
        history = _for_item(client, auth, ref).json()
        assert history["ref"] == ref
        assert history["rollouts"] == [
            {key: value for key, value in saved.items() if key not in {"refs", "replayed"}}
        ]
        assert client.get(f"/api/v1/items/{ref}", headers=auth).json()["state"] == state


def test_scopes_apply_to_every_ref_and_denial_writes_nothing(client, auth, conn, rollout_body):
    actor, key = users.create(conn, handle="recorder", display_name="Recorder", kind="agent")
    limited = {"Authorization": f"Bearer {key}"}
    allowed, denied = rollout_body["refs"]
    users.admin_update(conn, actor["id"], {"api_key_projects": [allowed.rsplit("-", 1)[0]]})
    assert _record(client, limited, rollout_body).status_code == 403
    assert _for_item(client, limited, denied).status_code == 403
    assert _for_item(client, limited, allowed).json()["rollouts"] == []

    users.admin_update(conn, actor["id"], {"api_key_scopes": ["read"]})
    own_project = {**rollout_body, "refs": [allowed]}
    assert _record(client, limited, own_project).status_code == 403
    users.admin_update(conn, actor["id"], {"api_key_scopes": ["read", "write"]})
    assert _record(client, limited, own_project).status_code == 200
    assert _for_item(client, auth, denied).json()["rollouts"] == []


def test_request_retry_reuses_one_record_and_conflicting_reuse_fails(client, auth, rollout_body):
    first = _record(client, auth, rollout_body)
    assert first.status_code == 200, first.text
    reordered = {
        **rollout_body,
        "commit": rollout_body["commit"].upper(),
        "refs": [ref.lower() for ref in reversed(rollout_body["refs"])],
        "environments": list(reversed(rollout_body["environments"])),
    }
    replay = _record(client, auth, reordered)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {**first.json(), "replayed": True}

    conflict = {**rollout_body, "refs": rollout_body["refs"][:1]}
    assert _record(client, auth, conflict).status_code == 409
    for ref in rollout_body["refs"]:
        assert len(_for_item(client, auth, ref).json()["rollouts"]) == 1


def test_archived_project_rejects_batch_without_changing_active_project(client, auth, rollout_body):
    assert client.delete("/api/v1/projects/PLAZA", headers=auth).status_code == 204
    response = _record(client, auth, rollout_body)
    assert response.status_code == 409, response.text
    assert response.json()["error_code"] == "project_archived_readonly"
    for ref in rollout_body["refs"]:
        assert _for_item(client, auth, ref).json()["rollouts"] == []


def test_mismatched_active_commit_cannot_be_reported_as_passed(client, auth, rollout_body):
    rollout_body["environments"][0]["commit"] = _PRIOR_COMMIT
    assert _record(client, auth, rollout_body).status_code == 422
