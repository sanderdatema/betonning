"""Standalone guardrails retain review and search without entering task workflows."""

import pytest

from betonning import decompose, hindsight_tickets, triage_commands, triage_worker
from betonning.api.stream import _enrich_item
from betonning.repo import (
    comments,
    execution,
    guardrails,
    inbox,
    items,
    milestones,
    overview,
    projects,
    relations,
    states,
    users,
    work_queue,
)


def test_rules_do_not_change_board_queue_counts_or_execution(conn, seed_cast):
    project = projects.create(conn, key="DEMO", name="Demo")
    project_id = project["id"]
    reviewer = users.get(conn, seed_cast["person"]["id"])
    worker = users.get(conn, seed_cast["claude"]["id"])
    todo = states.get_by_name(conn, project_id, "todo")
    milestone = milestones.create(conn, project_id=project_id, name="Release")
    task = items.create(
        conn,
        project_id=project_id,
        title="Publish the release",
        state_id=todo["id"],
        assignee_id=worker["id"],
        milestone_id=milestone["id"],
    )
    rule = guardrails.create_rule(
        conn, project_id=project_id, title="Release review checklist", actor_id=reviewer["id"]
    )
    # Discard task workflow data even when old or imported data has these links.
    items.update(conn, rule["id"], {
        "assignee_id": worker["id"], "milestone_id": milestone["id"], "parent_id": task["id"],
    })
    for relation in ("blocks", "duplicate_of"):
        relations.create(
            conn, item_id=rule["id"] if relation == "blocks" else task["id"],
            related_item_id=task["id"] if relation == "blocks" else rule["id"],
            stored_type=relation,
        )
    guardrails.set_guardrail(
        conn, rule["id"], text="Record the review decision.", review_by="2099-01-01",
        set_by=reviewer["id"],
    )

    for status in ("active", "lifted"):
        assert [row["ref"] for row in items.list_items(conn, project_id)] == ["DEMO-1"]
        assert [row["ref"] for row in items.list_assigned_open(conn, worker["id"])] == ["DEMO-1"]
        assert items.state_counts(conn, project_id) == {"todo": 1}
        assert items.children_counts(conn, task["id"]) == (0, 0)
        assert not items.children(conn, task["id"])
        totals = overview.project_overview(conn)[0]
        assert (totals["open"], totals["blocked"], totals["unassigned"]) == (1, 0, 0)
        assert totals["next_milestone"]["items_total"] == 1
        assert milestones.list_for_project(conn, project_id)[0]["items_total"] == 1
        queue = work_queue.work_queue(conn, project, worker, limit=10, next_only=False)
        assert [row["ref"] for row in queue["ready"]] == ["DEMO-1"]
        assert queue["blocked_count"] == queue["unavailable_count"] == 0
        next_item = work_queue.work_queue(conn, project, worker, limit=10, next_only=True)["item"]
        assert next_item["ref"] == "DEMO-1"

        for query in ("DEMO-2", "Release review checklist"):
            hit = items.search(conn, query)[0]
            assert hit["ref"] == "DEMO-2" and hit["item_type"] == "guardrail"
        assert items.serialize(conn, items.get_by_ref(conn, "DEMO-2"))["guardrail_status"] == status
        if status == "active":
            guardrails.lift(conn, rule["id"])

    binding, _ = execution.configure(
        conn, worker, enabled=True, profile="fixture", capabilities=[], actor_id=reviewer["id"]
    )
    assert binding["enabled"]
    assert execution.observe_item(conn, rule["id"]) is None
    requests = execution.poll(conn, project_id, worker["id"])["requests"]
    assert [(row["ref"], row["status"]) for row in requests] == [("DEMO-1", "pending")]
    assert execution.latest(conn, rule["id"]) is None


