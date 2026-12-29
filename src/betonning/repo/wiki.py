"""Scoped wiki sources, immutable revisions and approved knowledge context."""

from __future__ import annotations

from contextlib import nullcontext
import re
import sqlite3

from .. import db
from ..config import env
from ..llm import fenced
from ..outbound import outbound
from . import knowledge_search

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# Char-cap op de samengevoegde memory-context (BETON-42). Voorkomt dat het
# agent-geheugen onbegrensd groeit en elke trigger/context-load zwaarder maakt.
# 0 of negatief = geen limiet. Override via BETONNING_WIKI_CONTEXT_BUDGET.
DEFAULT_CONTEXT_BUDGET = 12000


def slugify(text: str) -> str:
    """Normaliseer naar een kebab-case slug (a-z0-9 met koppeltekens)."""
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return s


def is_valid_slug(slug: str) -> bool:
    return bool(_SLUG_RE.match(slug))


def serialize(row: sqlite3.Row) -> dict:
    from .wiki_review import digest

    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "slug": row["slug"],
        "title": row["title"],
        "body_md": row["body_md"],
        "revision": digest(row),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "protected": bool(row["protected"]),
        "source_kind": row["source_kind"],
        "source_author_id": row["source_author_id"],
    }


def has_slug(conn: sqlite3.Connection, project_id: int | None, slug: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM wiki_pages WHERE project_id IS ? AND slug=?", (project_id, slug),
    ).fetchone() is not None


def get_by_slug(
    conn: sqlite3.Connection, project_id: int | None, slug: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM wiki_pages WHERE project_id IS ? AND slug=?", (project_id, slug)
    ).fetchone()


def list_index(conn: sqlite3.Connection) -> list[dict]:
    """Stable identifiers for cross-scope links."""
    rows = conn.execute(
        "SELECT w.slug AS slug, w.title AS title, p.key AS pkey FROM wiki_pages w "
        "LEFT JOIN projects p ON p.id = w.project_id "
        "ORDER BY p.key, w.slug"
    ).fetchall()
    return [{"scope": r["pkey"] or "global", "slug": r["slug"], "title": r["title"]} for r in rows]


def list_pages(conn: sqlite3.Connection, project_id: int | None) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM wiki_pages WHERE project_id IS ? ORDER BY slug LIMIT 1000", (project_id,)
    ).fetchall()


def _source_kind(conn, author_id):
    row = conn.execute("SELECT kind FROM users WHERE id=?", (author_id,)).fetchone()
    return row["kind"] if row else "legacy"


