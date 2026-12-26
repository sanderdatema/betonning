from contextlib import closing

from betonning import db, hindsight, hindsight_tickets as feed
from betonning.outbound import outbound
from betonning.repo import comments, items, projects


def test_retain_refresh_transfer_and_withdraw(tmp_path, monkeypatch):
    """A stale upstream hit can never return withdrawn or transferred text."""
    monkeypatch.setenv("HEGEMONE_WIKI_COMPILE_ENABLED", "1")
    docs = {}
    monkeypatch.setattr(hindsight, "ensure_bank", lambda bank: None)
    monkeypatch.setattr(
        hindsight, "read_document", lambda bank, key: docs.get((bank, key))
    )
    monkeypatch.setattr(
        hindsight,
        "write_document",
        lambda bank, key, row: docs.update({(bank, key): row}),
    )
    monkeypatch.setattr(
        hindsight, "delete_document", lambda bank, key: docs.pop((bank, key), None)
    )
    with closing(db.init_db(tmp_path / "source.db")) as conn:
        a, b = [
            projects.create(conn, key=key, name=key)["id"] for key in ("DEMO", "ARCH")
        ]
        conn.execute("UPDATE projects SET wiki_compile_enabled=1")
        done = [
            conn.execute(
                "SELECT id FROM states WHERE project_id=? AND grp='completed'", (pid,)
            ).fetchone()[0]
            for pid in (a, b)
        ]
        item = items.create(conn, project_id=a, title="Release", state_id=done[0])
        key = f"ticket-{item['id']}"
        assert not feed._process(conn, False, 0)
        # Existing completed tickets are left in the source system on first enable.
        assert not feed._process(conn, True, 0)
        comment = comments.create(
            conn, item_id=item["id"], author_id=None, body_md="Withdrawn wording"
        )
        monkeypatch.setenv("HEGEMONE_WIKI_DAILY_BUDGET", "0")
        assert not feed._process(conn, True, 0)
        assert docs == {}
        monkeypatch.setenv("HEGEMONE_WIKI_DAILY_BUDGET", "100")
        assert feed._process(conn, True, 0)
        assert "Withdrawn wording" in docs[hindsight.bank_id(a), key]["body_md"]
        conn.execute("DELETE FROM comments WHERE id=?", (comment["id"],))
        excerpt = feed.context_source(conn, a, key, chunk="Withdrawn wording")
        assert "Withdrawn wording" not in excerpt
        assert outbound("wiki.stale_recall") in excerpt
        assert feed._process(conn, True, 0)
        assert "Withdrawn wording" not in docs[hindsight.bank_id(a), key]["body_md"]
        conn.execute(
            "UPDATE items SET project_id=?,state_id=? WHERE id=?",
            (b, done[1], item["id"]),
        )
        assert feed.context_source(conn, a, key) is None
        assert feed._process(conn, True, 0)
        assert not docs
        assert feed._process(conn, True, 0)
        assert "ARCH-1" in feed.context_source(conn, b, key)
        conn.execute("UPDATE projects SET wiki_compile_enabled=0 WHERE id=?", (b,))
        assert feed.context_source(conn, b, key) is None
        assert feed._process(conn, True, 0)
        assert not docs
        assert not feed._process(conn, True, 0)
