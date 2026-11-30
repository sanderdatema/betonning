"""Agent progress stays visible without requesting another agent response."""

import asyncio

import httpx
import pytest

from betonning import webhooks
from betonning.repo import users


@pytest.fixture
def conversation(client, auth, conn, project):
    _, key = users.create(conn, handle="reporter", display_name="Reporter", kind="agent")
    worker, _ = users.create(conn, handle="worker", display_name="Worker", kind="agent",
                             webhook_url="https://hooks.example.org/worker")
    item = client.post("/api/v1/projects/SOS/items", headers=auth, json={
        "title": "Synthetic source review", "state": "todo", "assignee": "worker",
    }).json()
    return item["ref"], {"Authorization": f"Bearer {key}"}, users.get(conn, worker["id"])


def instructions(conn, worker, event_type=None):
    event = conn.execute(
        "SELECT * FROM events WHERE (? IS NULL OR type=?) ORDER BY id DESC LIMIT 1",
        (event_type, event_type),
    ).fetchone()
    push = webhooks.build_delivery_payload(conn, event, worker)
    pull = webhooks.build_agent_instructions(conn, event, worker)
    for field in ("expected_action", "instructions", "do", "do_not", "read", "reply"):
        assert push[field] == pull[field]
    return push


@pytest.mark.parametrize("language", ["en", "nl"])
def test_undirected_agent_updates_are_retained_without_a_reply_request(
    client, auth, conn, conversation, monkeypatch, language,
):
    monkeypatch.setenv("HEGEMONE_LANGUAGE", language)
    ref, reporter, worker = conversation
    for incident in ("first-unknown", "second-unknown"):
        response = client.post(f"/api/v1/items/{ref}/comments", headers=reporter, json={
            "body_md": f"Incident {incident}: cause not established; source evidence retained.",
        })
        assert response.status_code == 201
        value = instructions(conn, worker)
        assert value["trigger"]["actor_kind"] == "agent"
        assert value["expected_action"] == "none"
        assert value["reply"] is None
        assert value["read"] == []
        assert "Respond through" not in value["instructions"]
        assert "Reageren doe je via" not in value["instructions"]
        event_id = value["event"]["id"]
        assert conn.execute("SELECT COUNT(*) FROM webhook_deliveries WHERE event_id=? AND user_id=?",
                            (event_id, worker["id"])).fetchone()[0] == 0
    detail = client.get(f"/api/v1/items/{ref}", headers=auth).json()
    assert len(detail["comments"]) == 2
    assert detail["locked_at"] is None


@pytest.mark.parametrize("human,directed", [(True, False), (False, True)])
def test_human_requests_and_explicit_agent_evidence_remain_actionable(
    client, auth, conn, conversation, human, directed,
):
    ref, reporter, worker = conversation
    body = "New source evidence changes the diagnosis."
    if directed:
        body += " @worker Please inspect the changed source."
    response = client.post(f"/api/v1/items/{ref}/comments", headers=auth if human else reporter,
                           json={"body_md": body})
    assert response.status_code == 201
    value = instructions(conn, worker)
    assert value["expected_action"] == "respond"
    assert value["reply"]["ref"] == ref
    assert conn.execute("SELECT COUNT(*) FROM webhook_deliveries WHERE event_id=? AND user_id=?",
                        (value["event"]["id"], worker["id"])).fetchone()[0] == 1


def test_agent_comment_edit_without_a_mention_is_informational(client, conn, conversation):
    ref, reporter, worker = conversation
    comment = client.post(f"/api/v1/items/{ref}/comments", headers=reporter,
                          json={"body_md": "Existing source summary."}).json()
    response = client.patch(f"/api/v1/items/{ref}/comments/{comment['id']}", headers=reporter,
                            json={"body_md": "Updated source summary."})
    assert response.status_code == 200
    assert instructions(conn, worker)["expected_action"] == "none"


def test_agent_assignment_still_requests_work_and_lock_still_stops_it(
    client, auth, conn, conversation,
):
    ref, reporter, worker = conversation
    client.patch(f"/api/v1/items/{ref}", headers=auth, json={"assignee": "person"})
    response = client.patch(f"/api/v1/items/{ref}", headers=reporter, json={"assignee": "worker"})
    assert response.status_code == 200
    assert instructions(conn, worker)["expected_action"] == "pick_up"
    response = client.post(f"/api/v1/items/{ref}/lock", headers=auth)
    assert response.status_code == 200
    value = instructions(conn, worker)
    assert value["expected_action"] == "stand_down"
    assert value["reply"] is None
    response = client.post(f"/api/v1/items/{ref}/comments", headers=reporter,
                           json={"body_md": "@worker Do not bypass the stop."})
    assert response.status_code == 409


def test_non_actionable_updates_never_advertise_a_reply(client, auth, conn, conversation):
    ref, _, worker = conversation
    client.patch(f"/api/v1/items/{ref}", headers=auth, json={"priority": "high"})
    value = instructions(conn, worker)
    assert value["expected_action"] == "none"
    assert value["reply"] is None


