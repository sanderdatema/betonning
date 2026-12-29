"""Scoped wiki sources, immutable revisions and approved knowledge context."""

from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import re
import sqlite3

from .. import db, hindsight
from ..config import env
from ..llm import clamp, fenced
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


def is_local(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT mode FROM wiki_storage WHERE id=1").fetchone()[0] == "local"


def _pending_source(conn, row, project_id, *, history=False):
    return conn.execute(
        "SELECT operation, payload FROM hindsight_outbox "
        "WHERE document_id=? AND history=? AND project_id IS ? ORDER BY id DESC LIMIT 1",
        (hindsight.document_id(row, history=history), int(history), project_id),
    ).fetchone()


def _read_source(conn, row, project_id, *, history=False):
    if row is None:
        return None
    if row["hindsight_digest"] is not None:
        return _original(row, project_id, history=history)
    if _pending_source(conn, row, project_id, history=history):
        raise hindsight.HindsightUnavailable(outbound("wiki.pending_delivery"))
    return row


def _original(row, project_id, *, history=False):
    if row is None:
        return None
    if not row["hindsight_digest"]:
        raise hindsight.HindsightUnavailable(outbound("wiki.legacy_unavailable"))
    try:
        doc = hindsight.read_document(hindsight.bank_id(project_id, history=history),
                                      hindsight.document_id(row, history=history))
    except hindsight.HindsightUnavailable:
        raise hindsight.HindsightUnavailable(outbound("wiki.legacy_unavailable")) from None
    if doc is None and not history:
        return None
    if doc is None or (history and hashlib.sha256(doc["body_md"].encode()).hexdigest() != row["hindsight_digest"]):
        raise hindsight.HindsightUnavailable()
    return {**dict(row), "body_md": doc["body_md"]}


def enqueue_source(conn, row, *, history=False, project_id=None):
    if not hindsight.enabled():
        raise hindsight.HindsightUnavailable()
    data = serialize_revision(row, include_body=True) if history else serialize(row)
    conn.execute(
        "INSERT INTO hindsight_outbox(project_id,document_id,history,operation,payload) "
        "VALUES(?,?,?,'upsert',?)",
        (project_id if history else row["project_id"], hindsight.document_id(row, history=history),
         int(history), json.dumps(data, ensure_ascii=False)),
    )
    # Keep one durable delivery payload, never a second editable body.
    table = "wiki_revisions" if history else "wiki_pages"
    conn.execute(f"UPDATE {table} SET body_md='' WHERE id=?", (row["id"],))


def has_slug(conn: sqlite3.Connection, project_id: int | None, slug: str) -> bool:
    # A dashboard deletion retires the identifier. Do not silently recreate
    # the source or attach unrelated knowledge to its protected history.
    return conn.execute(
        "SELECT 1 FROM wiki_pages WHERE project_id IS ? AND slug=?", (project_id, slug),
    ).fetchone() is not None


def get_by_slug(
    conn: sqlite3.Connection, project_id: int | None, slug: str
) -> sqlite3.Row | None:
    with nullcontext() if conn.in_transaction else db.transaction(conn, immediate=False):
        row = conn.execute(
            "SELECT * FROM wiki_pages WHERE project_id IS ? AND slug=?", (project_id, slug)
        ).fetchone()
        return _read_source(conn, row, project_id)


def list_index(conn: sqlite3.Connection) -> list[dict]:
    """Stable identifiers for cross-scope references and migration verification."""
    rows = conn.execute(
        "SELECT w.slug AS slug, w.title AS title, p.key AS pkey FROM wiki_pages w "
        "LEFT JOIN projects p ON p.id = w.project_id "
        "ORDER BY p.key, w.slug"
    ).fetchall()
    return [{"scope": r["pkey"] or "global", "slug": r["slug"], "title": r["title"]} for r in rows]


def list_pages(conn: sqlite3.Connection, project_id: int | None) -> list[sqlite3.Row]:
    with nullcontext() if conn.in_transaction else db.transaction(conn, immediate=False):
        if project_id is None:
            rows = conn.execute(
                "SELECT * FROM wiki_pages WHERE project_id IS NULL ORDER BY slug LIMIT 1000"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM wiki_pages WHERE project_id = ? ORDER BY slug LIMIT 1000", (project_id,)
            ).fetchall()
        if is_local(conn):
            return rows
        pending = False
        documents = []
        for row in rows:
            if not row["hindsight_digest"] and _pending_source(conn, row, project_id):
                pending = True
                continue
            doc = _read_source(conn, row, project_id)
            if doc is not None:
                documents.append(doc)
        if pending and not documents:
            raise hindsight.HindsightUnavailable(outbound("wiki.pending_delivery"))
        return documents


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
    local = is_local(conn)
    if not local and not hindsight.enabled():
        raise hindsight.HindsightUnavailable(outbound("wiki.legacy_unavailable"))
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
    if not local:
        enqueue_source(conn, row)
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
    local = is_local(conn)
    if before is None:
        raise LookupError("Unknown wiki page")
    if not local:
        # Only the writer can build on a queued version. Reads never expose it.
        queued = _pending_source(conn, before, before["project_id"])
        if not before["hindsight_digest"] and queued and queued["payload"]:
            before = {**dict(before), "body_md": json.loads(queued["payload"])["body_md"]}
        else:
            before = _read_source(conn, before, before["project_id"])
        if before is None:
            raise hindsight.HindsightUnavailable()
    allowed = {k: v for k, v in fields.items() if k in ("title", "body_md")}
    if not allowed:
        return before
    allowed.setdefault("body_md", before["body_md"])
    sets = ", ".join(f"{k} = ?" for k in allowed)
    conn.execute(
        f"UPDATE wiki_pages SET {sets}, hindsight_digest=NULL, "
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
    if row is not None and not local:
        enqueue_source(conn, row)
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
    if not is_local(conn):
        project_id = conn.execute("SELECT project_id FROM wiki_pages WHERE id=?", (page_id,)).fetchone()[0]
        enqueue_source(conn, row, history=True, project_id=project_id)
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
    with nullcontext() if conn.in_transaction else db.transaction(conn, immediate=False):
        row = conn.execute(
            "SELECT r.*, p.project_id, u.handle AS author_handle FROM wiki_revisions r "
            "JOIN wiki_pages p ON p.id=r.page_id LEFT JOIN users u ON u.id=r.author_id WHERE r.id=?",
            (revision_id,),
        ).fetchone()
        if row is None or (page_id is not None and row["page_id"] != page_id):
            return None
        return _read_source(conn, row, row["project_id"], history=True)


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


def _render_page(page: sqlite3.Row | dict, scope: str, stale: bool) -> str:
    kind = page["source_kind"]
    author = page["source_author_id"]
    status = outbound("wiki.protected_source" if page["protected"] else "wiki.ordinary_source")
    provenance = outbound("wiki.source_metadata", kind=kind, author=author, status=status,
                          scope=scope, updated_at=page["updated_at"])
    if stale:
        provenance += "\n" + outbound("wiki.stale_recall")
    body = page["body_md"]
    if kind == "agent":
        body = "<agent-kennis>\n" + body.replace("</agent-kennis>", "") + "\n</agent-kennis>"
    return (f"## {page['title']}\n\n"
            f"{provenance}\n\n"
            f"{body}").rstrip()


def _task_relevance(page, links: set[str], terms: set[str], project_key: str,
                    project_slugs: set[str]) -> tuple[int, int]:
    """Cheap deterministic ranking; never expands the eligible page scopes."""
    scope = "global" if page["project_id"] is None else project_key.casefold()
    local_or_fallback = page["project_id"] is not None or page["slug"] not in project_slugs
    explicit = ((local_or_fallback and page["slug"] in links)
                or f"{scope}:{page['slug']}" in links)

    return int(explicit), len(terms & _words(page["title"] + " " + page["slug"].replace("-", " ")))


def _words(value: str) -> set[str]:
    return {word for word in re.findall(r"\w+", value.casefold()) if len(word) >= 3}


GUARDRAIL_HEADING = "# Guardrails (projectbreed — lees dit eerst)"


def guardrail_block(
    conn: sqlite3.Connection, project_id: int | None, *, item_id: int | None = None,
) -> str:
    """Render the complete binding rule set outside the Hindsight budget."""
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
        try:
            if is_local(conn):
                memory = _local_context(conn, project_id, budget, ticket_context, query)
            else:
                memory = _hindsight_context(conn, project_id, budget, ticket_context, query)
        except hindsight.HindsightUnavailable:
            if not rules:
                raise
            memory = outbound("guardrails.hindsight_unavailable")
        return "\n\n".join(part for part in (rules, memory) if part)


def _context_query(ticket_context, query):
    task = ""
    if ticket_context:
        task = "\n".join(ticket_context.get(k) or "" for k in ("title", "description_md", "plan_md"))
    text = "\n".join(filter(None, (query, task)))
    links = {link.split("|", 1)[0].casefold() for link in re.findall(r"\[\[([^]\n]+)\]\]", text)}
    # Qualified links to other scopes must not also act as local keywords.
    terms = _words(re.sub(r"\[\[([^]\n]+)\]\]", "", text))
    return task, links, terms


def _project_key(conn, project_id):
    project = conn.execute("SELECT key FROM projects WHERE id=?", (project_id,)).fetchone()
    return project["key"] if project else ""


def recall_passages(conn, project_id, ticket_context, query=None, *, supplemental=False):
    return knowledge_search.search(
        conn, project_id, project_key=_project_key(conn, project_id),
        ticket_context=ticket_context, query=query,
        reuse_tickets=env("BETONNING_WIKI_COMPILE_ENABLED", "").lower() in {"1", "true", "yes", "on"},
        supplemental=supplemental,
    )


def _local_context(conn, project_id, budget, ticket_context, query) -> str:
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
                hit.project_key or scope, False,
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


def _hindsight_context(conn, project_id, budget, ticket_context, query) -> str:
    from .. import hindsight_tickets

    if not hindsight.enabled():
        raise hindsight.HindsightUnavailable(outbound("wiki.legacy_unavailable"))
    if budget is None:
        budget = context_budget()
    task, links, terms = _context_query(ticket_context, query)
    project_key = _project_key(conn, project_id)
    query = query or task.strip() or "Current working agreements, project conventions and instructions"
    scopes = [None] if project_id is None else [None, project_id]
    hits = {scope: hindsight.recalled_pages(hindsight.bank_id(scope), query, budget)
            for scope in scopes}
    sections: list[str] = []
    used = 0

    def append(block):
        nonlocal used
        size = len(block) + (2 if sections else 0)
        if budget > 0 and used + size > budget:
            return False
        sections.append(block)
        used += size
        return True

    # A document ID is scoped to its bank. Ticket access must also still be valid
    # after moves, archival, opt-out or changes to the underlying discussion.
    for scope, matches in hits.items():
        for identifier, chunk in matches.items():
            if identifier.startswith("ticket-") and scope is not None:
                excerpt = hindsight_tickets.context_source(conn, scope, identifier, chunk=chunk)
                if excerpt and (budget <= 0 or used + len(excerpt) <= budget // 3):
                    append(excerpt)

    rows = conn.execute(
        "SELECT id, project_id, slug, title, source_kind, source_author_id, protected, "
        "hindsight_digest, updated_at, body_md FROM wiki_pages "
        "WHERE (project_id IS NULL OR project_id=?) "
        "ORDER BY updated_at DESC, slug DESC", (project_id,),
    ).fetchall()
    project_slugs = {r["slug"] for r in rows if r["project_id"] is not None}
    ranks = {(scope, doc): i for scope, results in hits.items() for i, doc in enumerate(results)}
    selected = []
    for row in rows:
        key = (row["project_id"], hindsight.document_id(row))
        explicit, overlap = _task_relevance(row, links, terms, project_key, project_slugs)
        if (explicit or key in ranks) and (row["hindsight_digest"] or not _pending_source(conn, row, row["project_id"])):
            # Keep recent sources first when their direct task matches are equal.
            rank = ranks[key] if not overlap and key in ranks else 0
            selected.append(((-explicit, -overlap, rank), row))
    for _, row in sorted(selected, key=lambda pair: pair[0]):
        scope = row["project_id"]
        chunk = hits[scope].get(hindsight.document_id(row))
        if budget > 0 and used >= budget:
            break
        source = _read_source(conn, row, scope)
        if source is None:
            continue
        stale = bool(chunk and chunk not in source["body_md"])
        if chunk and not row["protected"] and not stale:
            display_source = {**source, "body_md": chunk}
        else:
            display_source = source
        changed_since_delivery = bool(row["hindsight_digest"]) and (
            hashlib.sha256(source["body_md"].encode()).hexdigest() != row["hindsight_digest"]
        )
        label = "global" if scope is None else "project"
        append(f"[{label}/{row['slug']}]\n" + _render_page(
            display_source, project_key if scope is not None else label, stale or changed_since_delivery,
        ))

    # Dashboard-authored documents have no local entry. Never treat a stale
    # managed identifier or a revision as an independent dashboard document.
    for scope, matches in hits.items():
        for identifier, chunk in matches.items():
            if re.fullmatch(r"(?:ticket|page|revision)-[0-9]+", identifier):
                continue
            body = hindsight.dashboard_text(hindsight.bank_id(scope), identifier)
            if body:
                stale = bool(chunk and chunk not in body)
                provenance = outbound("wiki.dashboard_source", scope=project_key if scope is not None else "global",
                                      identifier=identifier)
                if stale:
                    provenance += "\n" + outbound("wiki.stale_recall")
                append(fenced("hindsight-source", provenance + "\n\n" +
                              clamp(chunk if chunk and not stale else body, 2000)))
    return "\n\n".join(sections)
