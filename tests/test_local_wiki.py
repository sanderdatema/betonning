"""Acceptance checks for local knowledge and revision integrity."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from betonning.repo import events

WIKI = "/api/v1/wiki"
@pytest.mark.parametrize("body", ["", " \r\n\t ", "\nCafé 東京 ☕\t "])
def test_local_bytes_and_revision_restore(client, auth, conn, body):
    path = f"{WIKI}/sample"
    response = client.post(WIKI, headers=auth, json={"slug": "sample", "title": "Sample", "body_md": body})
    assert response.status_code == 201
    page = response.json()
    assert page["body_md"] == client.get(path, headers=auth).json()["body_md"] == body
    assert client.get(WIKI, headers=auth).json() == [page]
    initial, = client.get(f"{path}/revisions", headers=auth).json()
    assert initial["author"] == "person"
    assert client.patch(path, headers=auth, json={"body_md": "replacement"}).status_code == 200
    assert client.post(f"{path}/revisions/{initial['id']}/restore", headers=auth).json()["body_md"] == body
    revisions = client.get(f"{path}/revisions", headers=auth).json()
    assert len(revisions) == 3
    diff = client.get(f"{path}/revisions/{revisions[0]['id']}", headers=auth).json()
    assert diff["revision"]["body_md"] == body
    assert diff["previous"]["body_md"] == "replacement"
    assert client.delete(path, headers=auth).status_code == 204
    assert client.get(path, headers=auth).status_code == 404
    assert client.get(f"{WIKI}/context", headers=auth, params={"query": "replacement"}).text == ""
    assert conn.execute("SELECT COUNT(*) FROM wiki_revisions").fetchone()[0] == 0


def test_concurrent_edit_keeps_one_page_revision_and_index(client, auth):
    path = f"{WIKI}/sample"
    created = client.post(WIKI, headers=auth, json={"slug": "sample", "title": "Sample", "body_md": "starting"}).json()
    barrier = Barrier(2, timeout=5)

    def change(body):
        barrier.wait()
        return client.patch(path, headers=auth, json={"expected_revision": created["revision"], "body_md": body})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change, ["winningcandidate", "othercandidate"]))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json()["body_md"] for r in results if r.status_code == 200)
    loser = "othercandidate" if winner == "winningcandidate" else "winningcandidate"
    assert client.get(path, headers=auth).json()["body_md"] == winner
    assert len(client.get(f"{path}/revisions", headers=auth).json()) == 2

    def recall(query):
        return client.get(f"{WIKI}/context", headers=auth, params={"query": query}).text

    assert winner in recall(winner)
    assert recall(loser) == recall("starting") == ""
    assert client.delete(path, headers=auth).status_code == 204
    assert recall(winner) == ""


@pytest.mark.parametrize("protected_project", [False, True])
def test_approval_event_failure_rolls_back_page_revision_and_index(client, auth, monkeypatch, protected_project):
    agent = client.post("/api/v1/users", headers=auth, json={"handle": "editor", "display_name": "Editor"}).json()
    credential = {"Authorization": f"Bearer {agent['api_key']}"}
    project = None
    if protected_project:
        project = "DEMO"
        assert client.post("/api/v1/projects", headers=auth, json={"key": project, "name": "Demo"}).status_code == 201
    wiki_url = f"/api/v1/projects/{project}/wiki" if project else WIKI
    path = f"{wiki_url}/sample"
    original = client.post(wiki_url, headers=auth, json={"slug": "sample", "title": "Sample", "body_md": "approved"}).json()
    if project:
        assert client.put("/api/v1/wiki-protection", headers=auth,
                          json={"project": project, "slug": "sample", "protected": True}).status_code == 200
    proposal = client.patch(path, headers=credential, json={"body_md": "unpublished"}).json()
    assert proposal["status"] == "pending"
    review = f"/api/v1/wiki-proposals/{proposal['proposal_id']}/review"

    def recall(query):
        return client.get(f"{wiki_url}/context", headers=auth, params={"query": query}).text

    assert recall("unpublished") == ""
    assert client.post(review, headers=credential, json={"approve": True}).status_code == 403
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("Injected event failure")

        patch.setattr(events, "record", fail)
        with pytest.raises(RuntimeError, match="Injected event failure"):
            client.post(review, headers=auth, json={"approve": True})
    assert client.get(path, headers=auth).json()["body_md"] == original["body_md"]
    assert len(client.get(f"{path}/revisions", headers=auth).json()) == 1
    assert recall("unpublished") == "" and "approved" in recall("approved")
    assert client.post(review, headers=auth, json={"approve": True}).json() == {"status": "approved"}
    assert "unpublished" in recall("unpublished") and recall("approved") == ""
    assert len(client.get(f"{path}/revisions", headers=auth).json()) == 2

    if project:
        assert client.delete(f"/api/v1/projects/{project}", headers=auth).status_code == 204
        assert client.get(path, headers=auth).json()["body_md"] == "unpublished"
        assert client.patch(path, headers=auth, json={"body_md": "archived edit"}).status_code == 409
        assert client.delete(path, headers=auth).status_code == 409
        assert recall("unpublished") == ""