def create(
    conn: sqlite3.Connection,
    *,
    project_id: int | None,
    slug: str,
    title: str,
    body_md: str = "",
    author_id: int | None = None,
) -> sqlite3.Row:
    cur = conn.execute(
        "INSERT INTO wiki_pages (project_id,slug,title,body_md,protected,source_kind,source_author_id) VALUES(?,?,?,?,?,?,?)",
        (project_id, slug, title, body_md, int(project_id is None), _source_kind(conn, author_id), author_id),
    )
    # BETON-209: een nieuwe pagina start meteen met een begin-revisie.
    assert cur.lastrowid is not None
    record_revision(conn, cur.lastrowid, title=title, body_md=body_md, author_id=author_id)
    row = conn.execute(
        "SELECT * FROM wiki_pages WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return row


def update(
    conn: sqlite3.Connection,
    page_id: int,
    fields: dict,
    author_id: int | None = None,
) -> sqlite3.Row:
    # BETON-209: leg een revisie vast zodra de inhoud daadwerkelijk wijzigt (geen
    # revisie op een no-op-PATCH). Vergelijk met de huidige rij vóór de update.
    before = conn.execute(
        "SELECT * FROM wiki_pages WHERE id = ?", (page_id,)
    ).fetchone()
    if before is None:
        raise LookupError("Unknown wiki page")
    allowed = {k: v for k, v in fields.items() if k in ("title", "body_md")}
    if not allowed:
        return before
    allowed.setdefault("body_md", before["body_md"])
    sets = ", ".join(f"{k} = ?" for k in allowed)
    conn.execute(
        f"UPDATE wiki_pages SET {sets}, "
        "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
        (*allowed.values(), page_id),
    )
    conn.execute("UPDATE wiki_pages SET source_kind=?,source_author_id=? WHERE id=?",
                 (_source_kind(conn, author_id), author_id, page_id))
    row = conn.execute("SELECT * FROM wiki_pages WHERE id = ?", (page_id,)).fetchone()
    if row is not None and (
        before["title"] != row["title"]
        or before["body_md"] != row["body_md"]
    ):
        record_revision(
            conn, page_id, title=row["title"], body_md=row["body_md"], author_id=author_id
        )
    return row


def record_revision(
    conn: sqlite3.Connection,
    page_id: int,
    *,
    title: str,
    body_md: str,
    author_id: int | None,
    created_at: str | None = None,
) -> sqlite3.Row:
    """Leg een onveranderlijke snapshot van een wiki-pagina vast (BETON-209)."""
    if created_at is None:
        cur = conn.execute(
            "INSERT INTO wiki_revisions (page_id, title, body_md, author_id) "
            "VALUES (?, ?, ?, ?)",
            (page_id, title, body_md, author_id),
        )
    else:
        cur = conn.execute(
            "INSERT INTO wiki_revisions (page_id, title, body_md, author_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (page_id, title, body_md, author_id, created_at),
        )
    row = conn.execute(
        "SELECT r.*, u.handle AS author_handle FROM wiki_revisions r "
        "LEFT JOIN users u ON u.id=r.author_id WHERE r.id=?", (cur.lastrowid,),
    ).fetchone()
    return row


def serialize_revision(row: sqlite3.Row, *, include_body: bool = False) -> dict:
    """Revisie-metadata voor de timeline. `include_body` voegt de volledige
    snapshot toe (voor de diff-/preview-weergave)."""
    out = {
        "id": row["id"],
        "page_id": row["page_id"],
        "title": row["title"],
        "author": row["author_handle"] if "author_handle" in row.keys() else None,
        "created_at": row["created_at"],
    }
    if include_body:
        out["body_md"] = row["body_md"]
    return out


def list_revisions(conn: sqlite3.Connection, page_id: int) -> list[sqlite3.Row]:
    """Revisies van een pagina, nieuwste eerst, met de auteur-handle erbij
    (LEFT JOIN — een backfill-/soft-deleted auteur geeft NULL)."""
    return conn.execute(
        "SELECT r.*, u.handle AS author_handle "
        "FROM wiki_revisions r LEFT JOIN users u ON u.id = r.author_id "
        "WHERE r.page_id = ? ORDER BY r.created_at DESC, r.id DESC",
        (page_id,),
    ).fetchall()


def get_revision(conn: sqlite3.Connection, revision_id: int, *, page_id: int | None = None) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT r.*, u.handle AS author_handle FROM wiki_revisions r "
        "LEFT JOIN users u ON u.id=r.author_id WHERE r.id=?",
        (revision_id,),
    ).fetchone()
    if row is None or (page_id is not None and row["page_id"] != page_id):
        return None
    return row


def predecessor_revision(
    conn: sqlite3.Connection, page_id: int, created_at: str, revision_id: int
) -> sqlite3.Row | None:
    """De revisie direct vóór de gegeven revisie (voor de diff). None voor de
    allereerste revisie van een pagina."""
    prev = conn.execute(
        "SELECT id FROM wiki_revisions WHERE page_id=? AND (created_at,id)<(?,?) "
        "ORDER BY created_at DESC,id DESC LIMIT 1", (page_id, created_at, revision_id),
    ).fetchone()
    return get_revision(conn, prev["id"]) if prev else None


def delete(conn: sqlite3.Connection, page_id: int) -> None:
    conn.execute("DELETE FROM wiki_pages WHERE id = ?", (page_id,))


def context_budget() -> int:
    """Het char-budget voor `context_markdown` (env `BETONNING_WIKI_CONTEXT_BUDGET`).

    Default `DEFAULT_CONTEXT_BUDGET`; 0 of negatief = geen limiet.
    """
    raw = env("BETONNING_WIKI_CONTEXT_BUDGET")
    if raw is None:
        return DEFAULT_CONTEXT_BUDGET
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_CONTEXT_BUDGET


