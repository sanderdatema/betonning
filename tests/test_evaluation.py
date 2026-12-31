"""Ticket evaluation decisions, scope and conversion retries."""

import pytest

from betonning.repo import attachments, evaluation, items, relations, users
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


def test_existing_proposal_is_only_linked_after_review(client, conn, auth, worker, project, ticket):
    _, agent = worker
    target_ref = _create(client, auth, project, title="Existing follow-up", state="todo").json()["ref"]
    proposal = {"kind": "existing", "ref": target_ref.lower()}
    finding = _record(client, agent, ticket, "bug", followup_proposal=proposal, request_id="existing")
    assert finding["followup_proposal"] == {
        "kind": "existing", "ref": target_ref, "title": "Existing follow-up", "state": "todo",
    }
    assert _record(client, agent, ticket, "bug", followup_proposal=proposal, request_id="existing") == finding
    assert client.get(ticket, headers=auth).json()["relations"]["relates_to"] == []
    assert _decide(client, agent, ticket, finding, "linked", reason="Covered.").status_code == 403
    assert _decide(client, auth, ticket, finding, "converted", reason="Covered.").status_code == 422
    assert _decide(client, auth, ticket, finding, "open", reason="Confirm next week.").status_code == 200
    assert client.get(ticket, headers=auth).json()["relations"]["relates_to"] == []
    linked = _decide(client, auth, ticket, finding, "linked", reason="Covered.")
    assert linked.status_code == 200
    assert linked.json()["followup_ref"] == target_ref
    assert linked.json()["followup_title"] == "Existing follow-up"
    assert linked.json()["followup_state"] == "todo"
    assert _decide(client, auth, ticket, finding, "linked", reason="Covered.").json() == linked.json()
    assert client.get(ticket, headers=auth).json()["relations"]["relates_to"] == [target_ref]
    assert items.get_by_ref(conn, f"{project}-{int(target_ref.rsplit('-', 1)[1]) + 1}") is None


def test_draft_proposal_creates_one_backlog_ticket_with_the_saved_plan(client, auth, worker, ticket):
    _, agent = worker
    draft = {
        "kind": "draft", "title": "Rework the tab order",
        "description_md": "Check keyboard navigation.", "plan_md": "1. Align focus with the visual order.",
    }
    abandoned = _record(client, agent, ticket, "preference", followup_proposal=draft)
    assert _decide(client, auth, ticket, abandoned, "rejected", reason="Retain existing behavior.").status_code == 200
    assert client.get(ticket, headers=auth).json()["relations"]["relates_to"] == []
    finding = _record(client, agent, ticket, "bug", followup_proposal=draft)
    before = client.get(f"{ticket}/evaluations", headers=agent).json()["items"][0]
    assert before["followup_proposal"] == draft
    assert before["followup_ref"] is None
    approved = _decide(client, auth, ticket, finding, "converted", reason="Implement separately.")
    assert approved.status_code == 200
    retry = _decide(client, auth, ticket, finding, "converted", reason="Implement separately.")
    assert retry.json() == approved.json()
    followup_ref = approved.json()["followup_ref"]
    assert client.get(ticket, headers=auth).json()["relations"]["relates_to"] == [followup_ref]
    followup = client.get(f"/api/v1/items/{followup_ref}", headers=auth).json()
    assert (followup["title"], followup["description_md"], followup["state"]) == (
        draft["title"], draft["description_md"], "backlog",
    )
    assert client.get(f"/api/v1/items/{followup_ref}/plan", headers=auth).json()["plan_md"] == draft["plan_md"]


def test_existing_proposal_enforces_target_scope_and_validity(client, conn, auth, worker, project, ticket):
    actor, agent = worker
    users.admin_update(conn, actor["id"], {"api_key_projects": [project]})
    assert client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).status_code == 201
    target_ref = _create(client, auth, "OTHER", title="Restricted task").json()["ref"]

    def proposal(ref):
        return {"category": "bug", "title": "Finding", "followup_proposal": {"kind": "existing", "ref": ref}}

    endpoint = f"{ticket}/evaluations"
    assert client.post(endpoint, headers=agent, json=proposal(target_ref)).status_code == 403
    assert client.post(endpoint, headers=agent, json=proposal(f"{project}-9999")).status_code == 422
    assert client.post(endpoint, headers=agent, json=proposal(ticket.rsplit("/", 1)[-1])).status_code == 422
    finding = client.post(endpoint, headers=auth, json=proposal(target_ref)).json()
    assert client.get(endpoint, headers=agent).json()["items"][0]["followup_proposal"] == {
        "kind": "existing", "ref": None, "title": None, "state": None,
    }
    reviewer, key = users.create(conn, handle="scoped", display_name="Scoped reviewer", kind="human")
    users.admin_update(conn, reviewer["id"], {"api_key_projects": [project]})
    assert _decide(client, {"Authorization": f"Bearer {key}"}, ticket, finding, "linked", reason="Link.").status_code == 403


def test_evidence_keeps_attachment_identity_and_order(client, conn, auth, worker, project, ticket):
    _, agent = worker
    item = items.get_by_ref(conn, ticket.rsplit("/", 1)[-1])
    other_ref = _create(client, auth, project, title="Different ticket").json()["ref"]
    other_item = items.get_by_ref(conn, other_ref)

    def attachment(owner, sha):
        return attachments.create(
            conn, project_id=owner["project_id"], item_id=owner["id"],
            filename="navigation.png", content_type="image/png", size=10, sha256=sha * 64, created_by=None,
        )

    first = attachment(item, "a")
    second = attachment(item, "b")
    evidence_ids = [second["id"], first["id"]]
    remote = attachment(other_item, "c")
    details = {"evidence_attachment_ids": evidence_ids, "request_id": "with-images"}
    finding = _record(client, agent, ticket, "bug", **details)
    assert finding["evidence_attachment_ids"] == evidence_ids
    assert [row["id"] for row in finding["evidence_attachments"]] == evidence_ids
    assert [row["sha256"] for row in finding["evidence_attachments"]] == [second["sha256"], first["sha256"]]
    for invalid in ([remote["id"]], [first["id"], first["id"]], [True]):
        response = client.post(f"{ticket}/evaluations", headers=agent, json={
            "category": "bug", "title": "With invalid evidence", "evidence_attachment_ids": invalid,
        })
        assert response.status_code == 422
    conn.execute("DELETE FROM attachments WHERE id IN (?, ?)", (remote["id"], second["id"]))
    assert attachment(item, "d")["id"] == second["id"]
    reread = client.get(f"{ticket}/evaluations", headers=auth).json()["items"][0]
    assert reread["evidence_attachment_ids"] == evidence_ids
    assert [row["sha256"] for row in reread["evidence_attachments"]] == [first["sha256"]]
    assert _record(client, agent, ticket, "bug", **details) == reread