def test_rule_review_and_discussion_stay_out_of_automated_work(conn, seed_cast, monkeypatch):
    project_id = projects.create(conn, key="DEMO", name="Demo")["id"]
    projects.set_triage_enabled(conn, project_id, True)
    projects.set_wiki_compile_enabled(conn, project_id, True)
    person = users.get(conn, seed_cast["person"]["id"])
    triage_id = seed_cast["triage"]["id"]
    task = items.create(conn, project_id=project_id, title="Write the release notes")
    rule = guardrails.create_rule(
        conn, project_id=project_id, title="Review guidance", actor_id=person["id"]
    )
    guardrails.set_guardrail(
        conn, rule["id"], text="Record the review decision.", review_by="2000-01-01",
        set_by=person["id"],
    )
    assert triage_worker.find_guardrails_due_review(conn, triage_user_id=triage_id, limit=10) == [rule["id"]]
    triage_worker.ask_guardrail_review_once(conn, rule["id"], triage_user_id=triage_id)
    question, = comments.open_questions_for_item(conn, rule["id"])
    assert "@person" in question["body_md"]
    assert items.get_required(conn, rule["id"])["assignee_id"] is None
    assert any(entry["ref"] == "DEMO-2" for entry in inbox.list_for_user(conn, person)["items"])
    comments.mark_answered(
        conn, question["id"], answered_by=person["id"], answer_text="@triage Review complete."
    )
    reply = comments.create(
        conn, item_id=rule["id"], author_id=person["id"], body_md="@triage Thanks for the reminder."
    )
    selector_args = {"triage_user_id": triage_id, "debounce_seconds": 0, "limit": 10}
    assert triage_worker.find_untriaged(conn, debounce_seconds=0, limit=10) == [task["id"]]
    assert not triage_worker.find_unevaluated_comments(conn, **selector_args)
    assert not triage_worker.find_answered_questions(conn, **selector_args)
    triage_worker.evaluate_comment_once(conn, reply["id"], None, triage_user_id=triage_id)
    triage_worker.evaluate_answer_once(conn, question["id"], None, triage_user_id=triage_id)
    triage_worker.triage_once(conn, rule["id"], None, None, triage_user_id=triage_id)
    assert comments.get(conn, reply["id"])["evaluated_at"] is None
    assert items.get_required(conn, rule["id"])["triaged_at"] is None
    assert projects.backfill_untriage(conn, project_id) == 1

    assert triage_commands.resolve_targets(conn, project_id, {"filter": {}}) == [task]
    with pytest.raises(ValueError):
        triage_commands.resolve_targets(conn, project_id, {"refs": ["DEMO-2"]})
    proposal = decompose.DecomposeResult(
        should_decompose=True, subtasks=[decompose.DecomposeSubtask(title="Child")]
    )
    assert decompose.apply_decompose(conn, rule, proposal, person["id"]) == []

    data = {}
    _enrich_item(conn, data, rule["id"], person["id"])
    assert data == {"ref": "DEMO-2", "project": "DEMO", "item_type": "guardrail"}
    monkeypatch.setenv("HEGEMONE_WIKI_COMPILE_ENABLED", "1")
    conn.execute("INSERT INTO hindsight_ticket_feed VALUES(1)")
    assert projects.backfill_uncompiled(conn, project_id) == 0
    assert hindsight_tickets.context_source(conn, project_id, f"ticket-{rule['id']}") is None


def test_rule_cannot_be_a_parent_or_blocker(client, auth, project):
    url = f"/api/v1/projects/{project}"
    rule = client.post(url + "/guardrails", headers=auth, json={
        "title": "Quality", "guardrail_md": "Always verify the input."
    }).json()["ref"]
    assert client.post(url + "/items", headers=auth, json={"parent": rule, "title": "Task"}).status_code == 409
    task = client.post(url + "/items", headers=auth, json={"title": "Task"}).json()["ref"]
    assert client.post(f"/api/v1/items/{task}/relations", headers=auth,
                       json={"type": "blocked_by", "target": rule}).status_code == 409
