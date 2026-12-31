"""Verify clean installation and guarded upgrade with disposable SQLite copies."""

from contextlib import closing
from pathlib import Path
import runpy
import sqlite3

import pytest

from betonning import db
from betonning.repo import wiki


BODY = "  \nCafé evidence. See [[DEMO:target]].\r\n\t"


def previous_schema(path, version, monkeypatch):
    migrations = db._migration_files()
    with monkeypatch.context() as patch:
        patch.setattr(db, "_migration_files", lambda: [m for m in migrations if m[0] <= version])
        return db.init_db(path)


def schema(conn):
    return [tuple(row) for row in conn.execute(
        "SELECT type, name, sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type, name",
    )]


def seed(conn):
    conn.execute("INSERT INTO projects(id,key,name,wiki_compile_enabled) VALUES(7,'DEMO','Demo',1)")
    page = wiki.create(conn, project_id=7, slug="sample", title="Sample", body_md=BODY)
    wiki.create(conn, project_id=7, slug="target", title="Target", body_md="Link destination")
    archived = conn.execute("INSERT INTO projects(key,name) VALUES('PAST','Past') RETURNING id").fetchone()[0]
    wiki.create(conn, project_id=archived, slug="archive", title="Archive", body_md="Archived fixture")
    conn.execute("UPDATE projects SET archived_at='2000-01-01' WHERE id=?", (archived,))
    return page


@pytest.mark.parametrize("version", [59, 85, 86])
def test_upgraded_schema_matches_clean_and_keeps_source_identity(tmp_path, monkeypatch, version):
    path = tmp_path / "prepared.db"
    with closing(previous_schema(path, version, monkeypatch)) as old:
        original = seed(old)
        if version >= 85:
            old.execute("INSERT INTO wiki_recovery VALUES(1,?,?,?,'local','[]')",
                        ("demo", "fixture", "a" * 64))
        old.execute("INSERT INTO llm_daily_usage VALUES('2000-01-01','triage',2)")
        old.execute("INSERT INTO llm_daily_usage VALUES('2000-01-01','wiki-compiler',1)")
    with closing(db.init_db(path)) as upgraded, closing(db.init_db(tmp_path / "fresh.db")) as fresh:
        assert schema(upgraded) == schema(fresh)
        assert not upgraded.execute("PRAGMA foreign_key_check").fetchall()
        assert upgraded.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not any(term in sql.casefold() for _, _, sql in schema(upgraded)
                       for term in ("hindsight", "wiki_storage", "wiki_recovery", "verified_storage_move", "wiki_compile"))
        assert upgraded.execute("SELECT knowledge_ticket_reuse FROM projects WHERE id=7").fetchone()[0] == 1
        assert [tuple(row) for row in upgraded.execute("SELECT category,spent FROM llm_daily_usage")] == [("triage", 2)]
        managed = wiki.get_by_slug(upgraded, 7, "sample")
        assert wiki.serialize(managed) == wiki.serialize(original)
        revision, = wiki.list_revisions(upgraded, managed["id"])
        assert revision["body_md"] == BODY
        assert "Café evidence" in wiki.context_markdown(upgraded, 7, query="cafe")
        with pytest.raises(sqlite3.IntegrityError, match="archived_project_readonly"):
            upgraded.execute("UPDATE wiki_pages SET body_md='changed' WHERE slug='archive'")
        with pytest.raises(sqlite3.IntegrityError, match="archived_project_readonly"):
            upgraded.execute("UPDATE wiki_revisions SET body_md='changed' WHERE title='Archive'")


@pytest.mark.parametrize(("version", "condition"), [
    (60, "unverified"), (83, "unverified"), (84, "unverified"), (86, "unverified"),
    (86, "offline-return"), (86, "external-page"), (86, "external-revision"),
    (86, "pending-original"), (86, "pending-ticket"), (86, "running-feed"),
])
def test_unprepared_upgrade_stops_without_writing(tmp_path, monkeypatch, version, condition):
    path = tmp_path / "unprepared.db"
    with closing(previous_schema(path, version, monkeypatch)) as old:
        seed(old)
        if condition != "unverified":
            phase = "offline-legacy" if condition == "offline-return" else "local"
            old.execute("INSERT INTO wiki_recovery VALUES(1,?,?,?,?,'[]')",
                        ("demo", "fixture", "a" * 64, phase))
        statements = {
            "offline-return": "UPDATE wiki_storage SET mode='hindsight'",
            "external-page": "UPDATE wiki_pages SET hindsight_digest='unrestored' WHERE slug='sample'",
            "external-revision": "UPDATE wiki_revisions SET hindsight_digest='unrestored' WHERE title='Sample'",
            "pending-original": "INSERT INTO hindsight_outbox(document_id,history,operation) VALUES('page-1',0,'delete')",
            "pending-ticket": "INSERT INTO hindsight_ticket_sources(project_id,item_id,attempts) VALUES(7,1,1)",
            "running-feed": "INSERT INTO hindsight_ticket_feed VALUES(1)",
        }
        if condition in statements:
            old.execute(statements[condition])
        assert old.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match="prepare a stopped copy with knowledge-transfer-v1"):
        db.init_db(path)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("unprepared.db-*"))


def test_coordination_schema84_copy_keeps_historical_flag_after_transfer(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "tools" / "prepare_knowledge_source.py"
    prepare = runpy.run_path(str(script))["prepare"]

    tmp_path.chmod(0o700)
    path = tmp_path / "source.sqlite3"
    scripts = dict(db._migration_files())
    with closing(previous_schema(path, 83, monkeypatch)) as active:
        active.executescript(scripts[88] + "\nPRAGMA user_version=84;")
        active.execute("INSERT INTO projects(id,key,name) VALUES(7,'DEMO','Demo')")
        active.execute("INSERT INTO states(id,project_id,name,grp) VALUES(9,7,'Ready','unstarted')")
        active.execute(
            "INSERT INTO items(project_id,state_id,seq,title,coordination_only) VALUES(7,9,1,'Parent',1)"
        )
        active.execute(
            "INSERT INTO wiki_pages(id,project_id,slug,title,body_md) VALUES(11,7,'sample','Sample',?)", (BODY,)
        )
    path.chmod(0o600)
    assert prepare(path)
    assert not prepare(path)
    with closing(db.connect(path)) as copy:
        assert copy.execute("PRAGMA user_version").fetchone()[0] == 84
        assert copy.execute("SELECT mode FROM wiki_storage").fetchone()[0] == "hindsight"
        assert copy.execute("SELECT coordination_only FROM items").fetchone()[0] == 1
        assert copy.execute("SELECT body_md FROM wiki_pages WHERE id=11").fetchone()[0] == BODY
        # Simulate the recorded handoff from the pinned reader after its normal
        # migrations and successful recovery on a disposable legacy copy.
        copy.executescript(scripts[85] + "\n" + scripts[86] + "\nPRAGMA user_version=86;")
        copy.execute("UPDATE wiki_storage SET mode='local'")
        copy.execute(
            "INSERT INTO wiki_recovery VALUES(1,?,?,?,'local','[]')", ("demo", "fixture", "a" * 64)
        )
    with closing(db.init_db(path)) as upgraded:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == max(scripts)
        assert upgraded.execute("SELECT coordination_only FROM items").fetchone()[0] == 1
        assert wiki.get_by_slug(upgraded, 7, "sample")["body_md"] == BODY
        assert not upgraded.execute("PRAGMA foreign_key_check").fetchall()
