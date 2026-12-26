"""Exercise peer feedback through two isolated applications."""

import hashlib
import json
import secrets
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from betonning import db
from betonning.repo import users
from betonning.server import create_app


@pytest.fixture
def peers(tmp_path, monkeypatch):
    from betonning import feedback_peer

    secret = secrets.token_hex(32)
    sender_dir, receiver_dir = tmp_path / "sender", tmp_path / "receiver"
    sender_dir.mkdir()
    receiver_dir.mkdir()
    (sender_dir / "feedback-peer.json").write_text(json.dumps({
        "origin": "https://feedback.example.org", "send_secret": secret,
    }))
    (receiver_dir / "feedback-peer.json").write_text(json.dumps({
        "receive_sha256": hashlib.sha256(secret.encode()).hexdigest(),
    }))
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", "SOS")
    sender_app = create_app(sender_dir / "test.db", enable_dispatcher=False)
    receiver_app = create_app(receiver_dir / "test.db", enable_dispatcher=False)
    with TestClient(receiver_app) as receiver, TestClient(sender_app) as sender:
        def make_user(app, handle, kind):
            conn = db.connect(app.state.db_path)
            try:
                _, key = users.create(conn, handle=handle, display_name=handle, kind=kind)
                return {"Authorization": f"Bearer {key}"}
            finally:
                conn.close()

        sender_human = make_user(sender_app, "sender-human", "human")
        sender_agent = make_user(sender_app, "sender-agent", "agent")
        receiver_human = make_user(receiver_app, "receiver-human", "human")
        for client, headers, key in ((sender, sender_human, "DEMO"),
                                     (receiver, receiver_human, "SOS")):
            client.post("/api/v1/projects", headers=headers,
                        json={"key": key, "name": "Fixture"}).raise_for_status()
        sent = []

        def exchange(peer, method, *, params=None, payload=None):
            sent.append((method, params, payload))
            response = receiver.request(method, "/api/v1/feedback/peer", params=params,
                                        json=payload, headers={"Authorization": f"Bearer {secret}"})
            response.raise_for_status()
            return response.json()

        monkeypatch.setattr(feedback_peer, "exchange", exchange)
        yield sender, receiver, sender_agent, sender_human, receiver_human, secret, sent


def test_peer_feedback_relay_and_isolation(peers):
    sender, receiver, agent, human, receiver_human, secret, sent = peers
    sender.post("/api/v1/projects/DEMO/items", headers=human,
                json={"title": "Private source task"}).raise_for_status()
    receiver.post("/api/v1/projects/SOS/items", headers=receiver_human,
                  json={"title": "Unrelated private task"}).raise_for_status()
    body = {
        "category": "usability", "title": "Missing filter in task queue",
        "description": "There is no way to narrow the queue to one label.",
        "session_id": str(uuid4()), "source_project": "DEMO",
        "source_refs": ["DEMO-1"], "source_refs_consent": True,
    }
    created = sender.post("/api/v1/feedback", headers=agent, json=body)
    created.raise_for_status()
    assert created.json()["status"] == "created"
    ref = created.json()["ref"]
    assert sender.post("/api/v1/feedback", headers=agent, json=body).json()["status"] == "already_reported"
    evidence = "The same filter is missing on a narrow screen."
    match = {**body, "session_id": str(uuid4()), "existing_ref": ref,
             "additional_evidence": evidence}
    result = sender.post("/api/v1/feedback", headers=agent, json=match)
    result.raise_for_status()
    assert result.json()["status"] == "matched"
    assert result.json()["evidence_saved"] is True
    listing = sender.get("/api/v1/feedback", headers=agent)
    listing.raise_for_status()
    assert listing.json()["mode"] == "central"
    assert [item["ref"] for item in listing.json()["items"]] == [ref]
    assert "Unrelated private task" not in listing.text
    for method, _, payload in sent:
        if method == "POST":
            assert not {"source_project", "source_refs", "source_refs_consent"} & payload.keys()
            assert payload["session_id"] not in {body["session_id"], match["session_id"]}
    item = receiver.get(f"/api/v1/items/{ref}", headers=receiver_human).json()
    assert [comment["body_md"] for comment in item["comments"]] == [evidence]
    assert len(sender.get("/api/v1/projects/DEMO/items", headers=human).json()) == 1
    assert sender.post("/api/v1/feedback", headers=human, json=body).status_code == 403

    peer_headers = {"Authorization": f"Bearer {secret}"}
    clean_body = {key: value for key, value in body.items()
                  if key not in {"source_project", "source_refs", "source_refs_consent"}}
    for key, value in (("source_project", "DEMO"), ("source_refs", ["DEMO-1"]),
                       ("source_refs_consent", True)):
        assert receiver.post("/api/v1/feedback/peer", headers=peer_headers,
                             json={**clean_body, key: value}).status_code == 422
    assert receiver.get("/api/v1/feedback/peer", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert receiver.post("/api/v1/feedback/peer", headers={"Authorization": "Bearer invalid"},
                         json=clean_body).status_code == 401
    assert receiver.get("/api/v1/feedback", headers=peer_headers).status_code == 401
    assert receiver.post("/api/v1/feedback", headers=peer_headers, json=clean_body).status_code == 401
    assert receiver.get("/api/v1/projects/SOS/items", headers=peer_headers).status_code == 401
