"""Isolated round trips from the standalone archive through the real application."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from betonning import db, hindsight, hindsight_sync
from betonning.repo import items, wiki, wiki_migration
from betonning.server import create_app
from test_knowledge_archive import Fixture, remote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import archive_knowledge as archive  # noqa: E402
from recover_knowledge import recover  # noqa: E402

API = "/api/v1"
PAGE = API + "/projects/DEMO/wiki/sample"
BODY = "  \nRecovered café. See [[DEMO:target]].\r\n\t"


@pytest.fixture
def trial(tmp_path, conn, client, auth, monkeypatch):
    monkeypatch.delenv("HEGEMONE_HINDSIGHT_URL", raising=False)
    assert client.post(API + "/projects", headers=auth, json={"key": "DEMO", "name": "Demo"}).status_code == 201
    project, = client.get(API + "/projects", headers=auth).json()
    project_id = project["id"]
    for slug, body in [("sample", "Earlier text."), ("target", "Link target.")]:
        response = client.post(PAGE.rsplit("/", 1)[0], headers=auth,
                               json={"slug": slug, "title": slug.title(), "body_md": body})
        assert response.status_code == 201
    assert client.patch(PAGE, headers=auth, json={"body_md": BODY}).status_code == 200
    assert client.put(API + "/wiki-protection", headers=auth,
                      json={"project": "DEMO", "slug": "sample", "protected": True}).status_code == 200
    rows = {
        history: wiki_migration.batch(conn, history, 0, 40) for history in (False, True)
    }

    source = Fixture(tmp_path)
    source.bank = hindsight.bank_id(project_id)
    source.history = hindsight.bank_id(project_id, history=True)
    source.docs = {source.bank: {}, source.history: {}}
    for history, entries in rows.items():
        for entry in entries:
            row = entry["row"]
            bank = hindsight.bank_id(project_id, history=history)
            identifier = hindsight.document_id(row, history=history)
            source.docs[bank][identifier] = remote(row, bank, identifier)
            table = "wiki_revisions" if history else "wiki_pages"
            with db.verified_storage_move(conn, table, row["id"]):
                conn.execute(f"UPDATE {table} SET hindsight_digest=?,body_md='' WHERE id=?",
                             (hashlib.sha256(row["body_md"].encode()).hexdigest(), row["id"]))
    conn.execute("UPDATE projects SET wiki_compile_enabled=1")
    closed = conn.execute("SELECT id FROM states WHERE project_id=? AND grp='completed'", (project_id,)).fetchone()[0]
    item = items.create(conn, project_id=project_id, title="Current fixture ticket", state_id=closed)
    ticket_key = f"ticket-{item['id']}"
    source.docs[source.bank][ticket_key] = {"id": ticket_key, "original_text": "Stale ticket snapshot."}
    source.docs[source.bank]["ticket-8"] = {"id": "ticket-8"}
    source.config.update(banks=[
        {"family": "memory_bank", "id": source.bank, "scope": "project",
         "project_id": project_id, "anchor": "page-2"},
        {"family": "memory_bank", "id": source.history, "scope": "project_history",
         "project_id": project_id},
        {"family": "knowledge_bank", "id": source.knowledge, "scope": "project", "project_id": project_id},
    ])
    source.config["approve"] = [["knowledge_bank", source.knowledge, "knowledge_document", "file"]]
    conn.execute("UPDATE wiki_storage SET mode='hindsight' WHERE id=1")
    monkeypatch.setattr(hindsight, "read_document", lambda bank, identifier: {
        **read_fixture_document(source.docs[bank][identifier]),
    })
    conn.execute("INSERT INTO hindsight_outbox(document_id,history,operation) VALUES('page-90',0,'delete')")
    deleted = []
    monkeypatch.setattr(hindsight, "delete_document", lambda bank, identifier: deleted.append(identifier))
    assert hindsight_sync.deliver_next(client.app.state.db_path)
    assert deleted == ["page-90"]

    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    path = workspace / "trial.sqlite3"
    path.touch(mode=0o600)
    with closing(db.connect(path)) as copy:
        conn.backup(copy)

    def app_dispatch(request):
        result = client.get(request.url.raw_path.decode(), headers=auth)
        return httpx.Response(result.status_code, content=result.content)

    with (
        httpx.Client(base_url="https://app.example.invalid/api/v1/", transport=httpx.MockTransport(app_dispatch),
                     headers=auth) as app,
        httpx.Client(base_url="https://provider.example.invalid", transport=httpx.MockTransport(source.dispatch)) as provider,
    ):
        source.policy_path.write_bytes(archive.encoded(source.config))

        def seal(reviews=()):
            root = tmp_path / "archive"
            manifest = archive.run_export(root, app, provider, source.policy_path, source.evidence, 2)
            review = workspace / "review.json"
            review.touch(mode=0o600)
            review.write_bytes(archive.encoded({
                "installation": "demo", "tenant": "fixture",
                "manifest_sha256": archive.file_digest(root / "manifest.json"),
                "writers_paused": True, "reviews": list(reviews),
            }))
            return manifest, root

        def run(action, root=None, **options):
            return recover(workspace, action, root=root, app=app, provider=provider,
                           policy=source.policy_path, evidence=source.evidence, **options)

        yield source, workspace, path, seal, run


def read_fixture_document(document):
    from knowledge_archive_sources import decoded_document

    return decoded_document(document) or {"body_md": document["original_text"]}


def assert_legacy(path):
    with closing(db.connect(path)) as conn:
        assert not wiki.is_local(conn)
        assert not wiki_migration.recovery_receipt(conn)
        assert conn.execute("SELECT COUNT(*) FROM wiki_pages WHERE hindsight_digest IS NOT NULL").fetchone()[0] == 2


def test_rehearsal_activation_and_offline_return(trial, auth, monkeypatch):
    _, _, path, seal, run = trial
    manifest, root = seal()
    assert manifest["status"] == "verified"
    report = run("rehearse", root)
    assert (report["phase"], report["pages"], report["revisions"]) == ("verified", 2, 3)
    assert len(report["records"]) == len(manifest["records"])
    assert any(row["target"] == "ticket_not_eligible" for row in report["records"])
    assert any(row["target"] == "current_ticket" and row["ticket_ref"] == "DEMO-1" for row in report["records"])
    assert all(b"Stale ticket snapshot." not in path.read_bytes() for path in root.glob("payloads/*/*.md"))
    assert any(row["target"] == "private_archive" for row in report["records"])
    assert_legacy(path)
    assert run("activate", root)["phase"] == "local"

    def provider_off(*args):
        pytest.fail("The recovered copy contacted Hindsight")

    monkeypatch.setattr(hindsight, "read_document", provider_off)
    retry = run("activate", root)
    assert retry["phase"] == "already-local"
    assert retry["records"] == report["records"]

    def copy_client():
        return TestClient(create_app(path, enable_dispatcher=False, enable_api_limits=False))

    with copy_client() as copy:
        page = copy.get(PAGE, headers=auth).json()
        assert page["body_md"] == BODY
        assert page["protected"] and page["source_kind"] == "human" and page["source_author_id"]
        context = PAGE.rsplit("/", 1)[0] + "/context"
        recalled = copy.get(context, headers=auth, params={"query": "café"})
        assert recalled.status_code == 200 and "Recovered café." in recalled.text
        assert "Earlier text." not in recalled.text
        timeline = copy.get(PAGE + "/revisions", headers=auth).json()
        assert all(row["author"] == "person" for row in timeline)
        comparison = copy.get(PAGE + f"/revisions/{timeline[0]['id']}", headers=auth).json()
        assert comparison["revision"]["body_md"] == BODY
        assert comparison["previous"]["body_md"] == "Earlier text."
        assert copy.get(PAGE.rsplit("/", 1)[0] + "/target", headers=auth).status_code == 200
        assert {"scope": "DEMO", "slug": "target", "title": "Target"} in copy.get(
            API + "/wiki/index", headers=auth,
        ).json()
        actor = copy.post(API + "/users", headers=auth,
                          json={"handle": "reader", "display_name": "Reader"}).json()
        assert copy.patch(API + "/users/reader", headers=auth,
                          json={"api_key_projects": []}).status_code == 200
        limited = {"Authorization": f"Bearer {actor['api_key']}"}
        assert copy.get(API + "/wiki/index", headers=limited).json() == []
        assert copy.get(PAGE, headers=limited).status_code == 403
        assert copy.get(context, headers=limited, params={"query": "café"}).status_code == 403

    assert run("return-offline") == {"phase": "offline-legacy"}
    with monkeypatch.context() as patch:
        patch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost:8888")
        with pytest.raises(RuntimeError, match="requires Hindsight to be disabled"), copy_client():
            pass
    with copy_client() as copy:
        assert copy.get(PAGE, headers=auth).json() == page
    assert run("resume-local") == {"phase": "local"}
    with copy_client() as copy:
        assert copy.patch(PAGE, headers=auth, json={"body_md": "A later local edit."}).status_code == 200
    assert run("return-offline") == {"phase": "offline-legacy"}
    with copy_client() as copy:
        assert copy.get(PAGE, headers=auth).json()["body_md"] == "A later local edit."
    assert run("resume-local") == {"phase": "local"}
    with copy_client() as copy:
        assert copy.get(PAGE, headers=auth).json()["body_md"] == "A later local edit."
        latest, *_ = copy.get(PAGE + "/revisions", headers=auth).json()
        previous = copy.get(PAGE + f"/revisions/{latest['id']}", headers=auth).json()["previous"]
        assert previous["body_md"] == BODY


@pytest.mark.parametrize("failure", [
    "corrupt", "tenant", "expired", "provider-change", "during-import", "outbox",
    "stale-ticket-delete", "slug", "target-credential", "interrupt",
])
def test_failed_recovery_is_atomic(trial, failure, monkeypatch):
    source, workspace, path, seal, run = trial
    _, root = seal()
    if failure == "corrupt":
        next(root.glob("payloads/original/*.md")).write_bytes(b"damaged")
    elif failure == "tenant":
        review = workspace / "review.json"
        data = archive.read_json(review)
        review.write_bytes(archive.encoded({**data, "tenant": "other"}))
    elif failure == "expired":
        source.failure = lambda _: httpx.Response(403)
    elif failure == "provider-change":
        source.file = b"changed provider bytes after the final archive"
    elif failure in {"outbox", "stale-ticket-delete", "slug", "target-credential"}:
        with closing(db.connect(path)) as conn:
            if failure == "outbox":
                conn.execute("INSERT INTO hindsight_outbox(document_id,history,operation) VALUES('page-91',0,'delete')")
            elif failure == "stale-ticket-delete":
                conn.execute("INSERT INTO hindsight_ticket_sources(project_id,item_id,delivered) VALUES(1,8,1)")
            elif failure == "slug":
                conn.execute("UPDATE wiki_pages SET slug='renamed' WHERE id=2")
            else:
                conn.execute("UPDATE users SET active=0 WHERE handle='person'")
    else:
        original = wiki_migration._move_body

        def change_during_write(*args):
            original(*args)
            if failure == "interrupt":
                raise KeyboardInterrupt
            source.file = b"changed provider bytes while the import transaction was open"

        monkeypatch.setattr(wiki_migration, "_move_body", change_during_write)
    with pytest.raises((archive.SourceError, ValueError, KeyboardInterrupt)):
        run("activate", root)
    assert_legacy(path)
    if failure == "interrupt":
        monkeypatch.setattr(wiki_migration, "_move_body", original)
        assert run("activate", root)["phase"] == "local"


def test_dashboard_conflict_requires_review_and_preserves_prior_bytes(trial):
    source, workspace, path, seal, run = trial
    document = source.docs[source.bank]["page-1"]
    document["original_text"] = "Edited in the dashboard."
    del document["document_metadata"]
    manifest, root = seal()
    assert manifest["status"] == "blocked"
    with pytest.raises(archive.SourceError, match="unreviewed_archive_record"):
        run("activate", root)
    assert_legacy(path)
    review = workspace / "review.json"
    data = archive.read_json(review)
    reviews = []
    for record in manifest["records"]:
        if record["disposition"] != "review":
            continue
        key = record["source_key"]
        entry = {"source_key": key, "action": "archive", "reason": "Keep the provider representation privately."}
        if key == ["betonning", "", "page", "1"]:
            entry.update(action="accept_dashboard", reason="Approve reviewed body under existing local metadata.",
                         previous_body_sha256=hashlib.sha256(BODY.encode()).hexdigest())
        reviews.append(entry)
    private = next(r for r in manifest["records"] if r["source_key"] == ["memory_bank", source.bank, "document", "page-1"])
    assert private["disposition"] == "review"
    approved = next(entry for entry in reviews if entry["action"] == "accept_dashboard")
    data["reviews"] = reviews
    approved["previous_body_sha256"] = "0" * 64
    review.write_bytes(archive.encoded(data))
    with pytest.raises(archive.SourceError, match="previous_dashboard_body_unavailable"):
        run("activate", root)
    approved["previous_body_sha256"] = hashlib.sha256(BODY.encode()).hexdigest()
    review.write_bytes(archive.encoded(data))
    assert run("activate", root)["phase"] == "local"
    with closing(db.connect(path)) as conn:
        page = conn.execute("SELECT * FROM wiki_pages WHERE id=1").fetchone()
        assert page["body_md"] == document["original_text"] and page["protected"]
        assert BODY in [row["body_md"] for row in wiki.list_revisions(conn, 1)]
    raw = next(filename for filename in private["files"] if filename.endswith(".json"))
    assert "document_metadata" not in json.loads((root / "payloads" / raw).read_bytes())


def test_archived_scope_remains_read_only_after_transfer(trial, client, conn, auth):
    _, _, path, seal, run = trial
    assert client.delete(API + "/projects/DEMO", headers=auth).status_code == 204
    archived_at = conn.execute("SELECT archived_at FROM projects WHERE key='DEMO'").fetchone()[0]
    with closing(db.connect(path)) as copy:
        copy.execute("UPDATE projects SET archived_at=? WHERE key='DEMO'", (archived_at,))
    _, root = seal()
    assert run("activate", root)["phase"] == "local"
    with TestClient(create_app(path, enable_dispatcher=False, enable_api_limits=False)) as copy:
        assert copy.get(PAGE, headers=auth).json()["body_md"] == BODY
        assert copy.patch(PAGE, headers=auth, json={"body_md": "An invalid edit."}).status_code == 409


def test_receipt_for_existing_local_installation(tmp_path, conn, client, auth):
    assert wiki.is_local(conn)
    assert client.post(API + "/wiki", headers=auth,
                       json={"slug": "fixture", "title": "Fixture", "body_md": BODY}).status_code == 201
    source = Fixture(tmp_path)
    source.config.update(banks=[], approve=[])
    source.policy_path.write_bytes(archive.encoded(source.config))
    source.evidence.write_bytes(archive.encoded({
        **archive.read_json(source.evidence), "provider_absent": True,
    }))
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    path = workspace / "trial.sqlite3"
    path.touch(mode=0o600)
    with closing(db.connect(path)) as copy:
        conn.backup(copy)

    def app_dispatch(request):
        result = client.get(request.url.raw_path.decode(), headers=auth)
        return httpx.Response(result.status_code, content=result.content)

    with httpx.Client(base_url="https://app.example.invalid/api/v1/",
                      transport=httpx.MockTransport(app_dispatch), headers=auth) as app:
        root = tmp_path / "archive"
        manifest = archive.run_export(root, app, None, source.policy_path, source.evidence, 2)
        assert manifest["status"] == "verified"
        review = workspace / "review.json"
        review.touch(mode=0o600)
        review.write_bytes(archive.encoded({
            "installation": "demo", "tenant": "fixture",
            "manifest_sha256": archive.file_digest(root / "manifest.json"),
            "writers_paused": True, "reviews": [],
        }))
        arguments = dict(root=root, app=app, policy=source.policy_path, evidence=source.evidence)
        assert recover(workspace, "rehearse", **arguments)["phase"] == "verified"
        with closing(db.connect(path)) as copy:
            assert wiki_migration.recovery_receipt(copy) is None
        assert recover(workspace, "activate", **arguments)["phase"] == "local"
    with closing(db.connect(path)) as copy:
        assert wiki_migration.recovery_receipt(copy)[3] == "local"
        assert wiki.get_by_slug(copy, None, "fixture")["body_md"] == BODY


def test_archive_source_serves_legacy_reads_without_workers(trial, auth, monkeypatch):
    from betonning import installation_runtime
    from serve_knowledge_archive import application

    _, workspace, path, _, _ = trial
    path.rename(workspace / "source.sqlite3")

    def unexpected_worker(*args, **kwargs):
        pytest.fail("Archive source started a worker")

    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://127.0.0.1:8082")
    monkeypatch.setattr(installation_runtime, "supervise", unexpected_worker)
    monkeypatch.setattr(hindsight_sync, "sync_loop", unexpected_worker)
    with TestClient(application(workspace)) as source:
        response = source.get(API + "/wiki-migration/export", headers=auth)
        assert response.status_code == 200 and len(response.json()) == 2
        assert source.patch(PAGE, headers=auth, json={"body_md": "A forbidden edit."}).status_code == 405
