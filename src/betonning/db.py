"""SQLite-connectie, PRAGMA's en migratierunner.

Eén serverproces schrijft; WAL + busy_timeout zorgen dat lezers nooit blokkeren.
Migraties zijn genummerde .sql-bestanden in migrations/; de runner draait alles
met een hoger nummer dan de huidige PRAGMA user_version en zet die bij.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

from .config import env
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


class _Connection(sqlite3.Connection):
    storage_move: tuple[str, int] | None = None

    def verifies_storage_move(self, table: str, identifier: int) -> bool:
        return self.storage_move == (table, identifier)


@contextmanager
def verified_storage_move(conn: sqlite3.Connection, table: str, identifier: int) -> Iterator[None]:
    # The callback stays registered while FTS5 holds prepared statements.
    assert isinstance(conn, _Connection)
    previous = conn.storage_move
    conn.storage_move = table, identifier
    try:
        yield
    finally:
        conn.storage_move = previous


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open een connectie met de juiste PRAGMA's en Row-factory."""
    conn = sqlite3.connect(
        str(db_path),
        check_same_thread=False,
        factory=_Connection,
        isolation_level=None,  # autocommit; we beheren transacties expliciet
    )
    conn.create_function("verified_storage_move", 2, conn.verifies_storage_move)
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


def migrate(conn: sqlite3.Connection) -> int:
    """Draai openstaande migraties. Geeft de nieuwe schema-versie terug."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    target = current
    # A configured upgrade may depend on dashboard-only sources invisible to SQLite.
    conn.create_function("legacy_wiki_configured", 0,
                         lambda: current >= 60 and bool(env("HEGEMONE_HINDSIGHT_URL")))
    for version, sql in _migration_files():
        if version <= current:
            continue
        # Bestaande scripts hebben soms hun eigen buitenste transactie. De
        # runner neemt die over zodat ook de versiemarkering erbij hoort.
        sql = re.sub(r"(?im)^\s*(?:BEGIN IMMEDIATE|COMMIT);[^\S\n]*$", "", sql)
        try:
            conn.executescript(
                f"BEGIN IMMEDIATE;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
            )
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        target = version
    return target


def init_db(db_path: str | Path) -> sqlite3.Connection:
    """Open een connectie en draai migraties. Handig eenregelig startpunt."""
    conn = connect(db_path)
    migrate(conn)
    return conn
