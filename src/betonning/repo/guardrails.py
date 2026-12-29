"""Standalone and legacy task-attached guardrails, their scope, and delivery."""

from __future__ import annotations

import json
import sqlite3

from ..outbound import outbound
from . import items as items_repo
from . import projects as projects_repo

TASK_RULE_WARNING_THRESHOLD = 5


def create_rule(
    conn: sqlite3.Connection,
    *,
    project_id: int,
    title: str,
    actor_id: int,
    origin: sqlite3.Row | None = None,
) -> sqlite3.Row:
    """Reserve a project ref for a rule and capture its optional task of origin."""
    origin_id = None
    origin_ref = None
    if origin is not None:
        if origin["project_id"] != project_id or origin["item_type"] != "task":
            raise ValueError("A guardrail must originate from a task in the same project")
        project = conn.execute(
            "SELECT key FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        origin_id = origin["id"]
        origin_ref = f"{project['key']}-{origin['seq']}"
    seq = projects_repo.next_seq(conn, project_id)
    row = conn.execute(
        """INSERT INTO items
           (project_id, seq, title, created_by, item_type,
            guardrail_origin_id, guardrail_origin_ref)
           VALUES (?, ?, ?, ?, 'guardrail', ?, ?) RETURNING *""",
        (project_id, seq, title, actor_id, origin_id, origin_ref),
    ).fetchone()
    assert row is not None
    return row


def list_rules(conn: sqlite3.Connection, project_id: int) -> list[sqlite3.Row]:
    """Return standalone guardrails in ref order, including lifted rules."""
    return conn.execute(
        "SELECT * FROM items WHERE project_id = ? AND item_type = 'guardrail' ORDER BY seq",
        (project_id,),
    ).fetchall()


def rules_for_origin(conn: sqlite3.Connection, origin: sqlite3.Row) -> list[sqlite3.Row]:
    """Resolve legacy task-addressed operations only in the task's current project."""
    return conn.execute(
        """SELECT * FROM items
           WHERE project_id = ? AND guardrail_origin_id = ?
           ORDER BY seq""",
        (origin["project_id"], origin["id"]),
    ).fetchall()


def is_active(item: sqlite3.Row) -> bool:
    """The row-level counterpart of the shared delivery predicate."""
    return (
        item["guardrail_md"] is not None
        and item["guardrail_lifted_at"] is None
        and item["archived_at"] is None
    )


def status(item: sqlite3.Row, *, has_proposal: bool) -> str | None:
    """Report the current rule status separately from any pending change."""
    if item["guardrail_md"] is not None:
        return "active" if item["guardrail_lifted_at"] is None else "lifted"
    return "concept" if has_proposal else None


def set_guardrail(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    text: str,
    review_by: str,
    set_by: int | None,
) -> None:
    """Zet (of wijzig) de guardrail van een ticket.

    Wist `guardrail_lifted_at` — opnieuw activeren na opheffen moet kunnen — en
    `guardrail_review_asked_at`: een nieuwe reviewdatum is een nieuwe reviewklok,
    en de finder in `triage_worker` gebruikt die marker als enige her-vraag-poort.

    Raakt `items.updated_at` bewust NIET (eigen UPDATE, niet via
    `items_repo.update`): een guardrail is metadata over hóé je met het ticket
    omgaat, geen inhoudelijke wijziging, en zou het ticket anders naar de top van
    "Laatst gewijzigd" duwen. Precedent: `add_label`.
    """
    conn.execute(
        "UPDATE items SET guardrail_md = ?, guardrail_review_by = ?, "
        "guardrail_set_by = ?, "
        "guardrail_set_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), "
        "guardrail_lifted_at = NULL, guardrail_review_asked_at = NULL "
        "WHERE id = ?",
        (text, review_by, set_by, item_id),
    )


def lift(conn: sqlite3.Connection, item_id: int) -> None:
    """Hef de guardrail op. De tekst blijft staan (historie); bezorging stopt
    meteen, want die hangt aan `GUARDRAIL_ACTIVE`. Idempotent."""
    conn.execute(
        "UPDATE items SET guardrail_lifted_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
        "WHERE id = ? AND guardrail_lifted_at IS NULL",
        (item_id,),
    )


def _scope_kind(label_ids: list[int] | None, scope_kind: str | None) -> str:
    if scope_kind is None:
        return "labels" if label_ids else "project"
    if scope_kind == "project" and label_ids:
        raise ValueError("Project-wide guardrails cannot have scope labels")
    return scope_kind


def set_scope(
    conn: sqlite3.Connection,
    item_id: int,
    label_ids: list[int],
    *,
    scope_kind: str | None = None,
) -> None:
    """Replace the rule scope while preserving an explicitly empty label scope."""
    conn.execute(
        "UPDATE items SET guardrail_scope_kind = ? WHERE id = ?",
        (_scope_kind(label_ids, scope_kind), item_id),
    )
    conn.execute("DELETE FROM item_guardrail_labels WHERE item_id = ?", (item_id,))
    for lid in label_ids:
        conn.execute(
            "INSERT INTO item_guardrail_labels (item_id, label_id) VALUES (?, ?)",
            (item_id, lid),
        )


def scope_labels(conn: sqlite3.Connection, item_id: int) -> list[str]:
    """Return the remaining scope labels in name order."""
    rows = conn.execute(
        "SELECT l.name FROM item_guardrail_labels g "
        "JOIN labels l ON l.id = g.label_id "
        "WHERE g.item_id = ? ORDER BY l.name",
        (item_id,),
    ).fetchall()
    return [r["name"] for r in rows]


def scope_label_ids(conn: sqlite3.Connection, item_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT label_id FROM item_guardrail_labels WHERE item_id = ? ORDER BY label_id",
        (item_id,),
    ).fetchall()
    return [row["label_id"] for row in rows]


# --- Concept-voorstellen (BETON-422) ---------------------------------------
#
# Een agent zet nooit rechtstreeks een guardrail. Zijn voorstel — nieuw zetten
# (`kind='set'`) of opheffen (`kind='lift'`) — staat als CONCEPT naast de
# actieve versie in `item_guardrail_proposals`. Tot een mens het goedkeurt
# verandert er niets aan de actieve versie: `GUARDRAIL_ACTIVE` kijkt alleen naar
# de `items.guardrail_*`-kolommen en raakt deze tabel nooit aan.
#
# Eén slot per ticket (`item_id` is PK): een nieuw voorstel overschrijft het
# openstaande. Onschadelijk, want de actieve versie blijft gelden.


def propose(
    conn: sqlite3.Connection,
    item_id: int,
    *,
    kind: str,
    text: str | None = None,
    review_by: str | None = None,
    reason: str | None = None,
    proposed_by: int | None,
    label_ids: list[int] | None = None,
    scope_kind: str | None = None,
) -> None:
    """Zet (of vervang) het concept van een ticket.

    Eerst DELETE, dan INSERT: de scope-rijen hangen via een cascade aan het
    voorstel, dus zo erft een nieuw concept nooit stil de scope van het vorige.
    Raakt `items` niet aan — dus ook `items.updated_at` niet, net als
    `set_guardrail`.
    """
    scope_kind = _scope_kind(label_ids, scope_kind)
    previous = proposal(conn, item_id)
    delete_proposal(conn, item_id)
    conn.execute(
        "INSERT INTO item_guardrail_proposals "
        "(item_id, kind, guardrail_md, review_by, reason, proposed_by, proposed_at, scope_kind) "
        "VALUES (?, ?, ?, ?, ?, ?, MAX(strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), "
        "COALESCE(strftime('%Y-%m-%dT%H:%M:%fZ', ?, '+0.001 seconds'), '')), ?)",
        (item_id, kind, text, review_by, reason, proposed_by,
         previous["proposed_at"] if previous is not None else None, scope_kind),
    )
    for lid in label_ids or []:
        conn.execute(
            "INSERT INTO item_guardrail_proposal_labels (item_id, label_id) "
            "VALUES (?, ?)",
            (item_id, lid),
        )


def proposal(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row | None:
    """Het openstaande concept van dit ticket, of None."""
    return conn.execute(
        "SELECT * FROM item_guardrail_proposals WHERE item_id = ?", (item_id,)
    ).fetchone()


def proposal_scope_labels(conn: sqlite3.Connection, item_id: int) -> list[str]:
    """Return the remaining proposed scope labels in name order."""
    rows = conn.execute(
        "SELECT l.name FROM item_guardrail_proposal_labels g "
        "JOIN labels l ON l.id = g.label_id "
        "WHERE g.item_id = ? ORDER BY l.name",
        (item_id,),
    ).fetchall()
    return [r["name"] for r in rows]


def proposal_scope_label_ids(conn: sqlite3.Connection, item_id: int) -> list[int]:
    """De voorgestelde scope als label-ids — wat `set_scope` bij goedkeuren
    nodig heeft."""
    rows = conn.execute(
        "SELECT label_id FROM item_guardrail_proposal_labels WHERE item_id = ? "
        "ORDER BY label_id",
        (item_id,),
    ).fetchall()
    return [r["label_id"] for r in rows]


def delete_proposal(conn: sqlite3.Connection, item_id: int) -> None:
    """Wis het concept (goedgekeurd of afgewezen). De scope-rijen gaan mee via
    de cascade. Idempotent."""
    conn.execute("DELETE FROM item_guardrail_proposals WHERE item_id = ?", (item_id,))


def project_wide_count(conn: sqlite3.Connection, project_id: int) -> int:
    """Aantal actieve projectbrede (ongescopede) guardrails in dit project.

    Voedt het plafond. Een gearchiveerd ticket telt niet mee — dat zit in
    `GUARDRAIL_ACTIVE` — zodat archiveren de plek vrijgeeft. Een gearchiveerd
    PROJECT valt eveneens af (`LIVE_PROJECT`, BETON-413): daar valt niets meer
    te bewaken, en hetzelfde filter geldt voor de andere drie guardrail-reads."""
    row = conn.execute(
        f"""SELECT COUNT(*) AS n FROM items i
            JOIN projects p ON p.id = i.project_id
            WHERE i.project_id = ?
              AND {items_repo.LIVE_PROJECT}
              AND {items_repo.guardrail_active_sql("i")}
              AND i.guardrail_scope_kind = 'project'""",
        (project_id,),
    ).fetchone()
    return int(row["n"] or 0)


def _scope_matches(task_id: str) -> str:
    """Shared by agent delivery and the reverse lookup in the interface."""
    return f"""(i.guardrail_scope_kind = 'project'
                OR (i.guardrail_scope_kind = 'labels' AND EXISTS (
                    SELECT 1 FROM item_guardrail_labels g
                    JOIN item_labels il ON il.label_id = g.label_id
                    WHERE g.item_id = i.id AND il.item_id = {task_id}
                )))"""


def matching_tasks(conn: sqlite3.Connection, project_id: int, *, rule_id: int | None = None) -> dict:
    """Return one row per matching task. The overview previews five per rule."""
    where = "AND i.id = ?" if rule_id is not None else ""
    rows = conn.execute(
        f"""WITH matches AS (
            SELECT i.id AS rule_id, p.key || '-' || t.seq AS ref, t.title,
                   row_number() OVER (PARTITION BY i.id ORDER BY t.seq) AS position,
                   count(*) OVER (PARTITION BY i.id) AS total
            FROM items i JOIN projects p ON p.id=i.project_id
            JOIN items t ON t.project_id=i.project_id AND {items_repo.task_sql("t")}
            WHERE i.project_id=? {where} AND i.item_type='guardrail'
              AND {items_repo.LIVE_PROJECT} AND {items_repo.guardrail_active_sql("i")}
              AND t.archived_at IS NULL AND {_scope_matches("t.id")}
        )
        SELECT * FROM matches {"WHERE position <= 5" if rule_id is None else ""}
        ORDER BY rule_id, position""",
        (project_id, rule_id) if rule_id is not None else (project_id,),
    )
    result: dict[int, dict] = {}
    for row in rows:
        entry = result.setdefault(row["rule_id"], {"count": row["total"], "tasks": []})
        entry["tasks"].append({"ref": row["ref"], "title": row["title"]})
    return result


def _delivery_rules(
    conn: sqlite3.Connection, project_id: int, item_id: int | None,
    *, draft_labels: tuple[str, ...] | None = None, limit: int = -1,
) -> list[dict]:
    scope_sql = _scope_matches("?")
    scope_value: int | str | None = item_id
    if draft_labels is not None:
        scope_sql = """(i.guardrail_scope_kind = 'project'
            OR (i.guardrail_scope_kind = 'labels' AND EXISTS (
                SELECT 1 FROM item_guardrail_labels g
                JOIN labels l ON l.id = g.label_id AND l.project_id = i.project_id
                JOIN json_each(?) draft ON l.name = draft.value COLLATE NOCASE
                WHERE g.item_id = i.id
            )))"""
        scope_value = json.dumps(draft_labels)
    rows = conn.execute(
        f"""SELECT i.id, p.key || '-' || i.seq AS ref, i.title, i.guardrail_md,
                   i.guardrail_scope_kind AS scope_kind,
                   i.guardrail_review_by AS review_by
            FROM items i
            JOIN projects p ON p.id = i.project_id
            WHERE i.project_id = ?
              AND {items_repo.LIVE_PROJECT}
              AND {items_repo.guardrail_active_sql("i")}
              AND {scope_sql}
            ORDER BY i.guardrail_scope_kind DESC, i.guardrail_set_at, i.id
            LIMIT ?""",
        (project_id, scope_value, limit),
    ).fetchall()
    return [
        {
            "ref": r["ref"],
            "title": r["title"],
            "scope": scope_labels(conn, r["id"]) if r["scope_kind"] == "labels" else [],
            "scope_kind": r["scope_kind"],
            "guardrail_md": r["guardrail_md"],
            "review_by": r["review_by"],
        }
        for r in rows
    ]


def project_wide(conn: sqlite3.Connection, project_id: int) -> list[dict]:
    """Return all active project-wide rules."""
    return _delivery_rules(conn, project_id, None)


def for_draft(
    conn: sqlite3.Connection, project_id: int, labels: tuple[str, ...], *, limit: int,
) -> list[dict]:
    """Resolve active binding rules from a draft's explicit project labels."""
    return _delivery_rules(conn, project_id, None, draft_labels=labels, limit=limit)


def delivery_context(
    conn: sqlite3.Connection, project_id: int | None, *, item_id: int | None = None,
) -> dict:
    """Return the full binding rule list and a warning when task scope exceeds five."""
    rules = [] if project_id is None else _delivery_rules(conn, project_id, item_id)
    warning = None
    if item_id is not None and len(rules) > TASK_RULE_WARNING_THRESHOLD:
        warning = outbound("guardrails.warning", count=len(rules))
    return {"applicable_guardrails": rules, "guardrails_warning": warning}


def applicable_for_item(conn: sqlite3.Connection, item_id: int) -> list[dict]:
    """Return the legacy list of matching label rules from other tickets."""
    item = conn.execute(
        "SELECT i.project_id, p.key || '-' || i.seq AS ref "
        "FROM items i JOIN projects p ON p.id = i.project_id WHERE i.id = ?",
        (item_id,),
    ).fetchone()
    if item is None:
        return []
    return [
        rule for rule in _delivery_rules(conn, item["project_id"], item_id)
        if rule["scope_kind"] == "labels" and rule["ref"] != item["ref"]
    ]
