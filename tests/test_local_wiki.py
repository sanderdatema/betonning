"""Acceptance checks for offline knowledge and the legacy storage boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
from threading import Barrier

import pytest

from betonning import db, hindsight
from betonning.outbound import outbound
from betonning.repo import events, wiki

WIKI = "/api/v1/wiki"
CUTOVER = "/api/v1/wiki-migration/activate-local"
REHYDRATE = "/api/v1/wiki-migration/rehydrate"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("HEGEMONE_HINDSIGHT_URL", raising=False)

    def unexpected_request(*args, **kwargs):
        pytest.fail("Offline wiki issued a Hindsight request")

    monkeypatch.setattr(hindsight, "_request", unexpected_request)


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
    assert conn.execute("SELECT COUNT(*) FROM hindsight_outbox").fetchone()[0] == 0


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
        assert "unpublished" in recall("unpublished")


def test_upgrade_indexes_preexisting_local_bytes_and_stays_local(monkeypatch, tmp_path):
    path = tmp_path / "wiki.db"
    with monkeypatch.context() as patch:
        migrations = db._migration_files()
        patch.setattr(db, "_migration_files", lambda: [(version, sql) for version, sql in migrations if version < 84])
        with closing(db.init_db(path)) as conn:
            conn.execute("INSERT INTO wiki_pages(slug,title,body_md) VALUES('sample','Sample','persisted')")
    with closing(db.init_db(path)) as conn:
        assert wiki.is_local(conn)
        assert "persisted" in wiki.context_markdown(conn, None, query="persisted")
    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost:8888")
    with closing(db.init_db(path)) as conn:
        assert wiki.is_local(conn)
        assert wiki.get_by_slug(conn, None, "sample")["body_md"] == "persisted"


def test_cutover_requires_originals_and_reconciled_queue(client, auth, conn, legacy_wiki, monkeypatch):
    monkeypatch.setattr(hindsight, "enabled", lambda: True)
    source = " \nCafé original\t"
    digest = hashlib.sha256(source.encode()).hexdigest()
    conn.execute("INSERT INTO wiki_pages(slug,title,hindsight_digest) VALUES('sample','Sample',?)", (digest,))
    conn.execute("INSERT INTO wiki_revisions(page_id,title,hindsight_digest) VALUES(1,'Sample',?)", (digest,))
    conn.execute("INSERT INTO hindsight_outbox(document_id,history,operation) VALUES('page-9',0,'delete')")
    conn.execute("INSERT INTO hindsight_ticket_sources(project_id,item_id,attempts) VALUES(1,9,3)")
    confirmation = {"external_sources_reconciled": True}
    assert client.post(CUTOVER, headers=auth, json={"external_sources_reconciled": False}).status_code == 422
    blocked = client.post(CUTOVER, headers=auth, json=confirmation)
    assert blocked.status_code == 409
    assert blocked.json()["detail"] == outbound("wiki.cutover_incomplete", pages=1, revisions=1, writes=1, tickets=1)
    assert not wiki.is_local(conn)
    assert conn.execute("SELECT operation FROM hindsight_outbox").fetchone()[0] == "delete"

    copies = {}
    monkeypatch.setattr(hindsight, "read_document", lambda bank, identifier: copies[identifier])
    record = dict(conn.execute("SELECT * FROM wiki_pages WHERE id=1").fetchone())
    copies["page-1"] = wiki.serialize({**record, "body_md": source})
    revision = conn.execute("SELECT * FROM wiki_revisions WHERE id=1").fetchone()
    copies["revision-1"] = {**wiki.serialize_revision(revision), "body_md": source}
    assert client.get(f"{WIKI}/sample", headers=auth).json()["body_md"] == source
    for history in (False, True):
        inputs = [{"id": 1, "history": history, "sha256": digest}]
        assert client.post(REHYDRATE, headers=auth, json=inputs).status_code == 200
    assert client.post(CUTOVER, headers=auth, json=confirmation).status_code == 409
    # Model successful delivery without contacting an external service.
    conn.execute("DELETE FROM hindsight_outbox")
    conn.execute("UPDATE hindsight_ticket_sources SET delivered=generation, attempts=0")
    assert client.post(CUTOVER, headers=auth, json=confirmation).json() == {"mode": "local"}
    copies.clear()
    assert client.get(f"{WIKI}/sample", headers=auth).json()["body_md"] == source
    assert "Café original" in client.get(f"{WIKI}/context", headers=auth, params={"query": "café"}).text


@pytest.mark.parametrize("configured", [False, True])
def test_upgrade_preserves_legacy_route_for_external_evidence(monkeypatch, tmp_path, configured):
    path = tmp_path / "legacy.db"
    with monkeypatch.context() as patch:
        migrations = db._migration_files()
        patch.setattr(db, "_migration_files", lambda: [(version, sql) for version, sql in migrations if version < 84])
        with closing(db.init_db(path)) as conn:
            if not configured:
                conn.execute("INSERT INTO wiki_pages(slug,title,hindsight_digest) VALUES('sample','Sample','external')")
    if configured:
        # An empty catalogue may still have dashboard-only sources.
        monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost:8888")
    with closing(db.init_db(path)) as conn:
        assert not wiki.is_local(conn)
    monkeypatch.delenv("HEGEMONE_HINDSIGHT_URL", raising=False)
    with closing(db.init_db(path)) as conn:
        assert not wiki.is_local(conn)
