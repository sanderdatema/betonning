"""Project-scoped learning from completed tickets and removal of retired sources."""

from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from pathlib import Path
import logging
import sqlite3

from . import db, hindsight
from .config import env
from .llm import clamp, fenced
from .outbound import outbound
from .repo import items, llm_usage, states, wiki

log = logging.getLogger(__name__)

DEFAULT_DEBOUNCE_SECONDS = 300
DEFAULT_INTERVAL_SECONDS = 60

# Resolve the current project and closed-state group for every read and delivery.
_ELIGIBLE = f"""
SELECT i.id,i.project_id,p.key,i.seq,i.title,i.description_md,i.created_at
FROM items i JOIN projects p ON p.id=i.project_id JOIN states s ON s.id=i.state_id
WHERE i.archived_at IS NULL AND p.archived_at IS NULL AND p.wiki_compile_enabled=1
  AND {items.task_sql("i")}
  AND {states.state_closed_sql("s")}
"""


def _source(conn, item):
    ref = f"{item['key']}-{item['seq']}"
    comments = conn.execute(
        "SELECT id,body_md,answer_text,answer_option_index,question_options,withdrawn_at "
        "FROM comments WHERE item_id=? ORDER BY created_at DESC,id DESC LIMIT 30",
        (item["id"],),
    ).fetchall()
    lines = []
    for c in reversed(comments):
        line = f"[{c['id']}] {c['body_md']}"
        if c["withdrawn_at"]:
            line += " (withdrawn)"
        elif c["answer_text"]:
            line += f"\nAnswer: {c['answer_text']}"
        elif c["answer_option_index"] is not None:
            line += f"\nSelected option index: {c['answer_option_index']} in {c['question_options']}"
        lines.append(line)
    body = f"{ref} — {item['title']}\n{clamp(item['description_md'], 10000)}"
    if lines:
        body += "\n\n" + clamp("\n".join(lines), 12000)
    return {
        "id": item["id"],
        "project_id": item["project_id"],
        "ref": ref,
        "body_md": body,
        "created_at": item["created_at"],
    }


def context_source(conn, project_id, identifier, chunk=None):
    """Return currently readable ticket text; upstream fact text is never trusted here."""
    if project_id is None or env("BETONNING_WIKI_COMPILE_ENABLED", "").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None
    prefix, sep, raw = identifier.partition("-")
    if (
        prefix != "ticket"
        or not sep
        or not raw.isascii()
        or not raw.isdigit()
        or len(raw) > 19
    ):
        return None
    # A transfer between the ticket and comment reads must not expose comments
    # written in the new project. A savepoint also works inside a caller transaction.
    conn.execute("SAVEPOINT hindsight_ticket_read")
    try:
        return _excerpt(conn, project_id, raw, chunk)
    finally:
        conn.execute("RELEASE hindsight_ticket_read")


def _excerpt(conn, project_id, raw, chunk):
    item = conn.execute(
        f"SELECT e.*,h.changed_at,h.generation,h.delivered FROM ({_ELIGIBLE}) e JOIN hindsight_ticket_sources h "
        "ON h.project_id=e.project_id AND h.item_id=e.id WHERE e.project_id=? AND e.id=?",
        (project_id, raw),
    ).fetchone()
    if item is None:
        return None
    source = _source(conn, item)
    stale = item["generation"] != item["delivered"] or bool(chunk and chunk not in source["body_md"])
    if chunk and not stale:
        body = f"{source['ref']} — {item['title']}\n{chunk}"
    else:
        body = source["body_md"]
    provenance = outbound("wiki.ticket_source", ref=source["ref"], updated_at=item["changed_at"])
    if stale:
        provenance += "\n" + outbound("wiki.stale_recall")
    return fenced("ticket-source", provenance + "\n\n" + clamp(body, 1450))


