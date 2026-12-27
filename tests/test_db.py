"""DB-laag: migraties en PRAGMA's."""

from __future__ import annotations

import sqlite3

import pytest

from betonning import db as db_module


def test_migrate_sets_user_version(tmp_path):
    conn = db_module.connect(tmp_path / "x.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    version = db_module.migrate(conn)
    assert version >= 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == version


def test_migrate_is_idempotent(tmp_path):
    path = tmp_path / "x.db"
    db_module.init_db(path).close()
    conn = db_module.connect(path)
    # Tweede run mag niet crashen en houdt de laatste versie vast.
    latest = conn.execute("PRAGMA user_version").fetchone()[0]
    assert db_module.migrate(conn) == latest


@pytest.mark.parametrize("failure", ["missing_table", "rollback_conflict"])
def test_failed_migration_rolls_back_and_can_be_retried(tmp_path, monkeypatch, failure):
    conn = db_module.connect(tmp_path / "x.db")
    conn.execute("CREATE TABLE original (value INTEGER)")
    conn.execute("PRAGMA user_version = 1")
    failing_sql = (
        "INSERT INTO missing VALUES (1);" if failure == "missing_table"
        else "INSERT OR ROLLBACK INTO migrated VALUES (-1);"
    )
    script = """
    BEGIN IMMEDIATE;
    CREATE TABLE migrated (value INTEGER CHECK (value > 0));
    CREATE TRIGGER copy_value AFTER INSERT ON original BEGIN
        INSERT INTO migrated VALUES (NEW.value);
    END;
    {failure}
    COMMIT;
    """.replace("{failure}", failing_sql)
    monkeypatch.setattr(db_module, "_migration_files", lambda: [(2, script)])
    with pytest.raises(sqlite3.DatabaseError):
        db_module.migrate(conn)
    conn.close()

    conn = db_module.connect(tmp_path / "x.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "migrated" not in _table_names(conn)
    monkeypatch.setattr(
        db_module, "_migration_files",
        lambda: [(2, script.replace(failing_sql, ""))],
    )
    assert db_module.migrate(conn) == 2
    conn.execute("INSERT INTO original VALUES (42)")
    assert conn.execute("SELECT value FROM migrated").fetchone()[0] == 42
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    conn.close()


def test_wal_mode_enabled(tmp_path):
    conn = db_module.connect(tmp_path / "x.db")
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


def test_expected_tables_exist(tmp_path):
    conn = db_module.init_db(tmp_path / "x.db")
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    names = {r["name"] for r in rows}
    for t in [
        "users", "projects", "states", "items", "labels", "item_labels",
        "milestones", "comments", "relations", "events", "webhook_deliveries",
    ]:
        assert t in names


_COMMENTS_FTS_VERSION = 38


def test_comments_fts_backfills_existing_comments(tmp_path):
    """BETON-370: migratie 038 indexeert comments die er al stonden.

    De triggers dekken alleen nieuwe/gewijzigde comments; de prod-db heeft er
    duizenden staan. Daarom de migratie tot vlak vóór 038 draaien, een comment
    schrijven, en dán de echte runner de rest laten doen — dat toetst de
    ``'rebuild'`` in de migratie zelf, niet een trigger.
    """
    conn = db_module.connect(tmp_path / "x.db")
    applied = 0
    for version, sql in db_module._migration_files():
        if version >= _COMMENTS_FTS_VERSION:
            continue
        conn.executescript(sql)
        applied = version
    conn.execute(f"PRAGMA user_version = {applied}")
    conn.execute("INSERT INTO projects (key, name) VALUES ('SOS', 'SOS')")
    conn.execute("INSERT INTO items (project_id, seq, title) VALUES (1, 1, 'Iets')")
    conn.execute("INSERT INTO comments (item_id, body_md) VALUES (1, 'kraakpeer hier')")
    conn.commit()
    assert "comments_fts" not in _table_names(conn)

    db_module.migrate(conn)

    assert "comments_fts" in _table_names(conn)
    hits = conn.execute(
        "SELECT rowid FROM comments_fts WHERE comments_fts MATCH ?", ('"kraakpeer"*',)
    ).fetchall()
    assert len(hits) == 1


def _table_names(conn) -> set[str]:
    return {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
        )
    }
