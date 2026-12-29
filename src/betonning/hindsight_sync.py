"""Deliver committed wiki mutations to Hindsight in commit order."""

from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import json
import logging
from pathlib import Path
import sqlite3

from . import db, hindsight
from .repo import wiki

log = logging.getLogger(__name__)


def deliver_next(db_path: str | Path) -> bool:
    """Process one entry. A process crash releases the lock and leaves unacknowledged work."""
    import fcntl

    lock_path = Path(str(Path(db_path).resolve()) + ".hindsight.lock")
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False

        with closing(db.connect(db_path)) as conn:
            if wiki.is_local(conn):
                return False
            job = conn.execute("SELECT * FROM hindsight_outbox ORDER BY id LIMIT 1").fetchone()
            if job is None:
                return False
            bank = hindsight.bank_id(job["project_id"], history=bool(job["history"]))
            identifier = job["document_id"]
            source = None
            if job["operation"] == "delete":
                hindsight.delete_document(bank, identifier)
            else:
                source = json.loads(job["payload"])
                existing = hindsight.read_document(bank, identifier)
                if existing != source:
                    if existing is None:
                        hindsight.ensure_bank(bank)
                    hindsight.write_document(bank, identifier, source)
                    if hindsight.read_document(bank, identifier) != source:
                        raise hindsight.HindsightUnavailable()

            # No SQLite write lock is held during inference or request retries.
            with db.transaction(conn):
                if source is not None:
                    _compact(conn, job, source)
                conn.execute("DELETE FROM hindsight_outbox WHERE id=?", (job["id"],))
            return True


def _compact(conn, job, source):
    # A later edit, deletion or reuse of this identifier may have committed while
    # inference was running. Only the last queued version can be marked delivered.
    newer = conn.execute(
        "SELECT 1 FROM hindsight_outbox WHERE id>? AND project_id IS ? "
        "AND history=? AND document_id=? LIMIT 1",
        (job["id"], job["project_id"], job["history"], job["document_id"]),
    ).fetchone()
    if newer:
        return
    table = "wiki_revisions" if job["history"] else "wiki_pages"
    digest = hashlib.sha256(source["body_md"].encode()).hexdigest()
    conn.execute(
        f"UPDATE {table} SET body_md='', hindsight_digest=? "
        "WHERE id=? AND title=? AND body_md IN ('', ?) AND hindsight_digest IS NULL",
        (digest, source["id"], source["title"], source["body_md"]),
    )


async def sync_loop(db_path: str | Path, stop: asyncio.Event) -> None:
    while not stop.is_set():
        delay = 2
        try:
            if await asyncio.to_thread(deliver_next, db_path):
                continue
        except (hindsight.HindsightUnavailable, OSError, sqlite3.Error, ValueError, KeyError) as exc:
            # Source text, connection data and upstream error bodies can be private.
            log.warning("Hindsight delivery pending (%s); retrying", type(exc).__name__)
            delay = 30
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
