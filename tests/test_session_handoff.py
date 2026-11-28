"""Session handoff is a clipboard acknowledgment, not an agent wakeup."""
from betonning.repo import users as users_repo
from conftest import _create


def test_handoff_returns_assignment_without_webhook(client, auth, conn, project):
    _create(client, auth, project)
    _, key = users_repo.create(conn, handle="worker", display_name="Worker", kind="agent", webhook_url="http://example.invalid/hook", webhook_secret="test")
    conn.commit()
    agent = {"Authorization": f"Bearer {key}"}
    assert client.patch("/api/v1/items/SOS-1", json={"assignee": "worker"}, headers=auth).status_code == 200
    payload = {"body_md": "@person Please continue in another session.", "kind": "question", "session_handoff": {"reason": "Capability unavailable", "target": "Worker session", "prompt": "Read the item and rules; check permissions."}}
    missing = client.post("/api/v1/items/SOS-1/comments", headers=agent,
                          json={**payload, "body_md": "Please continue in another session."})
    assert missing.status_code == 422
    assert "request_session_handoff" in missing.json()["detail"]
    assert "question_md" in missing.json()["detail"]
    created = client.post("/api/v1/items/SOS-1/comments", json=payload, headers=agent)
    assert created.status_code == 201, created.text
    q = created.json()
    assert q["session_handoff"] == payload["session_handoff"]
    assert client.get("/api/v1/questions", headers=auth).json()[0]["session_handoff"] == payload["session_handoff"]
    assert client.post(f"/api/v1/comments/{q['id']}/answer", json={"text": "done"}, headers=auth).status_code == 409
    assert client.post(f"/api/v1/comments/{q['id']}/handoff-copied", headers=agent).status_code == 403
    before = conn.execute("SELECT count(*) FROM webhook_deliveries").fetchone()[0]
    acknowledged = client.post(f"/api/v1/comments/{q['id']}/handoff-copied", headers=auth)
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["answered_at"] is not None
    assert client.get("/api/v1/questions", headers=auth).json() == []
    assert client.get("/api/v1/items/SOS-1", headers=auth).json()["assignee"] == "worker"
    assert conn.execute("SELECT count(*) FROM webhook_deliveries").fetchone()[0] == before
    assert client.post(f"/api/v1/comments/{q['id']}/handoff-copied", headers=auth).status_code == 200
    assert conn.execute("SELECT count(*) FROM webhook_deliveries").fetchone()[0] == before


def test_handoff_and_other_open_questions_do_not_overlap(client, auth, conn, project):
    _create(client, auth, project)
    _, key = users_repo.create(conn, handle="worker", display_name="Worker", kind="agent")
    conn.commit()
    agent = {"Authorization": f"Bearer {key}"}
    handoff = {"body_md": "@person Please copy the prompt.", "kind": "question", "session_handoff": {"reason": "Capability", "target": "Session", "prompt": "Read context."}}
    ordinary = {"body_md": "@person What next?", "kind": "question"}
    assert client.post("/api/v1/items/SOS-1/comments", json=ordinary, headers=agent).status_code == 201
    assert client.post("/api/v1/items/SOS-1/comments", json=handoff, headers=agent).status_code == 409
    question_id = client.get("/api/v1/questions", headers=auth).json()[0]["id"]
    assert client.post(f"/api/v1/comments/{question_id}/answer", json={"text": "Ready"}, headers=auth).status_code == 200
    assert client.post("/api/v1/items/SOS-1/comments", json=handoff, headers=agent).status_code == 201
    assert client.post("/api/v1/items/SOS-1/comments", json=ordinary, headers=agent).status_code == 409
