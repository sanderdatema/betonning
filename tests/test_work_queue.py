"""Read-only scheduling against temporary projects."""
import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from betonning import db, mcp_server
from betonning.repo import guardrails, model_classes, users
from betonning.server import create_app
from conftest import _create
from test_mcp_server import INITIALIZE, MCP_HEADERS, agent_env as agent_env


def test_queue_recomputes_fan_in_without_loading_all_ticket_text(agent_env):
    run = asyncio.run
    rows = run(mcp_server.create_items("SOS", [
        *[{"key": f"task{i}", "title": f"Task {i}", "state": "todo", "labels": ["routine"]} for i in range(6)],
        {"key": "join", "title": "Combine", "priority": "urgent", "state": "todo",
         "blocked_by": [f"task{i}" for i in range(6)], "plan_md": "Combine findings.", "labels": ["routine"]},
        {"title": "Later", "state": "backlog", "blocked_by": ["join"]},
    ]))
    refs = [row["ref"] for row in rows]
    queue = run(mcp_server.get_work_queue("SOS"))
    assert [r["ref"] for r in queue["ready"]] == refs[:6]
    assert queue["parallel_possible"] and queue["backlog_count"] == 1
    assert queue["blocked"] == [{"ref": refs[6], "waiting_for": refs[:6]}]
    assert "Combine findings." not in str(queue)
    for ref in refs[:6]:
        run(mcp_server.set_state(ref, "done"))
    result = run(mcp_server.get_next_item("SOS"))
    assert result["item"]["ref"] == refs[6] and result["reason"]
    assert result["item"]["plan_md"] == "Combine findings."
    assert result["item"]["freshness"]["last_content_change_at"]
    assert all(r["state"] == "done" for r in result["item"]["relations_detail"]["blocked_by"])
    assert run(mcp_server.get_item(refs[6]))["state"] == "todo"
    run(mcp_server.set_state(refs[6], "done"))
    assert run(mcp_server.get_next_item("SOS"))["item"] is None


def test_advice_priority_cycle_and_handoff(agent_env):
    run = asyncio.run
    a, b, c = [run(mcp_server.create_item("SOS", title, state="todo", priority=priority,
                                        human_test_by="person" if title == "B" else None, labels=["routine"]))["ref"]
               for title, priority in (("A", "low"), ("B", "urgent"), ("C", "high"))]
    run(mcp_server.relate_items(b, "prefer_after", a, reason="Shared component"))
    queue = run(mcp_server.get_work_queue("SOS"))
    assert [r["ref"] for r in queue["ready"]] == [c, a, b]
    assert queue["human_test_required"] == [b]
    run(mcp_server.set_state(a, "in-progress"))
    result = run(mcp_server.get_next_item("SOS"))["item"]
    assert result["ref"] == b and "handover_md" in result["next_step"]
    run(mcp_server.update_item(b, state="done", handover_md="Check the result."))
    assert run(mcp_server.get_work_queue("SOS"))["waiting_for_human"] == [{"ref": b, "reason": "human_test"}]
    run(mcp_server.set_state(a, "todo"))
    for source, target in [(a, b), (b, c), (c, a)]:
        run(mcp_server.relate_items(source, "blocks", target))
    queue = run(mcp_server.get_work_queue("SOS"))
    assert not queue["ready"] and set(queue["cycles"][0]) == {a, b, c}


