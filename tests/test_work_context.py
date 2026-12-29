"""Read-only context, scoped changes, and confirmed tracker transitions."""

import asyncio

import httpx
import pytest
from fastapi import HTTPException

from betonning import mcp_server, mcp_work
from betonning.api import work
from betonning.repo import users

from conftest import _create


def _context(client, auth, ref, previous_revision=None):
    params = {} if previous_revision is None else {"previous_revision": previous_revision}
    response = client.get(f"/api/v1/items/{ref}/work-context", params=params, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def test_full_context_and_discussion_delta(client, auth, project):
    parent = _create(client, auth, project, plan_md="Parent plan").json()["ref"]
    child = _create(
        client, auth, project, parent=parent, plan_md="Current plan", assignee="person", state="todo",
    ).json()["ref"]
    rule = client.post(
        f"/api/v1/projects/{project}/guardrails",
        headers=auth,
        json={"title": "Project rule", "guardrail_md": "Stay within the fixture."},
    )
    assert rule.status_code == 201, rule.text
    proposal = client.post(
        f"/api/v1/items/{child}/guardrail/propose", headers=auth,
        json={"kind": "set", "guardrail_md": "Proposed task rule."},
    )
    assert proposal.status_code == 200, proposal.text

    full = _context(client, auth, child)
    context = full["context"]
    assert full["status"] == "full"
    assert context["parent_plan"]["source_ref"] == parent
    assert context["parent_plan"]["content_revision"] == 0
    assert context["parent_plan"]["plan_md"] == "Parent plan"
    assert context["parent_plan"]["url"].endswith("/SOS/1")
    assert context["plan"] == {"source_ref": child, "content_revision": 0, "plan_md": "Current plan"}
    assert context["assignment"]["assignee"] == "person"
    assert [rule["guardrail_md"] for rule in context["guardrails"]["active"]] == ["Stay within the fixture."]
    assert context["guardrails"]["active"][0]["url"].endswith("/SOS/3")
    assert [p["guardrail_md"] for p in context["guardrails"]["proposals"]] == ["Proposed task rule."]
    assert context["item"]["state"] == "todo"
    assert context["stop_conditions"] == []
    assert full == _context(client, auth, child)
    assert _context(client, auth, child, full["revision"]) == {**full, "status": "unchanged", "context": {}}

    response = client.post(f"/api/v1/items/{child}/comments", headers=auth, json={"body_md": "New evidence."})
    assert response.status_code == 201, response.text
    changed = _context(client, auth, child, full["revision"])
    assert changed["status"] == "changed"
    assert list(changed["context"]) == ["discussion"]
    assert changed["context"]["discussion"][0]["body_md"] == "New evidence."
    assert changed["context"]["discussion"][0]["url"].endswith(f"/SOS/2#cmt-{response.json()['id']}")
    assert changed["last_event_id"] > full["last_event_id"]

    response = client.patch(f"/api/v1/items/{parent}", headers=auth, json={"plan_md": "Revised parent plan"})
    assert response.status_code == 200, response.text
    changed_parent = _context(client, auth, child, changed["revision"])
    assert list(changed_parent["context"]) == ["parent_plan"]
    assert changed_parent["context"]["parent_plan"]["content_revision"] == 1
    assert changed_parent["context"]["parent_plan"]["plan_md"] == "Revised parent plan"


def test_restricted_parent_is_unavailable_without_leaking_its_ref_or_content(client, conn, auth, project):
    parent = _create(client, auth, project, title="Private parent", plan_md="Private plan").json()["ref"]
    child = _create(client, auth, project, parent=parent, state="todo").json()["ref"]
    assert client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).status_code == 201
    assert client.post(f"/api/v1/items/{parent}/move", headers=auth, json={"project": "OTHER"}).status_code == 200
    actor, key = users.create(conn, handle="worker", display_name="Worker", kind="agent", agent_type="coding")
    users.admin_update(conn, actor["id"], {"api_key_projects": [project, "OTHER"]})
    scoped = {"Authorization": f"Bearer {key}"}

    original = _context(client, scoped, child)
    assert original["context"]["parent_plan"]["plan_md"] == "Private plan"
    users.admin_update(conn, actor["id"], {"api_key_projects": [project]})
    restricted = _context(client, scoped, child, original["revision"])
    assert restricted["status"] == "changed"
    assert set(restricted["context"]) == {"parent_plan", "stop_conditions"}
    assert restricted["context"]["parent_plan"] == {"status": "unavailable", "parents": []}
    assert "OTHER-" not in str(restricted) and "Private" not in str(restricted)
    assert {"code": "parent_plan_unavailable"} in restricted["context"]["stop_conditions"]
    response = client.post(f"/api/v1/items/{child}/start-work", headers=scoped,
                           json={"expected_revision": restricted["revision"]})
    assert response.status_code == 409
    users.admin_update(conn, actor["id"], {"api_key_projects": ["OTHER"]})
    denied = client.get(f"/api/v1/items/{child}/work-context", headers=scoped,
                        params={"previous_revision": original["revision"]})
    assert denied.status_code == 403
    assert "Private" not in denied.text and "context" not in denied.json()


