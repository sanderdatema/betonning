from contextlib import closing

import pytest

from betonning import db, hindsight, hindsight_sync
from betonning.repo import wiki


def test_verify_retry_and_concurrent_edit(tmp_path, monkeypatch):
    path = tmp_path / "source.db"
    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost:8888")
    docs = {}
    writes = []
    monkeypatch.setattr(hindsight, "ensure_bank", lambda bank: None)
    monkeypatch.setattr(hindsight, "read_document", lambda bank, key: docs.get((bank, key)))
    monkeypatch.setattr(hindsight, "delete_document", lambda bank, key: docs.pop((bank, key), None))

    with closing(db.init_db(path)) as conn:
        with db.transaction(conn):
            page = wiki.create(conn, project_id=None, slug="guide", title="Guide", body_md="original")
        identifier = hindsight.document_id(page)

        def write(bank, key, source):
            docs[bank, key] = source.copy()
            writes.append(key)
            if len(writes) == 1:
                # The remote committed, but the response did not arrive.
                raise hindsight.HindsightUnavailable()
            if key == identifier and source["body_md"] == "original":
                assert not hindsight_sync.deliver_next(path)
                with db.transaction(conn):
                    wiki.update(conn, page["id"], {"body_md": "corrected"})

        monkeypatch.setattr(hindsight, "write_document", write)
        with pytest.raises(hindsight.HindsightUnavailable):
            hindsight_sync.deliver_next(path)
        assert conn.execute("SELECT count(*) FROM hindsight_outbox").fetchone()[0] == 2
        assert hindsight_sync.deliver_next(path)
        assert len(writes) == 1
        assert hindsight_sync.deliver_next(path)
        assert conn.execute("SELECT body_md FROM wiki_pages").fetchone()[0] == ""
        with pytest.raises(hindsight.HindsightUnavailable):
            wiki.get_by_slug(conn, None, "guide")
        while hindsight_sync.deliver_next(path):
            pass
        assert conn.execute("SELECT body_md FROM wiki_pages").fetchone()[0] == ""
        assert wiki.get_by_slug(conn, None, "guide")["body_md"] == "corrected"
        with db.transaction(conn):
            wiki.delete(conn, page["id"])
        while hindsight_sync.deliver_next(path):
            pass
        assert not docs


def test_bad_remote_readback_preserves_source_and_queue(tmp_path, monkeypatch):
    path = tmp_path / "source.db"
    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost:8888")
    monkeypatch.setattr(hindsight, "read_document", lambda *args: None)
    monkeypatch.setattr(hindsight, "ensure_bank", lambda *args: None)
    monkeypatch.setattr(hindsight, "write_document", lambda *args: None)
    with closing(db.init_db(path)) as conn:
        with db.transaction(conn):
            wiki.create(conn, project_id=None, slug="guide", title="Guide", body_md="original")
        with pytest.raises(hindsight.HindsightUnavailable):
            hindsight_sync.deliver_next(path)
        assert conn.execute("SELECT body_md FROM wiki_revisions").fetchone()[0] == ""
        with pytest.raises(hindsight.HindsightUnavailable):
            wiki.get_by_slug(conn, None, "guide")
        assert "original" in conn.execute("SELECT payload FROM hindsight_outbox LIMIT 1").fetchone()[0]
        assert conn.execute("SELECT count(*) FROM hindsight_outbox").fetchone()[0] == 2
