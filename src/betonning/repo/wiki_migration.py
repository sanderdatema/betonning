"""Bounded reads for migrating original pages and immutable revision snapshots."""

from __future__ import annotations

import hashlib
import json

from .. import db, hindsight
from ..outbound import outbound
from . import wiki


def source_rows(conn, history, after=0, limit=-1):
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
    return rows.fetchall()


def batch(conn, history, after, limit):
    result = []
    for row in source_rows(conn, history, after, limit):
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
        if recovery_receipt(conn) is not None:
            raise ValueError(outbound("wiki.cutover_offline_return"))
        _activate_local(conn)


def _activate_local(conn):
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


def recovery_queues(conn):
    from ..hindsight_tickets import _ELIGIBLE

    return dict(conn.execute(
        f"""SELECT
            (SELECT count(*) FROM hindsight_outbox) AS wiki_outbox,
            (SELECT count(*) FROM hindsight_ticket_sources h LEFT JOIN ({_ELIGIBLE}) e
             ON h.project_id=e.project_id AND h.item_id=e.id
             WHERE h.generation != h.delivered OR h.attempts != 0 OR e.id IS NULL) AS ticket_deliveries,
            (SELECT count(*) FROM wiki_proposals WHERE status='pending') AS pending_proposals"""
    ).fetchone())


def recovery_ticket_ref(conn, project_id, item_id):
    from ..hindsight_tickets import _ELIGIBLE

    row = conn.execute(
        f"SELECT key,seq FROM ({_ELIGIBLE}) WHERE project_id=? AND id=?",
        (project_id, item_id),
    ).fetchone()
    return f"{row['key']}-{row['seq']}" if row else None


def recovery_projects(conn):
    return {str(row["id"]): (row["key"], row["archived_at"]) for row in conn.execute(
        "SELECT id,key,archived_at FROM projects ORDER BY id"
    )}


class RecoveryError(ValueError):
    """Fixed diagnostic codes safe for recovery CLI output."""


def recover_sources(conn, expected):
    """Compare every managed ID and hydrate exact bytes inside the caller's write transaction."""
    for history in (False, True):
        table = "wiki_revisions" if history else "wiki_pages"
        rows = source_rows(conn, history)
        if {row["id"] for row in rows} != expected[history].keys():
            raise RecoveryError("managed_inventory_changed")
        for raw in rows:
            _, _, source, allow_dashboard = expected[history][raw["id"]]
            body_hash = hashlib.sha256(source["body_md"].encode()).hexdigest()
            if raw["hindsight_digest"] is None:
                if raw["body_md"] != source["body_md"]:
                    raise RecoveryError("managed_body_changed")
            elif raw["hindsight_digest"] == body_hash or allow_dashboard == raw["hindsight_digest"]:
                _move_body(conn, table, raw["id"], source["body_md"], None)
            else:
                raise RecoveryError("managed_digest_changed")


        # Read back with the API serializers after all body moves for this table.
        for raw in source_rows(conn, history):
            scope, project_id, source, _ = expected[history][raw["id"]]
            rendered = (wiki.serialize_revision(raw, include_body=True) if history else wiki.serialize(raw))
            if (raw["scope"] or "global", raw["project_id"], rendered) != (scope, project_id, source):
                raise RecoveryError("managed_identity_changed")


def recovery_receipt(conn):
    row = conn.execute("SELECT installation,tenant,manifest_sha256,phase FROM wiki_recovery").fetchone()
    return tuple(row) if row else None


def recover_local(conn, expected, *, pin, dry_run, verify):
    """Make hydration, verification and the storage flip one write transaction."""
    class DryRun(Exception):
        pass

    try:
        with db.transaction(conn):
            receipt = recovery_receipt(conn)
            if receipt is not None:
                if receipt != (*pin, "local") or not wiki.is_local(conn):
                    raise RecoveryError("different_recovery_already_recorded")
                saved = conn.execute("SELECT records_json FROM wiki_recovery").fetchone()[0]
                return "already-local", json.loads(saved)
            # A copy already storing local bodies needs the same source and
            # disposition verification before the final schema upgrade.
            if any(recovery_queues(conn).values()):
                raise RecoveryError("recovery_queues_not_empty")
            recover_sources(conn, expected)
            records = verify()
            _activate_local(conn)
            conn.execute("INSERT INTO wiki_recovery VALUES(1,?,?,?,'local',?)",
                         (*pin, json.dumps(records, ensure_ascii=False)))
            if dry_run:
                raise DryRun
    except DryRun:
        return "verified", records
    return "local", records


def recovery_return(conn, pin, *, to_local):
    """Rehearse legacy reads offline, retaining all changes since activation."""
    with db.transaction(conn):
        receipt = recovery_receipt(conn)
        if receipt is None or receipt[:3] != pin or wiki.is_local(conn) != (receipt[3] == "local"):
            raise RecoveryError("no_matching_recovery")
        if conn.execute(
            """SELECT 1 FROM wiki_pages WHERE hindsight_digest IS NOT NULL
               UNION ALL SELECT 1 FROM wiki_revisions WHERE hindsight_digest IS NOT NULL
               UNION ALL SELECT 1 FROM hindsight_outbox LIMIT 1"""
        ).fetchone():
            raise RecoveryError("offline_return_requires_complete_local_sources")
        phase = "local" if to_local else "offline-legacy"
        conn.execute("DELETE FROM hindsight_ticket_feed")
        conn.execute("UPDATE wiki_storage SET mode=? WHERE id=1", ("local" if to_local else "hindsight",))
        conn.execute("UPDATE wiki_recovery SET phase=? WHERE id=1", (phase,))
        return phase