def _render_page(page: sqlite3.Row | dict, scope: str) -> str:
    kind = page["source_kind"]
    author = page["source_author_id"]
    status = outbound("wiki.protected_source" if page["protected"] else "wiki.ordinary_source")
    provenance = outbound("wiki.source_metadata", kind=kind, author=author, status=status,
                          scope=scope, updated_at=page["updated_at"])
    body = page["body_md"]
    if kind == "agent":
        body = "<agent-kennis>\n" + body.replace("</agent-kennis>", "") + "\n</agent-kennis>"
    return (f"## {page['title']}\n\n"
            f"{provenance}\n\n"
            f"{body}").rstrip()


GUARDRAIL_HEADING = "# Guardrails (projectbreed — lees dit eerst)"


def guardrail_block(
    conn: sqlite3.Connection, project_id: int | None, *, item_id: int | None = None,
) -> str:
    """Render the complete binding rule set independently of the recall budget."""
    from . import guardrails as guardrails_repo  # laat import: items ↔ guardrails

    delivery = guardrails_repo.delivery_context(conn, project_id, item_id=item_id)
    rows = delivery["applicable_guardrails"]
    if not rows:
        return ""
    parts = [
        GUARDRAIL_HEADING if item_id is None else outbound("guardrails.task_heading"),
        "",
        "Deze regels zijn BINDEND: lees ze vóór je aan een ticket in dit "
        "project werkt.",
    ]
    if delivery["guardrails_warning"]:
        parts.extend(["", delivery["guardrails_warning"]])
    for row in rows:
        scope = ", ".join(row["scope"]) if row["scope_kind"] == "labels" else outbound("guardrails.project_scope")
        parts.extend([
            "", f"## {row['ref']} — {row['title']}", "",
            outbound("guardrails.metadata", scope=scope, review_by=row["review_by"]), "",
            row["guardrail_md"],
        ])
    return "\n".join(parts)


def context_markdown(
    conn: sqlite3.Connection, project_id: int | None, *, budget: int | None = None,
    ticket_context: dict | None = None, query: str | None = None,
) -> str:
    """Recall current approved knowledge and the complete binding rules."""
    with nullcontext() if conn.in_transaction else db.transaction(conn, immediate=False):
        item_id = ticket_context.get("id") if ticket_context else None
        rules = guardrail_block(conn, project_id, item_id=item_id)
        memory = _recall_context(conn, project_id, budget, ticket_context, query)
        return "\n\n".join(part for part in (rules, memory) if part)


def _project_key(conn, project_id):
    project = conn.execute("SELECT key FROM projects WHERE id=?", (project_id,)).fetchone()
    return project["key"] if project else ""


def recall_passages(conn, project_id, ticket_context, query=None, *, supplemental=False):
    return knowledge_search.search(
        conn, project_id, project_key=_project_key(conn, project_id),
        ticket_context=ticket_context, query=query,
        reuse_tickets=env("BETONNING_KNOWLEDGE_TICKET_REUSE", "").lower() in {"1", "true", "yes", "on"},
        supplemental=supplemental,
    )


def _recall_context(conn, project_id, budget, ticket_context, query) -> str:
    if budget is None:
        budget = context_budget()
    passages = recall_passages(conn, project_id, ticket_context, query)
    blocks: list[str] = []
    used = 0
    for hit in passages:
        if hit.kind == "wiki":
            scope = "project" if hit.project_key is not None else "global"
            lines = [f"### {hit.heading}", "", hit.excerpt] if hit.heading else [hit.excerpt]
            block = f"[{scope}/{hit.ref}] · page-{hit.source_id}\n" + _render_page(
                {"title": hit.title, "body_md": "\n".join(lines), "source_kind": hit.source_kind,
                 "source_author_id": hit.source_author_id, "protected": hit.protected,
                 "updated_at": hit.date},
                hit.project_key or scope,
            )
        else:
            anchor = f"#{hit.kind}-{hit.source_id}" if hit.kind in ("comment", "completion", "finding") else ""
            notes = "\n".join(outbound(f"recall.{key}", value=value) for key, value in hit.notes)
            parts: tuple[str, ...]
            if hit.kind == "decision":
                tag, parts = "decision-source", (notes, hit.excerpt)
            else:
                tag, parts = "ticket-source", (f"## {hit.title}", hit.excerpt, notes)
            body = "\n\n".join(filter(None, parts))
            block = fenced(tag, f"[{hit.ref}{anchor}] · {hit.date}\n{body}")
        size = len(block) + (2 if blocks else 0)
        if budget <= 0 or used + size <= budget:
            blocks.append(block)
            used += size
    return "\n\n".join(blocks)