def test_identity_guardrails_and_restricted_blocker(client, auth, conn, project):
    actor, key = users.create(conn, handle="worker", display_name="Worker", agent_type="coding")
    headers = {"Authorization": f"Bearer {key}"}
    model_classes.replace_all(conn, {"worker": {"routine": "example"}})
    own = _create(client, auth, project, state="todo", assignee="coding-agent",
                  labels=["routine"], workload="light", description_md="Read this.").json()
    _create(client, auth, project, state="todo", assignee="person")
    rule = _create(client, auth, project, state="backlog").json()
    guardrails.set_guardrail(conn, rule["id"], text="Project rule", review_by="2099-01-01", set_by=None)
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"})
    other = _create(client, auth, "OTHER", state="todo").json()
    client.post(f"/api/v1/items/{own['ref']}/relations", headers=auth,
                json={"type": "blocked_by", "target": other["ref"]}).raise_for_status()
    users.admin_update(conn, actor["id"], {"api_key_projects": [project]})
    url = "/api/v1/projects/SOS/work-queue"
    queue = client.get(url, headers=headers).json()
    assert not queue["ready"] and queue["blocked"][0]["restricted_blocker"]
    assert other["ref"] not in str(queue)
    client.patch(f"/api/v1/items/{other['ref']}", headers=auth, json={"state": "done"}).raise_for_status()
    result = client.get(url, params={"next_only": True}, headers=headers).json()
    item = result["item"]
    assert item["ref"] == own["ref"] and item["description_md"] == "Read this."
    assert item["model_for_you"] == {"class": "routine", "model": "example"}
    assert item["workload"] == "light" and item["project_guardrails"][0]["guardrail_md"] == "Project rule"
    assert other["ref"] not in str(result)
    assert client.get("/api/v1/projects/OTHER/work-queue", headers=headers).status_code == 403


def test_mcp_queue_limit_and_open_question(agent_env):
    run = asyncio.run
    server = mcp_server.build_server()
    first, second = [run(mcp_server.create_item("SOS", title, state="todo", labels=["routine"]))["ref"]
                     for title in ("First", "Second")]
    queue = json.loads(run(server.call_tool("get_work_queue", {"project": "SOS", "limit": 1}))[0].text)
    assert len(queue["ready"]) == 1 and queue["ready_count"] == 2
    run(mcp_server.ask_question(first, "@person, which layout?", recommended_answer=None))
    result = json.loads(run(server.call_tool("get_next_item", {"project": "SOS"}))[0].text)
    assert result["item"]["ref"] == second and not result["item"]["has_comments"]
    assert run(mcp_server.get_work_queue("SOS"))["waiting_for_human"] == [
        {"ref": first, "reason": "question"}
    ]


def test_coordination_parent_waits_for_human_review(agent_env):
    run = asyncio.run
    parent = run(mcp_server.create_item(
        "SOS", "Coordination", state="todo", priority="urgent", coordination_only=True, labels=["routine"],
    ))
    ref = parent["ref"]
    reviewed = run(mcp_server.create_item(
        "SOS", "Review", state="todo", parent=ref, human_test_by="person", labels=["routine"],
    ))["ref"]
    question = run(mcp_server.create_item("SOS", "Question", state="todo", parent=ref, labels=["routine"]))["ref"]
    run(mcp_server.update_item(reviewed, state="done", handover_md="Review the result."))
    ready = run(mcp_server.get_next_item("SOS"))["item"]
    assert ready["ref"] == ref and ready["coordination_only"]
    run(mcp_server.ask_question(question, "@person, which layout?", recommended_answer=None))

    next_work = run(mcp_server.get_next_item("SOS"))
    queue = run(mcp_server.get_work_queue("SOS", detail="execution"))
    detail = run(mcp_server.get_item(ref))
    assert next_work["item"] is None and queue["ready"] == []
    assert next_work["blocked"] == queue["blocked"] == []
    assert detail["relations"]["blocked_by"] == [] and detail["coordination_only"]
    assert detail["subtask_wait"]["reason"] == "human_review"
    assert next_work["waiting_for_subtasks"] == queue["waiting_for_subtasks"] == [
        {"ref": ref, **detail["subtask_wait"]},
    ]
    assert {item["reason"] for item in queue["waiting_for_human"]} == {"human_test", "question"}
    dependent = run(mcp_server.create_item("SOS", "Follow-up", state="todo", parent=ref, labels=["routine"]))["ref"]
    run(mcp_server.relate_items(dependent, "blocked_by", question))
    mixed = run(mcp_server.get_work_queue("SOS"))
    assert mixed["waiting_for_subtasks"][0]["reason"] == "human_review_and_dependencies"
    assert mixed["blocked"] == [{"ref": dependent, "waiting_for": [question]}]


