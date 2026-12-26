from uuid import uuid4

import pytest

from betonning.api.feedback import Feedback
from betonning.repo import comments, feedback, items, labels, users


@pytest.fixture
def intake(conn, project, monkeypatch):
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", project)
    actor, _ = users.create(conn, handle="reporter", display_name="Reporter")
    return users.get(conn, actor["id"])


def report(**changes):
    return Feedback(**({
        "category": "usability",
        "title": "Missing filter in task queue",
        "description": "There is no way to narrow the queue to one label.",
        "session_id": uuid4(),
    } | changes))


def test_peer_list_uses_only_tagged_inbox_findings(conn, intake, client, auth, monkeypatch):
    first = feedback.submit(conn, intake, report())
    second = feedback.submit_peer_feedback(conn, report(
        title="Unreadable activity timestamps", description="The timestamp text is too small to read.",
    ))
    untagged = feedback.submit_peer_feedback(conn, report(
        title="Keyboard focus disappears", description="Closing the dialog loses keyboard focus.",
    ))
    hidden = items.get_by_ref(conn, untagged["ref"])
    tag = labels.get_by_name(conn, hidden["project_id"], "agent-feedback")
    labels.remove_from_item(conn, hidden["id"], tag["id"])
    client.post("/api/v1/projects/SOS/items", headers=auth, json={
        "title": "Manually tagged private task", "labels": ["agent-feedback"],
    }).raise_for_status()
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).raise_for_status()
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", "OTHER")
    feedback.submit(conn, intake, report())
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", "SOS")
    item = items.get_by_ref(conn, first["ref"])
    private_description = "A private follow-up observation with details added by the maintainer."
    items.update(conn, item["id"], {"description_md": private_description})

    page = feedback.list_peer_feedback(conn, 1, 0)
    assert page == {"status": "ok", "items": [{
        "ref": second["ref"], "title": "Unreadable activity timestamps",
        "state": "backlog", "reports": 1, "category": "usability",
    }], "next_offset": 1}
    page = feedback.list_peer_feedback(conn, 1, page["next_offset"])
    assert page == {"status": "ok", "items": [{
        "ref": first["ref"], "title": "Missing filter in task queue",
        "state": "backlog", "reports": 1, "category": "usability",
    }], "next_offset": None}
    assert feedback.submit_peer_feedback(conn, report(
        title="Unexpected dashboard refresh", description=private_description,
    ))["status"] == "created"


def test_peer_ignores_regular_tickets_and_preserves_local_mappings(conn, intake, client, auth):
    body = report()
    client.post("/api/v1/projects/SOS/items", headers=auth, json={"title": body.title}).raise_for_status()
    local = feedback.submit(conn, intake, body)
    assert local == {"status": "matched", "ref": "SOS-1", "reports": 1}
    private = items.get_by_ref(conn, local["ref"])
    private_mapping = conn.execute(
        "SELECT * FROM feedback_matches WHERE item_id=?", (private["id"],),
    ).fetchone()

    for candidate in (body, report(title="Missing label filter in task queue")):
        with pytest.raises(feedback.InvalidDecision):
            feedback.submit_peer_feedback(conn, candidate.model_copy(update={
                "existing_ref": local["ref"], "additional_evidence": "Details about the observed behavior.",
            }))
    with pytest.raises(PermissionError):
        feedback.submit_peer_feedback(conn, report(source_refs=[local["ref"]], source_refs_consent=True))
    with pytest.raises(PermissionError):
        feedback.submit_peer_feedback(conn, report(source_project="SOS"))

    external = feedback.submit_peer_feedback(conn, body)
    assert external == {"status": "created", "ref": "SOS-2", "reports": 1}
    assert feedback.submit_peer_feedback(conn, body) == external | {"status": "already_reported"}
    assert feedback.submit(conn, intake, body) == local | {"status": "already_reported"}
    assert conn.execute(
        "SELECT * FROM feedback_matches WHERE item_id=?", (private["id"],),
    ).fetchall() == [private_mapping]
    assert comments.list_for_item(conn, private["id"]) == []

    near = report(title="Missing label filter in task queue")
    assert feedback.submit_peer_feedback(conn, near) == {
        "status": "possible_duplicate", "candidates": [{"ref": external["ref"], "title": body.title}],
    }


def test_peer_confirmation_and_evidence_use_one_non_login_actor(conn, intake):
    finding = feedback.submit(conn, intake, report())
    body = report(
        title="Queue cannot be narrowed",
        description="The available controls do not offer selection by label.",
        existing_ref=finding["ref"], additional_evidence="The same filter is missing on a narrow screen.",
    )
    item_id = items.get_by_ref(conn, finding["ref"])["id"]
    comments.create(conn, item_id=item_id, author_id=intake["id"], body_md=body.additional_evidence)
    result = feedback.submit_peer_feedback(conn, body)
    assert result == {
        "status": "matched", "ref": finding["ref"], "reports": 2, "evidence_saved": True,
    }
    assert feedback.submit_peer_feedback(conn, body) == result | {
        "status": "already_reported", "evidence_saved": False,
    }
    actor = feedback.get_peer_actor(conn)
    assert actor["kind"] == "agent" and actor["is_virtual"] and not actor["active"]
    with pytest.raises(ValueError):
        users.validate_handle(actor["handle"])
    with pytest.raises(users.VirtualUserError):
        users.rotate_api_key(conn, actor["handle"])
    private_note, external_note = comments.list_for_item(conn, item_id)
    assert [private_note["author_id"], external_note["author_id"]] == [intake["id"], actor["id"]]
    assert conn.execute(
        "SELECT source_project_id FROM feedback_reports WHERE agent_id=?", (actor["id"],),
    ).fetchone()["source_project_id"] is None


def test_peer_retries_after_finding_becomes_private(conn, intake):
    body = report()
    first = feedback.submit_peer_feedback(conn, body)
    item = items.get_by_ref(conn, first["ref"])
    tag = labels.get_by_name(conn, item["project_id"], "agent-feedback")
    labels.remove_from_item(conn, item["id"], tag["id"])

    with pytest.raises(feedback.InvalidDecision):
        feedback.submit_peer_feedback(conn, body.model_copy(update={"existing_ref": first["ref"]}))
    second = feedback.submit_peer_feedback(conn, body)
    assert second == {"status": "created", "ref": "SOS-2", "reports": 1}
    assert feedback.submit_peer_feedback(conn, body) == second | {"status": "already_reported"}
    assert feedback.summary(conn, item["id"])["reports"] == 1
    mappings = conn.execute("SELECT item_id FROM feedback_matches ORDER BY item_id").fetchall()
    assert [row["item_id"] for row in mappings] == [item["id"], items.get_by_ref(conn, second["ref"])["id"]]