def _process(conn, enabled, debounce_seconds):
    if enabled:
        conn.execute("INSERT OR IGNORE INTO hindsight_ticket_feed VALUES(1)")
    else:
        conn.execute("DELETE FROM hindsight_ticket_feed")
    # Prioritize withdrawal. Disabled installations still purge previously retained sources.
    stale = conn.execute(
        f"SELECT h.* FROM hindsight_ticket_sources h LEFT JOIN ({_ELIGIBLE}) e "
        "ON h.item_id=e.id AND h.project_id=e.project_id WHERE ?=0 OR e.id IS NULL "
        "ORDER BY h.item_id LIMIT 1",
        (int(enabled),),
    ).fetchone()
    if stale:
        hindsight.delete_document(
            hindsight.bank_id(stale["project_id"]), f"ticket-{stale['item_id']}"
        )
        conn.execute(
            "DELETE FROM hindsight_ticket_sources WHERE project_id=? AND item_id=? AND generation=?",
            (stale["project_id"], stale["item_id"], stale["generation"]),
        )
        return True
    if not enabled:
        return False
    item = conn.execute(
        f"SELECT e.*,h.generation FROM ({_ELIGIBLE}) e JOIN hindsight_ticket_sources h "
        "ON h.item_id=e.id AND h.project_id=e.project_id "
        "WHERE h.delivered<h.generation AND h.attempts<3 "
        "AND h.changed_at<=strftime('%Y-%m-%dT%H:%M:%fZ','now',?) "
        "ORDER BY h.changed_at,e.id LIMIT 1",
        (f"-{debounce_seconds} seconds",),
    ).fetchone()
    if item is None:
        return False
    key = item["project_id"], item["id"]
    with db.transaction(conn):
        generation = conn.execute(
            "SELECT generation,changed_at FROM hindsight_ticket_sources WHERE project_id=? AND item_id=?",
            key,
        ).fetchone()
        current = conn.execute(
            f"SELECT * FROM ({_ELIGIBLE}) WHERE project_id=? AND id=?", key
        ).fetchone()
        if current is None:
            return True
        source = _source(conn, current)
        source["updated_at"] = generation["changed_at"]
        generation = generation["generation"]
    bank = hindsight.bank_id(item["project_id"])
    identifier = f"ticket-{item['id']}"
    try:
        if hindsight.read_document(bank, identifier) != source:
            limit = int(env("BETONNING_WIKI_DAILY_BUDGET", "100"))
            if not llm_usage.claim(conn, "wiki-compiler", limit):
                return False
            hindsight.ensure_bank(bank)
            hindsight.write_document(bank, identifier, source)
            if hindsight.read_document(bank, identifier) != source:
                raise hindsight.HindsightUnavailable()
    except hindsight.HindsightUnavailable:
        conn.execute(
            "UPDATE hindsight_ticket_sources SET attempts=attempts+1 "
            "WHERE project_id=? AND item_id=? AND generation=?",
            (*key, generation),
        )
        raise
    conn.execute(
        "UPDATE hindsight_ticket_sources SET delivered=?,attempts=0 "
        "WHERE project_id=? AND item_id=? AND generation=?",
        (generation, *key, generation),
    )
    return True


@contextmanager
def delivery_lock(db_path):
    import fcntl

    with Path(str(Path(db_path).resolve()) + ".hindsight-tickets.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _batch(db_path, enabled, debounce_seconds):
    try:
        with delivery_lock(db_path), closing(db.connect(db_path)) as conn:
            if wiki.is_local(conn):
                return
            for _ in range(3):
                if not _process(conn, enabled(), debounce_seconds):
                    break
    except BlockingIOError:
        return


async def ticket_loop(
    db_path, stop, enabled, *, debounce_seconds=DEFAULT_DEBOUNCE_SECONDS,
    interval_seconds=DEFAULT_INTERVAL_SECONDS,
):
    while not stop.is_set():
        try:
            await asyncio.to_thread(_batch, db_path, enabled, debounce_seconds)
        except (OSError, sqlite3.Error, hindsight.HindsightUnavailable) as exc:
            log.warning(
                "Hindsight ticket synchronization pending (%s)", type(exc).__name__
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            pass