def test_coordination_wait_respects_dependencies_and_preserves_independent_parents(client, auth, project):
    url = f"/api/v1/projects/{project}/work-queue"
    parent, independent, prerequisite = [
        _create(client, auth, project, title=title, state="todo", priority=priority, **extra)
        .raise_for_status().json()["ref"]
        for title, priority, extra in (
            ("Coordination", "urgent", {"coordination_only": True}),
            ("Independent", "high", {}),
            ("Prerequisite", "low", {}),
        )
    ]
    for ref in (parent, independent):
        child = _create(client, auth, project, parent=ref, state="todo").raise_for_status().json()["ref"]
        client.post(f"/api/v1/items/{child}/relations", headers=auth,
                    json={"type": "blocked_by", "target": prerequisite}).raise_for_status()

    def read(**params):
        return client.get(url, headers=auth, params=params).raise_for_status().json()

    next_work = read(next_only=True)
    assert next_work["item"]["ref"] == independent
    assert next_work["waiting_for_subtasks"][0]["ref"] == parent
    assert next_work["waiting_for_subtasks"][0]["reason"] == "dependencies"
    assert {entry["ref"] for entry in read()["blocked"]}.isdisjoint({parent, independent})
    client.patch(f"/api/v1/items/{parent}", headers=auth,
                 json={"coordination_only": False}).raise_for_status()
    assert read(next_only=True)["item"]["ref"] == parent
    client.patch(f"/api/v1/items/{parent}", headers=auth,
                 json={"coordination_only": True}).raise_for_status()
    client.patch(f"/api/v1/items/{prerequisite}", headers=auth, json={"state": "done"}).raise_for_status()
    assert read(next_only=True)["item"]["ref"] == parent
    assert read()["waiting_for_subtasks"] == []


def test_coordination_wait_handles_a_moved_subtask_outside_credential_scope(client, auth, conn, project):
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).raise_for_status()
    parent = _create(client, auth, project, state="todo", coordination_only=True).raise_for_status().json()["ref"]
    child = _create(client, auth, project, state="todo", parent=parent).raise_for_status().json()["ref"]
    prerequisite = _create(client, auth, project, state="todo").raise_for_status().json()["ref"]
    client.post(f"/api/v1/items/{child}/relations", headers=auth,
                json={"type": "blocked_by", "target": prerequisite}).raise_for_status()
    moved = client.post(f"/api/v1/items/{child}/move", headers=auth,
                        json={"project": "OTHER"}).raise_for_status().json()
    actor, key = users.create(conn, handle="worker", display_name="Worker", agent_type="coding")
    users.admin_update(conn, actor["id"], {"api_key_projects": [project]})
    scoped = {"Authorization": f"Bearer {key}"}
    url = f"/api/v1/projects/{project}/work-queue"
    queue = client.get(url, headers=scoped).raise_for_status().json()
    detail = client.get(f"/api/v1/items/{parent}", headers=scoped).raise_for_status().json()
    assert queue["waiting_for_subtasks"] == [{"ref": parent, **detail["subtask_wait"]}]
    assert detail["subtask_wait"]["reason"] == "restricted"
    assert detail["children_detail"] == detail["children"] == []
    assert moved["ref"] not in json.dumps({"queue": queue, "detail": detail})
    assert client.get(f"/api/v1/items/{moved['ref']}", headers=scoped).status_code == 403
    unscoped = client.get(f"/api/v1/items/{parent}", headers=auth).raise_for_status().json()
    assert unscoped["children"] == [moved["ref"]]
    assert unscoped["subtask_wait"]["reason"] == "dependencies"


def _apply_queue_changes(previous, delta):
    ready = {item["ref"]: item for item in previous["ready"]}
    for ref in delta["removed"]:
        del ready[ref]
    for item in delta["added"] + delta["changed"]:
        ready[item["ref"]] = item
    assert set(ready) == set(delta["order"])
    metadata = {k: v for k, v in delta.items() if k not in {"added", "changed", "removed", "order"}}
    return {**metadata, "status": "full", "ready": [ready[ref] for ref in delta["order"]]}


