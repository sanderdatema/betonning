"""Bounded reads for migrating original pages and immutable revision snapshots."""

from __future__ import annotations

import hashlib

from .. import db, hindsight
from ..outbound import outbound
from . import wiki


def batch(conn, history, after, limit):
    if history:
        rows = conn.execute(
            """SELECT r.*, w.project_id, p.key AS scope, u.handle AS author_handle
               FROM wiki_revisions r JOIN wiki_pages w ON w.id=r.page_id
               LEFT JOIN projects p ON p.id=w.project_id
               LEFT JOIN users u ON u.id=r.author_id
               WHERE r.id>? ORDER BY r.id LIMIT ?""", (after, limit),
        )
    else:
        rows = conn.execute(
            """SELECT w.*, p.key AS scope FROM wiki_pages w LEFT JOIN projects p ON p.id=w.project_id
               WHERE w.id>? ORDER BY w.id LIMIT ?""", (after, limit),
        )
    result = []
    for row in rows.fetchall():
        project_id = row["project_id"]
        if project_id is not None and row["scope"] is None:
            raise ValueError("Orphaned project scope.")
        if conn.execute(
            "SELECT 1 FROM hindsight_outbox WHERE document_id=? LIMIT 1",
            (hindsight.document_id(row, history=history),),
        ).fetchone():
            raise ValueError("Pending source write.")
        original = wiki._original(row, project_id, history=history) if row["hindsight_digest"] else row
        if original is None:
            raise ValueError("Missing source.")
        public = wiki.serialize_revision(original, include_body=True) if history else wiki.serialize(original)
        result.append({"scope": row["scope"] or "global", "project_id": project_id,
                       "history": history, "row": public})
    return result


def _move_body(conn, table, identifier, body, digest):
    # Permit precisely this row during the verified storage update and its length trigger.
    with db.verified_storage_move(conn, table, identifier):
        conn.execute(f"UPDATE {table} SET body_md=?,hindsight_digest=? WHERE id=?",
                     (body, digest, identifier))


def finalize(conn, history, identifier, expected, *, rehydrate=False):
    # Verify the entire source document, including protected status and provenance.
    entries = batch(conn, history, identifier - 1, 1)
    if not entries or entries[0]["row"]["id"] != identifier:
        raise ValueError("Missing source.")
    entry = entries[0]
    row = entry["row"]
    bank = hindsight.bank_id(entry["project_id"], history=history)
    document = hindsight.document_id(row, history=history)
    if hindsight.read_document(bank, document) != row:
        raise ValueError("Remote source differs.")
    digest = hashlib.sha256(row["body_md"].encode()).hexdigest()
    if digest != expected:
        raise ValueError("Snapshot digest differs.")
    table = "wiki_revisions" if history else "wiki_pages"
    with db.transaction(conn):
        if wiki.is_local(conn):
            raise ValueError("This installation already uses local knowledge storage.")
        raw = conn.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
        if raw is None or raw["title"] != row["title"]:
            raise ValueError("Source changed.")
        if conn.execute("SELECT 1 FROM hindsight_outbox WHERE document_id=? LIMIT 1", (document,)).fetchone():
            raise ValueError("Pending source write.")
        if rehydrate:
            if raw["hindsight_digest"] == digest:
                _move_body(conn, table, identifier, row["body_md"], None)
            elif raw["hindsight_digest"] is not None or raw["body_md"] != row["body_md"]:
                raise ValueError("Source changed.")
            return
        if raw["hindsight_digest"] == digest:
            return
        if raw["hindsight_digest"] is not None or raw["body_md"] != row["body_md"]:
            raise ValueError("Source changed.")
        if not history and wiki.serialize(raw) != row:
            raise ValueError("Page metadata changed.")
        _move_body(conn, table, identifier, "", digest)


def activate_local(conn):
    """Switch only when the managed sources and pending writes are reconciled."""
    with db.transaction(conn):
        if wiki.is_local(conn):
            return
        blockers = conn.execute(
            """SELECT
                (SELECT count(*) FROM wiki_pages WHERE hindsight_digest IS NOT NULL) AS pages,
                (SELECT count(*) FROM wiki_revisions WHERE hindsight_digest IS NOT NULL) AS revisions,
                (SELECT count(*) FROM hindsight_outbox) AS writes,
                (SELECT count(*) FROM hindsight_ticket_sources WHERE generation != delivered) AS tickets"""
        ).fetchone()
        if any(blockers):
            raise ValueError(outbound("wiki.cutover_incomplete", **dict(blockers)))
        conn.execute("DELETE FROM hindsight_ticket_feed")
        conn.execute("UPDATE wiki_storage SET mode='local' WHERE id=1")
