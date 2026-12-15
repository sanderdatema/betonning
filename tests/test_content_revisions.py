"""Auditable content edits, optimistic concurrency and existing access guards."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from conftest import _create
from betonning.repo import projects, users


@pytest.fixture
def discussed(client, auth, conn, project):
    agent, key = users.create(conn, handle="editor", display_name="Editor", kind="agent")
    item = _create(client, auth, project, description_md="Original assignment", plan_md="Original plan").json()
    assert client.post(f"/api/v1/items/{item['ref']}/comments", headers=auth,
                       json={"body_md": "Keep the agreed scope."}).status_code == 201
    return item, agent, {"Authorization": f"Bearer {key}"}


def patch(client, headers, **values):
    return client.patch("/api/v1/items/SOS-1", headers=headers, json=values)


def history(client, headers):
    return client.get("/api/v1/items/SOS-1/revisions", headers=headers).json()["revisions"]


def test_revision_keeps_original_text_actor_reason_and_event(client, auth, discussed):
    item, _, agent = discussed
    assert item["content_revision"] == 0
    assert history(client, auth) == []
    response = patch(client, agent, description_md="Current assignment", plan_md="Current plan",
                     expected_content_revision=0, change_reason="  Clarify the existing steps  ")
    assert response.status_code == 200
    assert response.json()["content_revision"] == 1
    revision = history(client, auth)[0]
    assert revision["actor"] == "editor"
    assert revision["created_at"]
    assert revision["reason"] == "Clarify the existing steps"
    assert revision["changes"] == {
        "description_md": {"from": "Original assignment", "to": "Current assignment"},
        "plan_md": {"from": "Original plan", "to": "Current plan"},
    }
    plan = client.get("/api/v1/items/SOS-1/plan", headers=auth).json()
    assert plan == {"plan_md": "Current plan", "content_revision": 1}
    events = client.get("/api/v1/items/SOS-1/activity", headers=auth).json()
    event = next(e for e in reversed(events) if "content_revision" in e["payload"])
    assert event["payload"]["content_revision"] == {
        "from": 0, "to": 1, "reason": revision["reason"], "fields": ["description_md", "plan_md"],
    }
    assert event["payload"]["plan_md"] == {"changed": True, "cleared": False}
    assert "Original plan" not in str(events) and "Current plan" not in str(events)


@pytest.mark.parametrize("metadata", [{}, {"change_reason": "Clarify"},
                         {"expected_content_revision": 0},
                         {"expected_content_revision": 0, "change_reason": "  "}])
def test_missing_metadata_rejects_entire_patch(client, auth, discussed, metadata):
    _, _, agent = discussed
    response = patch(client, agent, plan_md="Replacement", title="Also changed", **metadata)
    assert response.status_code == 409
    assert history(client, auth) == []
    assert client.get("/api/v1/items/SOS-1/plan", headers=auth).json()["plan_md"] == "Original plan"
    assert client.get("/api/v1/items/SOS-1", headers=auth).json()["title"] == "Iets"


def test_human_correction_makes_stale_agent_edit_fail_without_losing_text(client, auth, discussed):
    _, _, agent = discussed
    assert patch(client, auth, plan_md="Human plan").status_code == 200
    assert history(client, auth)[0]["reason"]
    response = patch(client, agent, plan_md="Agent plan", expected_content_revision=0,
                     change_reason="Clarify")
    assert response.status_code == 409
    assert response.json()["error_code"] == "content_revision_stale"
    assert response.json()["detail"]["item"]["content_revision"] == 1
    assert patch(client, agent, plan_md="Human plan", title="Stale metadata",
                 expected_content_revision=0).status_code == 409
    assert len(history(client, auth)) == 1
    assert client.get("/api/v1/items/SOS-1/plan", headers=auth).json()["plan_md"] == "Human plan"


def test_concurrent_writers_only_one_wins(client, auth, discussed):
    _, _, agent = discussed
    barrier = Barrier(2)

    def edit(text):
        barrier.wait()
        return patch(client, agent, plan_md=text, expected_content_revision=0, change_reason="Clarify")

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(edit, ["First plan", "Second plan"]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    revisions = history(client, auth)
    assert len(revisions) == 1
    assert revisions[0]["changes"]["plan_md"]["from"] == "Original plan"
    winner = next(response for response in responses if response.status_code == 200)
    assert winner.json()["content_revision"] == 1


def test_noop_partial_patch_and_clearing(client, auth, discussed):
    _, _, agent = discussed
    assert patch(client, agent, plan_md="Original plan").status_code == 200
    assert patch(client, agent, title="New title").status_code == 200
    assert history(client, auth) == []
    assert patch(client, agent, plan_md=None, expected_content_revision=0,
                 change_reason="Remove obsolete steps").status_code == 200
    revision = history(client, auth)[0]
    assert revision["changes"] == {"plan_md": {"from": "Original plan", "to": None}}
    assert client.get("/api/v1/items/SOS-1", headers=auth).json()["description_md"] == "Original assignment"


def test_history_scope_and_locked_archived_guards(client, auth, conn, discussed):
    _, editor, agent = discussed
    assert patch(client, auth, plan_md="Current plan").status_code == 200
    pid = projects.get_by_key(conn, "SOS")["id"]
    users.admin_update(conn, editor["id"], {"api_key_projects": ["OTHER"]})
    assert client.get("/api/v1/items/SOS-1/revisions", headers=agent).status_code == 403
    users.admin_update(conn, editor["id"], {"api_key_projects": ["SOS"]})
    assert client.post("/api/v1/items/SOS-1/lock", headers=auth).status_code == 200
    assert patch(client, agent, plan_md="Locked edit", expected_content_revision=1,
                 change_reason="Clarify").status_code == 409
    assert len(history(client, auth)) == 1
    projects.archive(conn, pid)
    assert patch(client, auth, plan_md="Archived edit").status_code == 409
    assert len(history(client, auth)) == 1


def test_revision_does_not_change_guardrails(client, auth, conn, discussed):
    _, _, agent = discussed
    assert client.post("/api/v1/items/SOS-1/guardrail", headers=auth, json={
        "guardrail_md": "Preserve approved acceptance criteria", "review_by": "2099-12-31",
    }).status_code == 200
    before = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert patch(client, agent, plan_md="Within scope", change_reason="Clarify",
                 expected_content_revision=0, guardrail_md="Agent replacement").status_code == 200
    after = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert after["guardrail_md"] == before["guardrail_md"]
    assert after["guardrail_proposal"] == before["guardrail_proposal"]
