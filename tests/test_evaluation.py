"""Ticket evaluation decisions, scope and conversion retries."""

import pytest

from betonning.repo import evaluation, items, relations, users
from conftest import _create


@pytest.fixture
def worker(conn):
    actor, key = users.create(conn, handle="worker", display_name="Worker", kind="agent")
    return actor, {"Authorization": f"Bearer {key}"}


@pytest.fixture
def ticket(client, auth, project):
    response = _create(client, auth, project, title="Update navigation", state="in-progress")
    assert response.status_code == 201
    return f"/api/v1/items/{response.json()['ref']}"


def _record(client, headers, ticket, category, **details):
    result = client.post(
        f"{ticket}/evaluations", headers=headers,
        json={"category": category, "title": f"Finding about {category}", **details},
    )
    assert result.status_code == 201
    return result.json()


def _decide(client, headers, ticket, finding, decision, **details):
    return client.post(
        f"{ticket}/evaluations/{finding['id']}/decision", headers=headers,
        json={"decision": decision, **details},
    )


def test_five_findings_keep_two_open_without_changing_parent_state(client, auth, worker, project, ticket):
    _, agent = worker
    bug = _record(client, agent, ticket, "bug", notes_md="Navigation wraps unexpectedly.")
    suspicion = _record(client, agent, ticket, "suspicion")
    improvement = _record(client, agent, ticket, "improvement")
    design = _record(client, agent, ticket, "design_question")
    performance = _record(
        client, agent, ticket, "performance", evidence_md="Profile sample: 20 ms.", origin="profile",
    )
    target_ref = _create(client, auth, project, title="Existing design task").json()["ref"]

    kept = _decide(client, auth, ticket, bug, "open", reason="Waiting for reproduction.")
    assert kept.json()["decisions"][0]["decision"] == "open"
    assert kept.json()["decisions"][0]["decided_by"] == "person"
    assert _decide(client, auth, ticket, improvement, "rejected").status_code == 422
    rejected = _decide(client, auth, ticket, improvement, "rejected", reason="Out of scope.")
    assert rejected.json()["decisions"][0]["reason"] == "Out of scope."
    linked = _decide(client, auth, ticket, design, "linked", reason="Already covered.", followup_ref=target_ref)
    assert linked.json()["followup_ref"] == target_ref
    converted = _decide(client, auth, ticket, performance, "converted", reason="Investigate separately.")
    followup_ref = converted.json()["followup_ref"]
    followup = client.get(f"/api/v1/items/{followup_ref}", headers=auth).json()
    assert (followup["state"], followup["assignee"]) == ("backlog", None)
    assert "execution" not in followup
    assert performance["ref"] in followup["description_md"]
    assert performance["evidence_md"] in followup["description_md"]
    assert ticket.rsplit("/", 1)[-1] in followup["relations"]["relates_to"]

    all_findings = client.get(f"{ticket}/evaluations", headers=agent).json()["items"]
    assert [row["status"] for row in all_findings] == ["converted", "linked", "rejected", "open", "open"]
    open_findings = client.get(f"{ticket}/evaluations?status=open", headers=agent).json()["items"]
    assert [row["ref"] for row in open_findings] == [suspicion["ref"], bug["ref"]]
    assert open_findings[0]["decisions"] == []
    assert open_findings[1]["created_by"] == "worker"
    assert client.get(ticket, headers=auth).json()["state"] == "in-progress"


def test_retries_do_not_repeat_writes_or_reopen_findings(client, auth, worker, ticket):
    _, agent = worker
    finding = _record(client, agent, ticket, "bug", request_id="sample-id")
    assert _record(client, agent, ticket, "bug", request_id="sample-id") == finding
    changed = client.post(
        f"{ticket}/evaluations", headers=agent,
        json={"category": "bug", "title": "Changed observation", "request_id": "sample-id"},
    )
    assert changed.status_code == 409
    reason = "The follow-up needs a separate review."
    first = _decide(client, auth, ticket, finding, "converted", reason=reason)
    retry = _decide(client, auth, ticket, finding, "converted", reason=reason)
    assert first.status_code == retry.status_code == 200
    assert retry.json() == first.json()
    assert len(retry.json()["decisions"]) == 1
    conflict = _decide(client, auth, ticket, finding, "open", reason="Changed my mind.")
    assert conflict.status_code == 409
    assert client.get(ticket, headers=auth).json()["relations"]["relates_to"] == [first.json()["followup_ref"]]


def test_human_decisions_and_cross_project_link_scope(client, conn, auth, worker, ticket, project):
    _, agent = worker
    finding = _record(client, agent, ticket, "limitation")
    assert _decide(client, agent, ticket, finding, "converted", reason="A follow-up.").status_code == 403
    caller, key = users.create(conn, handle="reviewer", display_name="Reviewer", kind="human")
    scoped = {"Authorization": f"Bearer {key}"}
    users.admin_update(conn, caller["id"], {"api_key_projects": [project]})
    response = client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"})
    assert response.status_code == 201
    target_ref = _create(client, auth, "OTHER", title="Restricted task").json()["ref"]
    details = {"reason": f"Context on {target_ref}.", "followup_ref": target_ref}
    assert _decide(client, scoped, ticket, finding, "linked", **details).status_code == 403
    assert _decide(client, auth, ticket, finding, "linked", **details).status_code == 200
    visible = client.get(f"{ticket}/evaluations", headers=scoped).json()["items"][0]
    assert visible["status"] == "linked"
    assert visible["followup_ref"] is None
    assert visible["decisions"][0]["reason"] is None
    assert target_ref not in client.get(f"{ticket}/evaluations", headers=scoped).text
    assert client.get(f"/api/v1/items/{target_ref}/evaluations", headers=scoped).status_code == 403


def test_locked_ticket_blocks_agent_findings_but_accepts_human_review(client, auth, worker, ticket):
    _, agent = worker
    finding = _record(client, agent, ticket, "preference")
    assert client.post(f"{ticket}/lock", headers=auth).status_code == 200
    blocked = client.post(
        f"{ticket}/evaluations", headers=agent, json={"category": "bug", "title": "Another observation"},
    )
    assert blocked.status_code == 409
    reviewed = _decide(client, auth, ticket, finding, "rejected", reason="Leave the interaction as is.")
    assert reviewed.status_code == 200


def test_conversion_rolls_back_if_link_cannot_be_saved(client, conn, auth, ticket, monkeypatch):
    finding = _record(client, auth, ticket, "bug")
    original = relations.create

    def failed_relation(*args, **kwargs):
        raise RuntimeError("link write failed")

    monkeypatch.setattr(relations, "create", failed_relation)
    ref = ticket.rsplit("/", 1)[-1]
    reviewer = users.get_by_handle(conn, "person")
    source = items.get_by_ref(conn, ref)
    with pytest.raises(RuntimeError, match="link write failed"):
        evaluation.decide(conn, ref, finding["id"], reviewer, decision="converted", reason="Follow up.", followup_ref=None)
    assert evaluation.outstanding(conn, source["id"]) == {"count": 1, "refs": [finding["ref"]]}
    assert items.get_by_ref(conn, f"{ref.rsplit('-', 1)[0]}-{source['seq'] + 1}") is None

    monkeypatch.setattr(relations, "create", original)
    retry = _decide(client, auth, ticket, finding, "converted", reason="Follow up.")
    assert retry.status_code == 200
    assert retry.json()["status"] == "converted"