def test_queue_revisions_reconstruct_order_and_selection_boundary(client, auth, project):
    url = f"/api/v1/projects/{project}/work-queue"
    first, second, third = [
        _create(client, auth, project, title=title, state="todo", priority="high",
                plan_md="## Sample plan").raise_for_status().json()["ref"]
        for title in ("First", "Second", "Third")
    ]

    def read(**params):
        return client.get(url, headers=auth, params={"detail": "compact", "limit": 2, **params}).raise_for_status().json()

    baseline = read()
    assert baseline["status"] == "full"
    assert [r["ref"] for r in baseline["ready"]] == [first, second]
    assert baseline["ready"][0] == {"ref": first, "title": "First", "priority": "high"}
    assert read(detail="execution")["ready"][0]["has_plan"]
    assert read(detail="full")["ready"][0]["plan_md"] == "## Sample plan"
    assert read(limit=1, previous_revision=baseline["revision"])["status"] == "full"
    assert read(detail="execution", previous_revision=baseline["revision"])["status"] == "full"
    assert read(previous_revision="unknown")["status"] == "full"

    unchanged = read(previous_revision=baseline["revision"])
    assert unchanged["status"] == "unchanged"
    assert unchanged["added"] == unchanged["changed"] == unchanged["removed"] == []
    assert _apply_queue_changes(baseline, unchanged) == baseline

    client.post(f"/api/v1/items/{first}/relations", headers=auth,
                json={"type": "prefer_after", "target": second, "reason": "Shared component"}).raise_for_status()
    reordered = read(previous_revision=baseline["revision"])
    assert reordered["status"] == "changed"
    assert reordered["added"] == reordered["changed"] == reordered["removed"] == []
    assert reordered["order"] == [second, first]
    reordered_full = read()
    assert _apply_queue_changes(baseline, reordered) == reordered_full

    client.patch(f"/api/v1/items/{first}", headers=auth, json={"title": "Edited"}).raise_for_status()
    client.patch(f"/api/v1/items/{second}", headers=auth, json={"state": "done"}).raise_for_status()
    delta = read(previous_revision=reordered["revision"])
    assert [r["ref"] for r in delta["added"]] == [third]
    assert [r["ref"] for r in delta["changed"]] == [first]
    assert delta["removed"] == [second]
    assert delta["ready_count"] == 2
    assert _apply_queue_changes(reordered_full, delta) == read()


def test_queue_deltas_keep_current_stop_conditions(client, auth, conn, project):
    base = f"/api/v1/projects/{project}"
    client.post(f"{base}/labels", headers=auth, json={"name": "Interface"}).raise_for_status()
    paused = _create(client, auth, project, title="Pause", state="todo", labels=["Interface"]).json()["ref"]
    tester = _create(client, auth, project, title="Review", state="todo", human_test_by="person").json()["ref"]
    blocked = _create(client, auth, project, title="Blocked", state="todo").json()["ref"]
    _, key = users.create(conn, handle="worker", display_name="Worker", agent_type="coding")
    worker = {"Authorization": f"Bearer {key}"}

    def read(**params):
        return client.get(f"{base}/work-queue", headers=worker,
                          params={"detail": "compact", **params}).raise_for_status().json()

    baseline = read()
    assert baseline["human_test_required"] == [tester]
    client.post(f"{base}/decisions", headers=auth, json={
        "kind": "pause", "source": "Planning review", "reason": "Wait for review",
        "scope": {"kind": "label", "label": "Interface"}, "resume_condition": "Proposal approved",
    }).raise_for_status()
    client.patch(f"/api/v1/items/{tester}", headers=worker,
                 json={"state": "done", "handover_md": "Review the output."}).raise_for_status()
    client.post(f"/api/v1/items/{blocked}/relations", headers=auth,
                json={"type": "blocked_by", "target": paused}).raise_for_status()

    changed = read(previous_revision=baseline["revision"])
    current = read()
    assert changed["status"] == "changed"
    assert _apply_queue_changes(baseline, changed) == current
    unchanged = read(previous_revision=changed["revision"])
    assert unchanged["status"] == "unchanged"
    assert unchanged["paused"][0]["ref"] == paused
    assert unchanged["waiting_for_human"] == [{"ref": tester, "reason": "human_test"}]
    assert unchanged["blocked"] == [{"ref": blocked, "waiting_for": [paused]}]
    assert unchanged["paused_count"] == unchanged["waiting_for_human_count"] == unchanged["blocked_count"] == 1
    assert unchanged["reason"] and unchanged["order"] == []
    assert _apply_queue_changes(current, unchanged) == current