def test_human_answers_still_reach_the_asking_agent(client, auth, conn, conversation):
    ref, reporter, _ = conversation
    asking = users.get_by_handle(conn, "reporter")
    question = client.post(f"/api/v1/items/{ref}/comments", headers=reporter, json={
        "kind": "question", "body_md": "@person Which source should be reviewed?",
    })
    assert question.status_code == 201
    response = client.post(f"/api/v1/comments/{question.json()['id']}/answer", headers=auth,
                           json={"text": "Review the new source."})
    assert response.status_code == 200
    value = instructions(conn, asking, "question.answered")
    assert value["event"]["type"] == "question.answered"
    assert value["expected_action"] == "answered"
    assert value["reply"]["ref"] == ref


def test_explicit_all_event_subscribers_and_humans_keep_delivery(
    client, conn, conversation, monkeypatch,
):
    monkeypatch.setenv("BETONNING_TRIGGER_DELAY", "0")
    ref, reporter, worker = conversation
    subscriber, _ = users.create(conn, handle="observer", display_name="Observer", kind="agent",
                                  webhook_url="https://hooks.example.org/observer", subscribe_all=True)
    human, _ = users.create(conn, handle="reader", display_name="Reader", kind="human",
                            webhook_url="https://hooks.example.org/reader", subscribe_all=True)
    conn.execute("DELETE FROM webhook_deliveries")
    response = client.post(f"/api/v1/items/{ref}/comments", headers=reporter,
                           json={"body_md": "An informational source update."})
    assert response.status_code == 201
    observer = users.get(conn, subscriber["id"])
    assert instructions(conn, observer)["expected_action"] == "none"
    queued = conn.execute("SELECT * FROM webhook_deliveries").fetchall()
    assert {row["user_id"] for row in queued} == {subscriber["id"], human["id"]}

    # A delivery queued before this policy was installed is stopped at dispatch.
    event_id = conn.execute("SELECT MAX(id) FROM events").fetchone()[0]
    conn.execute("INSERT INTO webhook_deliveries(event_id,user_id,channel) VALUES (?,?,'webhook')",
                 (event_id, worker["id"]))
    sent = []

    async def send(_conn, _client, delivery):
        sent.append(delivery["user_id"])
        return None

    monkeypatch.setattr(webhooks, "_send_webhook", send)

    async def dispatch():
        async with httpx.AsyncClient() as http:
            await webhooks.deliver_pending(conn, http)

    asyncio.run(dispatch())
    assert set(sent) == {subscriber["id"], human["id"]}
    assert conn.execute("SELECT status FROM webhook_deliveries WHERE user_id=?", (worker["id"],)).fetchone()[0] == "cancelled"


def test_agent_must_review_thread_before_followup_while_question_pending(client, auth, conversation):
    ref, reporter, _ = conversation
    path = f"/api/v1/items/{ref}/comments"
    question = client.post(path, headers=reporter, json={"kind": "question", "body_md": "@person Check locally?"})
    assert question.status_code == 201
    previous = client.post(path, headers=reporter, json={"body_md": "No local tools."}).json()
    update = {"body_md": "Next run, same blocker."}
    for extra in ({}, {"reviewed_comment_id": question.json()["id"]}):
        blocked = client.post(path, headers=reporter, json={**update, **extra})
        assert blocked.status_code == 409
        assert "Check locally?" in blocked.json()["detail"]
        assert "No local tools." in blocked.json()["detail"]
    assert len(client.get(f"/api/v1/items/{ref}", headers=auth).json()["comments"]) == 2
    assert client.post(path, headers=reporter, json={"body_md": "Recovery verified.",
                       "reviewed_comment_id": previous["id"]}).status_code == 201


def test_another_authors_question_does_not_reset_comment_review(client, auth, conn, conversation):
    ref, reporter, _ = conversation
    path = f"/api/v1/items/{ref}/comments"
    first = client.post(path, headers=reporter, json={"body_md": "Cannot inspect the source here."})
    _, key = users.create(conn, handle="investigator", display_name="Investigator", kind="agent")
    question = client.post(path, headers={"Authorization": f"Bearer {key}"},
                           json={"kind": "question", "body_md": "@person Can you provide the source?"})
    assert first.status_code == question.status_code == 201
    for extra in ({}, {"reviewed_comment_id": first.json()["id"]}):
        retry = client.post(path, headers=reporter, json={"body_md": "New run, still blocked.", **extra})
        assert retry.status_code == 409
        assert "Cannot inspect the source" in retry.json()["detail"]
    assert len(client.get(f"/api/v1/items/{ref}", headers=auth).json()["comments"]) == 2
    assert client.post(path, headers=reporter, json={"body_md": "Source inspected; recovery confirmed.",
                       "reviewed_comment_id": question.json()["id"]}).status_code == 201