@pytest.mark.parametrize(("language", "decision_label"), [
    ("en", "Current human decision"), ("nl", "Actueel menselijk besluit"),
])
def test_knowledge_delta_and_live_sources(client, auth, project, monkeypatch, language, decision_label):
    monkeypatch.setenv("HEGEMONE_LANGUAGE", language)
    monkeypatch.setenv("HEGEMONE_PUBLIC_URL", "https://tickets.example.org")
    ref = _create(client, auth, project, title="Orchard enclosure",
                  plan_md="Read [[enclosure]].", state="todo").json()["ref"]
    path = f"/api/v1/projects/{project}/wiki/enclosure"
    assert client.post(path.rsplit("/", 1)[0], headers=auth, json={
        "slug": "enclosure", "title": "Enclosure", "body_md": "Use the blue fence.",
    }).status_code == 201
    decision_path = f"/api/v1/projects/{project}/decisions"
    response = client.post(decision_path, headers=auth, json={
        "kind": "decision", "scope": {"kind": "project"}, "source": "Orchard review",
        "reason": "Keep the west entrance open.",
    })
    assert response.status_code == 201, response.text
    decision_id = response.json()["id"]
    full = _context(client, auth, ref)
    policy, page = full["context"]["knowledge"]
    assert policy["url"] == f"https://tickets.example.org{decision_path}/{decision_id}"
    assert decision_label in policy["details"]
    assert client.get(f"{decision_path}/{decision_id}", headers=auth).json()["reason"] == policy["excerpt"]
    assert client.get(f"{decision_path}/{2**63}", headers=auth).status_code == 422
    assert page["url"] == f"https://tickets.example.org/projects/{project}/wiki/enclosure"
    assert client.get(path, headers=auth).json()["body_md"] == page["excerpt"]

    assert client.patch(path, headers=auth, json={"body_md": "Use the silver fence."}).status_code == 200
    revision = full["revision"]
    changed = _context(client, auth, ref, revision)
    assert set(changed["context"]) == {"knowledge"}
    assert [entry["excerpt"] for entry in changed["context"]["knowledge"]] == [
        "Keep the west entrance open.", "Use the silver fence.",
    ]
    assert client.post(f"/api/v1/items/{ref}/start-work", headers=auth,
                       json={"expected_revision": revision}).status_code == 409
    assert client.delete(path, headers=auth).status_code == 204
    removed = _context(client, auth, ref, changed["revision"])
    assert removed["context"] == {"knowledge": [policy]}
    legacy = _context(client, auth, ref, full["revision"].replace("v2.", "v1.", 1))
    assert legacy["status"] == "full"


def test_related_conclusion_changes_and_disappears(client, auth, project, monkeypatch):
    monkeypatch.setenv("HEGEMONE_KNOWLEDGE_TICKET_REUSE", "1")
    assert client.put(f"/api/v1/projects/{project}/wiki-compile", headers=auth,
                      json={"enabled": True}).status_code == 200
    ref = _create(client, auth, project, title="Validate fixture").json()["ref"]
    related = _create(client, auth, project, title="Earlier repair", state="done",
                      description_md="The bronze seal prevents the leak.").json()["ref"]
    assert client.post(f"/api/v1/items/{ref}/relations", headers=auth,
                       json={"type": "relates_to", "target": related}).status_code == 201
    full = _context(client, auth, ref)
    assert full["context"]["knowledge"][0]["excerpt"] == "The bronze seal prevents the leak."
    assert full["context"]["knowledge"][0]["url"].endswith("/SOS/2")
    assert client.patch(f"/api/v1/items/{related}", headers=auth,
                        json={"description_md": "The copper seal prevents the leak."}).status_code == 200
    changed = _context(client, auth, ref, full["revision"])
    assert set(changed["context"]) == {"knowledge"}
    assert changed["context"]["knowledge"][0]["excerpt"] == "The copper seal prevents the leak."
    assert client.delete(f"/api/v1/items/{related}", headers=auth).status_code == 204
    assert _context(client, auth, ref, changed["revision"])["context"] == {"knowledge": []}


def test_start_rechecks_discussion_and_project_pause(client, auth, project):
    client.post(f"/api/v1/projects/{project}/labels", headers=auth, json={"name": "topic"})
    ref = _create(client, auth, project, labels=["topic"], state="todo").json()["ref"]
    before = _context(client, auth, ref)
    client.post(f"/api/v1/items/{ref}/comments", headers=auth, json={"body_md": "New decision."})
    start = f"/api/v1/items/{ref}/start-work"
    assert client.post(start, headers=auth, json={"expected_revision": before["revision"]}).status_code == 409

    pause = client.post(f"/api/v1/projects/{project}/decisions", headers=auth, json={
        "kind": "pause", "scope": {"kind": "label", "label": "topic"},
        "source": "Project review", "reason": "Wait for examples.", "resume_condition": "Fixtures are ready.",
    })
    assert pause.status_code == 201, pause.text
    reviewed = _context(client, auth, ref)
    assert [cause["code"] for cause in reviewed["context"]["stop_conditions"]] == ["project_pause"]
    assert client.post(start, headers=auth, json={"expected_revision": reviewed["revision"]}).status_code == 409
    assert _context(client, auth, ref)["context"]["item"]["state"] == "todo"


