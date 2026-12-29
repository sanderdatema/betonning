"""A cutover or rollback may only replace byte-identical, fully verified sources."""

import hashlib
import sqlite3

import pytest

from betonning import hindsight
from betonning.repo import projects, wiki, wiki_migration


@pytest.mark.parametrize("archived", [False, True])
def test_verified_source_transfer_and_rollback(conn, monkeypatch, archived, legacy_wiki):
    pid = projects.create(conn, key="DEMO", name="Demo")["id"] if archived else None
    # Seed an unmigrated installation without publishing a new document.
    monkeypatch.setattr(hindsight, "enabled", lambda: True)
    monkeypatch.setattr(wiki, "enqueue_source", lambda *a, **kw: None)
    page = wiki.create(conn, project_id=pid, slug="example", title="Example", body_md=" \nsource\t")
    data = wiki_migration.batch(conn, False, 0, 1)[0]["row"]
    revision = wiki_migration.batch(conn, True, 0, 1)[0]["row"]
    if archived:
        conn.execute("UPDATE projects SET archived_at=CURRENT_TIMESTAMP WHERE id=?", (pid,))
    copies = {(hindsight.bank_id(pid), f"page-{page['id']}"): data,
              (hindsight.bank_id(pid, history=True), f"revision-{revision['id']}"): revision}
    monkeypatch.setattr(hindsight, "read_document", lambda bank, doc: copies.get((bank, doc)))
    digest = hashlib.sha256(data["body_md"].encode()).hexdigest()
    with pytest.raises(ValueError, match="Snapshot digest"):
        wiki_migration.finalize(conn, False, page["id"], "1" * 64)
    for history, row, table in ((False, data, "wiki_pages"), (True, revision, "wiki_revisions")):
        for _ in range(2):
            wiki_migration.finalize(conn, history, row["id"], digest)
        raw = conn.execute(f"SELECT body_md,hindsight_digest FROM {table} WHERE id=?", (row["id"],)).fetchone()
        assert tuple(raw) == ("", digest)
        assert wiki_migration.batch(conn, history, 0, 1)[0]["row"] == row
        wiki_migration.finalize(conn, history, row["id"], digest, rehydrate=True)
        raw = conn.execute(f"SELECT body_md,hindsight_digest FROM {table} WHERE id=?", (row["id"],)).fetchone()
        assert tuple(raw) == (row["body_md"], None)
        if archived:
            with pytest.raises(sqlite3.IntegrityError, match="archived_project_readonly"):
                conn.execute(f"UPDATE {table} SET body_md='edited' WHERE id=?", (row["id"],))


def test_bulk_export_rejects_project_limited_keys(client, auth, conn):
    from betonning.repo import users

    url = "/api/v1/wiki-migration/export"
    assert client.get(url, headers=auth).json() == []
    user = users.get_by_handle(conn, "person")
    users.admin_update(conn, user["id"], {"api_key_projects": ["EXAMPLE"]})
    assert client.get(url, headers=auth).status_code == 403