def test_queue_revisions_fall_back_after_access_changes(client, auth, conn, project):
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).raise_for_status()
    blocker = _create(client, auth, "OTHER", state="todo").json()["ref"]
    own = _create(client, auth, project, state="todo").json()["ref"]
    client.post(f"/api/v1/items/{own}/relations", headers=auth,
                json={"type": "blocked_by", "target": blocker}).raise_for_status()
    actor, key = users.create(conn, handle="worker", display_name="Worker", agent_type="coding")
    headers = {"Authorization": f"Bearer {key}"}
    url = f"/api/v1/projects/{project}/work-queue"

    def read(who=headers, **params):
        return client.get(url, headers=who, params={"detail": "execution", **params}).raise_for_status().json()

    before = read()
    assert before["blocked"] == [{"ref": own, "waiting_for": [blocker]}]
    assert read(auth, previous_revision=before["revision"])["status"] == "full"
    users.admin_update(conn, actor["id"], {"api_key_projects": [project]})
    after = read(previous_revision=before["revision"])
    assert after["status"] == "full"
    assert after["blocked"] == [{"ref": own, "waiting_for": [], "restricted_blocker": True}]
    delta = read(previous_revision=after["revision"])
    assert delta["status"] == "unchanged" and blocker not in json.dumps(delta)
    users.admin_update(conn, actor["id"], {"api_key_scopes": ["read"]})
    assert read(previous_revision=after["revision"])["status"] == "full"
    users.admin_update(conn, actor["id"], {"api_key_projects": ["OTHER"]})
    assert client.get(url, headers=headers, params={"previous_revision": after["revision"]}).status_code == 403


def test_http_mcp_queue_unchanged_response_is_smaller_and_scoped(tmp_path, monkeypatch):
    path = tmp_path / "queue.db"
    conn = db.init_db(path)
    _, human_key = users.create(conn, handle="person", display_name="Person", kind="human")
    agent, agent_key = users.create(conn, handle="worker", display_name="Worker")
    users.admin_update(conn, agent["id"], {"api_key_projects": ["SOS"]})
    conn.close()
    app = create_app(path, enable_dispatcher=False, enable_mcp=True, enable_api_limits=False)
    monkeypatch.setattr(mcp_server, "_client", lambda key: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={"Authorization": f"Bearer {key}"},
    ))
    auth = {"Authorization": f"Bearer {human_key}"}
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {agent_key}"}
    with TestClient(app) as client:
        for key in ("SOS", "OTHER"):
            client.post("/api/v1/projects", headers=auth, json={"key": key, "name": key}).raise_for_status()
        blocker = _create(client, auth, "OTHER", state="todo").json()["ref"]
        blocked = _create(client, auth, "SOS", state="todo").json()["ref"]
        client.post(f"/api/v1/items/{blocked}/relations", headers=auth,
                    json={"type": "blocked_by", "target": blocker}).raise_for_status()
        for number in range(4):
            _create(client, auth, "SOS", title=f"Task with descriptive title {number}", state="todo").raise_for_status()
        handshake = client.post("/mcp/", json=INITIALIZE, headers=headers).raise_for_status()
        headers["Mcp-Session-Id"] = handshake.headers["mcp-session-id"]
        client.post("/mcp/", headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"}).raise_for_status()

        def read(request_id, **params):
            response = client.post("/mcp/", headers=headers, json={
                "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                "params": {"name": "get_work_queue", "arguments": {
                    "project": "SOS", "detail": "execution", **params,
                }},
            }).raise_for_status()
            result = json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))
            assert not result["result"].get("isError")
            return response.content, json.loads(result["result"]["content"][0]["text"])

        full_response, baseline = read(2)
        delta_response, delta = read(3, previous_revision=baseline["revision"])
        assert len(delta_response) < len(full_response)
        assert blocker.encode() not in full_response and blocker.encode() not in delta_response
        assert delta["status"] == "unchanged"
        assert delta["blocked"] == [{"ref": blocked, "waiting_for": [], "restricted_blocker": True}]
        assert _apply_queue_changes(baseline, delta) == baseline
