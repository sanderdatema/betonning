"""Read-only scheduling against temporary projects."""
import asyncio
import json

from betonning import mcp_server
from betonning.repo import guardrails, model_classes, users
from conftest import _create
from test_mcp_server import agent_env as agent_env, isolated_mcp_configuration as isolated_mcp_configuration


def test_queue_recomputes_fan_in_without_loading_all_ticket_text(agent_env):
    run = asyncio.run
    rows = run(mcp_server.create_items("SOS", [
        *[{"key": f"task{i}", "title": f"Task {i}", "state": "todo"} for i in range(6)],
        {"key": "join", "title": "Combine", "priority": "urgent", "state": "todo",
         "blocked_by": [f"task{i}" for i in range(6)], "plan_md": "Combine findings."},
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
    assert all(r["state"] == "done" for r in result["item"]["relations_detail"]["blocked_by"])
    assert run(mcp_server.get_item(refs[6]))["state"] == "todo"
    run(mcp_server.set_state(refs[6], "done"))
    assert run(mcp_server.get_next_item("SOS"))["item"] is None


def test_advice_priority_cycle_and_handoff(agent_env):
    run = asyncio.run
    a, b, c = [run(mcp_server.create_item("SOS", title, state="todo", priority=priority,
                                        human_test_by="person" if title == "B" else None))["ref"]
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
    first, second = [run(mcp_server.create_item("SOS", title, state="todo"))["ref"]
                     for title in ("First", "Second")]
    queue = json.loads(run(server.call_tool("get_work_queue", {"project": "SOS", "limit": 1}))[0].text)
    assert len(queue["ready"]) == 1 and queue["ready_count"] == 2
    run(mcp_server.ask_question(first, "@person, which layout?", recommended_answer=None))
    result = json.loads(run(server.call_tool("get_next_item", {"project": "SOS"}))[0].text)
    assert result["item"]["ref"] == second and not result["item"]["has_comments"]
    assert run(mcp_server.get_work_queue("SOS"))["waiting_for_human"] == [
        {"ref": first, "reason": "question"}
    ]