@pytest.mark.parametrize(
    ("payload", "expected_stop"), [
        ({"state": "backlog"}, "state_unavailable"),
        ({"state": "done"}, "state_unavailable"),
        ({"assignee": "person", "state": "todo"}, "different_assignee"),
    ],
)
def test_start_stop_conditions(client, conn, auth, project, payload, expected_stop):
    ref = _create(client, auth, project, **payload).json()["ref"]
    _, key = users.create(conn, handle="worker", display_name="Worker", kind="agent", agent_type="coding")
    agent = {"Authorization": f"Bearer {key}"}
    reviewed = _context(client, agent, ref)
    assert {"code": expected_stop} in reviewed["context"]["stop_conditions"]
    result = client.post(f"/api/v1/items/{ref}/start-work", headers=agent,
                         json={"expected_revision": reviewed["revision"]})
    assert result.status_code == 409


def test_mcp_confirms_start_and_pause_without_changing_assignment(client, auth, project, monkeypatch):
    ref = _create(client, auth, project, plan_md="Continue with the fixture.", state="todo").json()["ref"]
    monkeypatch.setattr(mcp_server, "_resolve_key", lambda ctx: None)
    monkeypatch.setattr(
        mcp_server, "_client",
        lambda key: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.app), base_url="http://test", headers=auth,
        ),
    )
    reviewed = asyncio.run(mcp_work.get_work_context(ref))
    started = asyncio.run(mcp_work.start_work(ref, reviewed["revision"]))
    assert started["state"] == "in-progress"
    assert started["assignee"] is None
    reviewed = asyncio.run(mcp_work.get_work_context(ref, reviewed["revision"]))
    assert reviewed["context"]["item"]["state"] == "in-progress"
    args = (ref, reviewed["revision"], "The fixtures need review.", "Fixture reviewer", "Read the examples.")
    with pytest.raises(RuntimeError, match="409"):
        asyncio.run(mcp_work.pause_work(*args, state="done"))
    assert _context(client, auth, ref)["context"]["discussion"] == []

    paused = asyncio.run(mcp_work.pause_work(*args))
    assert paused["state"] == "todo"
    assert paused["owner"] == "Fixture reviewer"
    assert paused["next_step"] == "Read the examples."
    with pytest.raises(RuntimeError, match="409"):
        asyncio.run(mcp_work.pause_work(*args))
    readback = _context(client, auth, ref)
    assert readback["last_event_id"] == paused["last_event_id"]
    assert readback["context"]["item"]["state"] == "todo"
    assert readback["context"]["assignment"]["assignee"] is None
    assert [c["id"] for c in readback["context"]["discussion"]] == [paused["comment_id"]]
    assert "Read the examples." in readback["context"]["discussion"][0]["body_md"]


def test_pause_rolls_back_note_if_transition_fails(client, auth, project, monkeypatch):
    ref = _create(client, auth, project, state="in-progress").json()["ref"]
    reviewed = _context(client, auth, ref)

    def reject_transition(*args, **kwargs):
        raise HTTPException(409, "Transition rejected.")

    monkeypatch.setattr(work, "apply_item_update", reject_transition)
    response = client.post(f"/api/v1/items/{ref}/pause-work", headers=auth, json={
        "expected_revision": reviewed["revision"], "owner": "Reviewer",
        "reason": "Waiting on a review.", "next_step": "Read the examples.",
    })
    assert response.status_code == 409
    assert response.json()["detail"] == "Transition rejected."
    assert _context(client, auth, ref) == reviewed


def test_human_test_pending_remains_a_stop_for_both_actions(client, conn, auth, project):
    _, key = users.create(conn, handle="worker", display_name="Worker", kind="agent", agent_type="coding")
    agent = {"Authorization": f"Bearer {key}"}
    ref = _create(client, auth, project, state="in-progress", assignee="worker", human_test_by="person").json()["ref"]
    item_path = f"/api/v1/items/{ref}"
    handover = client.patch(item_path, headers=agent, json={"state": "done", "handover_md": "Read the example."})
    assert handover.status_code == 200 and handover.json()["human_test_pending"]

    reviewed = _context(client, auth, ref)
    assert {"code": "human_test_pending"} in reviewed["context"]["stop_conditions"]
    rev = {"expected_revision": reviewed["revision"]}
    assert client.post(f"{item_path}/start-work", headers=auth, json=rev).status_code == 409
    assert client.post(f"{item_path}/pause-work", headers=auth, json={
        **rev, "owner": "Reviewer", "reason": "Wait", "next_step": "Read the example."
    }).status_code == 409
    assert _context(client, auth, ref) == reviewed
