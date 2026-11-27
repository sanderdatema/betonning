"""A cutover or rollback may only replace byte-identical, fully verified sources."""

import hashlib

import pytest

from betonning import hindsight
from betonning.repo import wiki, wiki_migration


def test_verified_source_transfer_and_rollback(conn, monkeypatch):
    page = wiki.create(conn, project_id=None, slug="example", title="Example", body_md=" \nsource\t")
    data = wiki_migration.batch(conn, False, 0, 1)[0]["row"]
    revision = wiki_migration.batch(conn, True, 0, 1)[0]["row"]
    copies = {("hegemone-global", f"page-{page['id']}"): data,
              ("hegemone-global-history", f"revision-{revision['id']}"): revision}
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


def test_bulk_export_rejects_project_limited_keys(client, auth, conn):
    from betonning.repo import users

    url = "/api/v1/wiki-migration/export"
    assert client.get(url, headers=auth).json() == []
    user = users.get_by_handle(conn, "person")
    users.admin_update(conn, user["id"], {"api_key_projects": ["EXAMPLE"]})
    assert client.get(url, headers=auth).status_code == 403
