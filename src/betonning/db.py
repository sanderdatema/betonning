"""SQLite-connectie, PRAGMA's en migratierunner.

Eén serverproces schrijft; WAL + busy_timeout zorgen dat lezers nooit blokkeren.
Migraties zijn genummerde .sql-bestanden in migrations/; de runner draait alles
met een hoger nummer dan de huidige PRAGMA user_version en zet die bij.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from importlib import resources
from pathlib import Path

from .repo.knowledge_search import wiki_passages_json


def today(conn: sqlite3.Connection) -> str:
    """Vandaag volgens de DATABASE (UTC, `date('now')`), niet de lokale hostklok.

    Eén klok voor "vandaag": guardrail-reviewdatums, de triage-finders, de
    deadline-entries in de inbox en de milestone-overdue gebruiken allemaal
    deze, anders schuift een deadline rond middernacht een dag t.o.v. de rest
    (BETON-484)."""
    return conn.execute("SELECT date('now') AS d").fetchone()["d"]


@contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """Voer een blok atomair uit. Commit bij succes, rollback bij elke fout.

    We draaien met isolation_level=None (autocommit), dus een expliciete
    ``BEGIN IMMEDIATE`` pakt meteen de schrijf-lock — zo laat een fout halverwege
    (update + labels + event + fanout) nooit een halve mutatie achter.
    Gebruik ``immediate=False`` voor een consistente read-only snapshot.
    """
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open een connectie met de juiste PRAGMA's en Row-factory."""
    conn = sqlite3.connect(
        str(db_path),
        check_same_thread=False,
        isolation_level=None,  # autocommit; we beheren transacties expliciet
    )
    conn.create_function("wiki_passages_json", 1, wiki_passages_json, deterministic=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _migration_files() -> list[tuple[int, str]]:
    """Alle migraties als (versienummer, sql), oplopend gesorteerd."""
    migrations: list[tuple[int, str]] = []
    files = resources.files("betonning.migrations")
    for entry in files.iterdir():
        name = entry.name
        if not name.endswith(".sql"):
            continue
        version = int(name.split("_", 1)[0])
        migrations.append((version, entry.read_text(encoding="utf-8")))
    migrations.sort(key=lambda m: m[0])
    return migrations


def _check_knowledge_upgrade(conn: sqlite3.Connection) -> int:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if 60 <= current < 87:
        prepared = current >= 85 and conn.execute("""
            SELECT (SELECT mode FROM wiki_storage WHERE id=1) = 'local'
                AND EXISTS (SELECT 1 FROM wiki_recovery WHERE id=1 AND phase='local')
                AND NOT EXISTS (SELECT 1 FROM wiki_pages WHERE hindsight_digest IS NOT NULL)
                AND NOT EXISTS (SELECT 1 FROM wiki_revisions WHERE hindsight_digest IS NOT NULL)
                AND NOT EXISTS (SELECT 1 FROM hindsight_outbox)
                AND NOT EXISTS (SELECT 1 FROM hindsight_ticket_feed)
                AND NOT EXISTS (SELECT 1 FROM hindsight_ticket_sources WHERE generation != delivered OR attempts != 0)
        """).fetchone()[0]
        if not prepared:
            raise RuntimeError(
                "Knowledge transfer required before upgrade. Keep the existing installation and backup; "
                "prepare a stopped copy with knowledge-transfer-v1 as described in "
                "NATIVE_DEPLOYMENT.md#upgrade-an-older-installation, then start with the verified copy."
            )
    return current


def migrate(conn: sqlite3.Connection) -> int:
    """Draai openstaande migraties. Geeft de nieuwe schema-versie terug."""
    current = _check_knowledge_upgrade(conn)
    pending = [(version, sql) for version, sql in _migration_files() if version > current]
    if not pending:
        return current

    # Historical migrations need these callbacks while replaying the old schema.
    # This release performs no external source moves and starts no external store.
    conn.create_function("legacy_wiki_configured", 0, lambda: False)
    conn.create_function("verified_storage_move", 2, lambda _table, _identifier: False)
    statements = ["BEGIN IMMEDIATE;"]
    for version, sql in pending:
        # The legacy installation already shipped the coordination column under
        # its schema 84. A prepared copy of that installation must retain it.
        if version == 88 and conn.execute(
            "SELECT 1 FROM pragma_table_info('items') WHERE name = 'coordination_only'"
        ).fetchone():
            continue
        # Bestaande scripts hebben soms hun eigen buitenste transactie.
        statements.append(re.sub(r"(?im)^\s*(?:BEGIN IMMEDIATE|COMMIT);[^\S\n]*$", "", sql))
    statements.extend([f"PRAGMA user_version = {pending[-1][0]};", "COMMIT;"])
    try:
        conn.executescript("\n".join(statements))
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return pending[-1][0]


def init_db(db_path: str | Path) -> sqlite3.Connection:
    """Open een connectie en draai migraties. Handig eenregelig startpunt."""
    path = Path(db_path)
    if path.is_file():
        # Reject unprepared copies before opening them for writes or changing
        # their journal mode.
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as reader:
            _check_knowledge_upgrade(reader)
    conn = connect(db_path)
    try:
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn
