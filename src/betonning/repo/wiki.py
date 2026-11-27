"""Wiki-repository: markdown-kennispagina's, globaal of per project (BETON-24).

De wiki is Betonnings memory-provider voor (coding-)agents: pagina's worden als
context ingeladen i.p.v. per query her-opgehaald (Karpathy's LLM-wiki-patroon).
`project_id IS NULL` = globaal (voor alle projecten/agents); anders projectspecifiek.
Pure sqlite3, connectie als eerste arg, geen ORM — conform de andere repos.
"""

from __future__ import annotations

from .. import hindsight
from ..config import env

import hashlib
import json
import re
import sqlite3
from typing import cast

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


def _original(row, project_id, *, history=False):
    if row is None or not row["hindsight_digest"]:
        return row
    doc = hindsight.read_document(hindsight.bank_id(project_id, history=history),
                                  hindsight.document_id(row, history=history))
    if doc is None or hashlib.sha256(doc["body_md"].encode()).hexdigest() != row["hindsight_digest"]:
        raise hindsight.HindsightUnavailable()
    return {**dict(row), "body_md": doc["body_md"]}


def enqueue_source(conn, row, *, history=False, project_id=None):
    if not hindsight.enabled():
        return
    data = serialize_revision(row, include_body=True) if history else serialize(row)
    conn.execute(
        "INSERT INTO hindsight_outbox(project_id,document_id,history,operation,payload) "
        "VALUES(?,?,?,'upsert',?)",
        (project_id if history else row["project_id"], hindsight.document_id(row, history=history),
         int(history), json.dumps(data, ensure_ascii=False)),
    )


def get_by_slug(
    conn: sqlite3.Connection, project_id: int | None, slug: str
) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM wiki_pages WHERE project_id IS ? AND slug=?", (project_id, slug)
    ).fetchone()
    return _original(row, project_id)


def list_index(conn: sqlite3.Connection) -> list[dict]:
    """Alle (scope, slug)-paren over álle scopes (BETON-306).

    ``scope`` = ``"global"`` voor globale pagina's, anders de project-key
    (bv. ``"BETON"``). Alleen slugs, geen bodies — dit draait bij elke
    wiki-render voor de levend/dood-markering van gekwalificeerde interlinks
    (``[[BETON:slug]]``). De slug is per scope uniek, maar dezelfde slug mág in
    meerdere scopes bestaan, dus een kale slug is inherent ambigu — vandaar dat
    de index de scope expliciet meedraagt."""
    rows = conn.execute(
        "SELECT w.slug AS slug, w.title AS title, p.key AS pkey FROM wiki_pages w "
        "LEFT JOIN projects p ON p.id = w.project_id "
        "ORDER BY p.key, w.slug"
    ).fetchall()
    return [{"scope": r["pkey"] or "global", "slug": r["slug"], "title": r["title"]} for r in rows]


def list_pages(conn: sqlite3.Connection, project_id: int | None) -> list[sqlite3.Row]:
    if project_id is None:
        rows = conn.execute(
            "SELECT * FROM wiki_pages WHERE project_id IS NULL ORDER BY slug LIMIT 1000"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM wiki_pages WHERE project_id = ? ORDER BY slug LIMIT 1000", (project_id,)
        ).fetchall()
    return [_original(row, project_id) for row in rows]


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
    before = _original(before, before["project_id"]) if before else None
    allowed = {k: v for k, v in fields.items() if k in ("title", "body_md")}
    if before is not None and before["hindsight_digest"]:
        allowed.setdefault("body_md", before["body_md"])
    if allowed:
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
        before is None
        or before["title"] != row["title"]
        or before["body_md"] != row["body_md"]
    ):
        record_revision(
            conn, page_id, title=row["title"], body_md=row["body_md"], author_id=author_id
        )
    if row is not None:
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
    row = get_revision(conn, cur.lastrowid)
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
    row = conn.execute(
        "SELECT r.*, p.project_id, u.handle AS author_handle FROM wiki_revisions r "
        "JOIN wiki_pages p ON p.id=r.page_id LEFT JOIN users u ON u.id=r.author_id WHERE r.id=?",
        (revision_id,),
    ).fetchone()
    if row is None or (page_id is not None and row["page_id"] != page_id):
        return None
    return _original(row, row["project_id"], history=True)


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


def _blurb(body_md: str, *, limit: int = 140) -> str:
    """Eén regel samenvatting voor de index: de eerste alinea die géén kop is.

    Veel pagina's beginnen met een H1 die de titel herhaalt; die slaan we over,
    anders levert de index alleen echo op (BETON-352).
    """
    title_free = [
        block.strip()
        for block in body_md.strip().split("\n\n")
        if block.strip() and not block.strip().startswith("#")
    ]
    if not title_free:
        return ""
    line = " ".join(title_free[0].split())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _render_page(page: sqlite3.Row) -> str:
    kind = page["source_kind"]
    author = page["source_author_id"]
    status = "beschermd" if page["protected"] else "gewone kennis"
    body = page["body_md"]
    if kind == "agent":
        body = "<agent-kennis>\n" + body.replace("</agent-kennis>", "") + "\n</agent-kennis>"
    return (f"## {page['title']}\n\n"
            f"Bron: {kind} (auteur-ID {author}); {status}.\n\n"
            f"{body}").rstrip()


def _index_line(page: sqlite3.Row, *, blurb_enabled: bool = True) -> str:
    blurb = _blurb(page["body_md"]) if blurb_enabled else ""
    line = f"- `{page['slug']}` — {page['title']}"
    return f"{line} — {blurb}" if blurb else line


TRUNCATION_NOTE = (
    "_Niet alle pagina's passen in het context-budget: hieronder staan de meest "
    "recente volledig, de rest als index. Haal die op met `get_memory_page`._"
)

INDEX_HEADING = "# Niet geladen (index)"


def _assemble(
    conn: sqlite3.Connection,
    project_id: int | None,
    *,
    full_ids: set[int] | None = None,
    blurbs: bool = True,
    cached_pages: tuple[list, list] | None = None,
    selection_note: str = TRUNCATION_NOTE,
) -> str:
    """Bouw de contextblob. ``full_ids`` = de pagina's die volledig meegaan;
    ``None`` betekent alles volledig. De rest komt als index onderaan, met
    (``blurbs``) of zonder een eenregelige samenvatting per pagina."""
    scopes: list[tuple[str, list[sqlite3.Row]]] = [
        ("# Globale memory", cached_pages[0] if cached_pages else list_pages(conn, None))
    ]
    if project_id is not None:
        scopes.append(("# Projectmemory", cached_pages[1] if cached_pages else list_pages(conn, project_id)))

    parts: list[str] = []
    index: list[str] = []
    if full_ids is not None:
        parts.append(selection_note)
    for heading, pages in scopes:
        chosen_ids = {
            p["id"] for p in pages if full_ids is None or p["id"] in full_ids
        }
        chosen = [p for p in pages if p["id"] in chosen_ids]
        if chosen:
            parts.append(heading)
            parts.extend(_render_page(p) for p in chosen)
        index.extend(
            _index_line(p, blurb_enabled=blurbs)
            for p in pages
            if p["id"] not in chosen_ids
        )
    if index:
        parts.append(INDEX_HEADING)
        parts.append("\n".join(index))
    return "\n\n".join(parts)


def _task_relevance(page, ticket_context: dict, project_slugs: set[str]) -> tuple[int, int]:
    """Cheap deterministic ranking; never expands the eligible page scopes."""
    text = "\n".join(ticket_context.get(field) or "" for field in
                     ("title", "description_md", "plan_md"))
    links = {link.split("|", 1)[0].casefold() for link in re.findall(r"\[\[([^]\n]+)\]\]", text)}
    scope = "global" if page["project_id"] is None else ticket_context["project_key"].casefold()
    local_or_fallback = page["project_id"] is not None or page["slug"] not in project_slugs
    explicit = ((local_or_fallback and page["slug"] in links)
                or f"{scope}:{page['slug']}" in links)

    def words(value):
        return {word for word in re.findall(r"\w+", value.casefold()) if len(word) >= 3}

    # Qualified links to other scopes must not also act as local keywords.
    prose = re.sub(r"\[\[([^]\n]+)\]\]", "", text)
    overlap = len(words(prose) & words(page["title"] + " " + page["slug"].replace("-", " ")))
    return int(explicit), overlap


def _fill_to_budget(
    conn: sqlite3.Connection, project_id: int | None, budget: int,
    ticket_context: dict | None = None,
) -> str:
    """Vul het budget met volledige pagina's, meest recent bijgewerkt eerst.

    Greedy: een pagina gaat er volledig in zolang de héle blob (inclusief de
    index van wat overblijft) binnen het budget past; past hij niet, dan slaan
    we hem over en proberen we de volgende — een kleine pagina kan er dus nog
    wél bij. Zo krijgt een agent bruikbare inhoud i.p.v. 41 stubs (BETON-352).
    """
    global_pages = list(list_pages(conn, None))
    project_pages = list(list_pages(conn, project_id)) if project_id is not None else []
    pages = global_pages + project_pages
    cached_pages = (global_pages, project_pages)
    project_slugs = {p["slug"] for p in project_pages}
    ranked = sorted(pages, key=lambda p: (
        *(_task_relevance(p, ticket_context, project_slugs) if ticket_context else ()),
        p["updated_at"] or "", p["slug"],
    ), reverse=True)
    note = ("_Taakselectie: expliciete wikilinks, daarna titel/slug-overlap en recentheid. "
            "Overige pagina’s staan in de index; haal ze op met `get_memory_page`._"
            if ticket_context else TRUNCATION_NOTE)

    # De index van álle pagina's is de bodem: die gaat altijd mee, anders weet
    # de agent niet wat er nog meer is. Past die bodem mét blurbs niet, dan
    # vallen de blurbs weg voordat we aan volledige pagina's beginnen.
    blurbs = len(_assemble(conn, project_id, cached_pages=cached_pages, selection_note=note, full_ids=set())) <= budget

    full_ids: set[int] = set()
    best = _assemble(conn, project_id, cached_pages=cached_pages, selection_note=note, full_ids=full_ids, blurbs=blurbs)
    for page in ranked:
        candidate = full_ids | {page["id"]}
        rendered = _assemble(conn, project_id, cached_pages=cached_pages, selection_note=note, full_ids=candidate, blurbs=blurbs)
        if len(rendered) <= budget:
            full_ids = candidate
            best = rendered
    if not full_ids and blurbs:
        # Volledige kennis gaat vóór samenvattingen van de index.
        best = _assemble(conn, project_id, cached_pages=cached_pages, selection_note=note, full_ids=set(), blurbs=False)
        for page in ranked:
            candidate = full_ids | {page["id"]}
            rendered = _assemble(conn, project_id, cached_pages=cached_pages, selection_note=note, full_ids=candidate, blurbs=False)
            if len(rendered) <= budget:
                full_ids = candidate
                best = rendered
    if len(best) > budget and budget > 0:
        # Bij piepkleine budgetten blijft een bruikbare, begrensde titelindex over.
        lines = ["# Index"]
        for page in ranked:
            line = _index_line(page, blurb_enabled=False)
            if len("\n".join(lines + [line])) > budget:
                break
            lines.append(line)
        best = "\n".join(lines)[:budget]
    return best


# Matches the actual compiler prompt allocation; never slice page bodies.
DEFAULT_COMPILE_BUDGET = 20000


def compile_snapshot(
    conn: sqlite3.Connection, project_id: int | None, *, budget: int | None = None
) -> tuple[str, dict[str, tuple[int, str]]]:
    """Return bounded context and the identity/digest of fully supplied pages."""
    from .wiki_review import digest

    if budget is None:
        budget = DEFAULT_COMPILE_BUDGET
    pages = list(list_pages(conn, project_id)) if project_id is not None else []
    globals_ = list(list_pages(conn, None))
    ranked = sorted(pages, key=lambda p: (p["updated_at"] or "", p["slug"]), reverse=True)

    def render(selected):
        parts = []
        if globals_:
            parts.extend(["# Globale memory (index — niet bijwerken)",
                          "\n".join(_index_line(p, blurb_enabled=False) for p in globals_)])
        if selected:
            parts.append("# Projectmemory (volledig — dit werk je bij)")
            parts.extend(f"Slug: `{p['slug']}`\n\n" + _render_page(p)
                         for p in pages if p["id"] in selected)
        remaining = [p for p in pages if p["id"] not in selected]
        if remaining:
            parts.extend(["## Niet geladen (index — niet bijwerken)",
                          "\n".join(_index_line(p, blurb_enabled=False) for p in remaining)])
        return "\n\n".join(parts)

    selected: set[int] = set()
    for page in ranked:
        candidate = selected | {page["id"]}
        if budget <= 0 or len(render(candidate)) <= budget:
            selected = candidate
    markdown = render(selected)
    if budget > 0 and len(markdown) > budget:
        # An exceptionally large index may itself exceed the allocation.
        # Keep complete index lines only; no page is eligible for replacement.
        lines: list[str] = []
        for line in markdown.splitlines():
            if len("\n".join(lines + [line])) <= budget:
                lines.append(line)
        markdown = "\n".join(lines)
    return markdown, {p["slug"]: (p["id"], cast(str, digest(p))) for p in pages if p["id"] in selected}


def compile_context(
    conn: sqlite3.Connection, project_id: int | None, *, budget: int | None = None
) -> str:
    """Compatibility wrapper for compiler context readers."""
    return compile_snapshot(conn, project_id, budget=budget)[0]


GUARDRAIL_HEADING = "# Guardrails (projectbreed — lees dit eerst)"


def guardrail_block(conn: sqlite3.Connection, project_id: int | None) -> str:
    """Markdown-blok met de actieve projectbrede guardrails van dit project
    (BETON-420).

    Staat BUITEN de budgetverdeling van `_fill_to_budget`: een guardrail mag niet
    verdrongen worden door wiki-pagina's, en andersom mag hij de wiki niet
    opeten. Het blok is per constructie begrensd (max
    GUARDRAIL_PROJECT_WIDE_MAX × GUARDRAIL_MAX_CHARS ≈ 5.000 tekens tegen een
    budget van 12.000). Geen project_id of geen guardrails → lege string.
    """
    if project_id is None:
        return ""
    from . import guardrails as guardrails_repo  # laat import: items ↔ guardrails

    rows = guardrails_repo.project_wide(conn, project_id)
    if not rows:
        return ""
    parts = [
        GUARDRAIL_HEADING,
        "",
        "Deze regels zijn BINDEND: lees ze vóór je aan een ticket in dit "
        "project werkt.",
    ]
    for row in rows:
        parts.append("")
        parts.append(f"## {row['ref']} — {row['title']}")
        parts.append("")
        parts.append(row["guardrail_md"])
        parts.append("")
        parts.append(f"_Reviewdatum: {row['review_by']}._")
    return "\n".join(parts)


def _hindsight_context(conn, project_id, budget, query, ticket_context):
    # The local catalogue is also the authorization boundary. Never return text
    # from an orphaned, superseded or deleted recall result.
    rows = conn.execute(
        "SELECT * FROM wiki_pages WHERE project_id IS NULL OR project_id=? "
        "ORDER BY updated_at DESC,slug", (project_id,),
    ).fetchall()
    project_slugs = {row["slug"] for row in rows if row["project_id"] is not None}
    rank = {}
    passages = {}
    ticket_sources = []
    if query:
        for scope in ([None, project_id] if project_id is not None else [None]):
            if scope is not None or any(row["project_id"] is None for row in rows):
                matches = hindsight.recalled_pages(hindsight.bank_id(scope), query, budget)
                rank.update({(scope, doc): i for i, doc in enumerate(matches)})
                passages.update({(scope, doc): chunk for doc, chunk in matches.items()})
                if scope is not None:
                    for doc in matches:
                        if doc.startswith("ticket-"):
                            from .. import hindsight_tickets
                            excerpt = hindsight_tickets.context_source(conn, scope, doc, chunk=matches[doc])
                            if excerpt:
                                ticket_sources.append(excerpt)
    def priority(row):
        explicit, overlap = _task_relevance(row, ticket_context, project_slugs) if ticket_context else (0, 0)
        return (-explicit, rank.get((row["project_id"], hindsight.document_id(row)), 10**8), -overlap)
    sections = []
    used = 0
    for excerpt in ticket_sources:
        # Leave room for project pages alongside delivery evidence.
        remaining = budget // 3 - used if budget > 0 else 1600
        if remaining < 80:
            break
        text = excerpt
        if len(text) > remaining:
            end = "…\n</ticket-source>"
            text = text[:remaining - len(end)] + end
        sections.append(text)
        used += len(text) + 2
    ordered = sorted(rows, key=priority)
    index = {row["id"]: f"- `{('global' if row['project_id'] is None else 'project')}/{row['slug']}` — {row['title']}"
             for row in ordered}
    index_header = INDEX_HEADING + "\n"
    index_size = len(index_header) + sum(len(line) + 1 for line in index.values())
    unknown_size_reads = 0
    for row in ordered:
        # Reserve a bounded share for discoverability when the catalogue is large.
        reserve = min(index_size - len(index[row["id"]]) - 1, budget // 3)
        remaining = budget - used - reserve - 2
        if budget > 0 and remaining < 32:
            break
        scope = "global" if row["project_id"] is None else "project"
        label = f"[{scope}/{row['slug']}]\n"
        header = label + _render_page({**dict(row), "body_md": ""})
        chunk = passages.get((row["project_id"], hindsight.document_id(row)))
        size = row["hindsight_chars"] if row["hindsight_digest"] else len(row["body_md"])
        if budget > 0 and (row["protected"] or not chunk) and size is not None:
            if len(header) + size > remaining:
                continue
        if budget > 0 and size is None:
            # Compatibility with documents compacted before lengths were recorded.
            if unknown_size_reads >= 3:
                continue
            unknown_size_reads += 1
        source = _original(row, row["project_id"])
        if chunk and not row["protected"] and chunk in source["body_md"]:
            source = {**dict(source), "body_md": chunk}
        block = label + _render_page(source)
        if budget > 0 and len(block) > remaining:
            if row["protected"] or not chunk:
                continue
            end = "…\n</agent-kennis>" if row["source_kind"] == "agent" else "…"
            block = block[:remaining - len(end)] + end
        sections.append(block)
        used += len(block) + 2
        index_size -= len(index.pop(row["id"])) + 1

    if index:
        lines = []
        room = budget - used - len(index_header)
        for line in index.values():
            if budget <= 0 or len(line) <= room:
                lines.append(line)
                room -= len(line) + 1
        if lines:
            sections.append(index_header + "\n".join(lines))
    rules = guardrail_block(conn, project_id)
    return "\n\n".join(([rules] if rules else []) + sections)


def context_markdown(
    conn: sqlite3.Connection, project_id: int | None, *, budget: int | None = None,
    ticket_context: dict | None = None, query: str | None = None,
) -> str:
    """De samengevoegde wiki-markdown die een agent als memory inlaadt.

    Altijd de globale pagina's; bij een project ook de projectpagina's eronder.
    Gescheiden met koppen zodat de herkomst (globaal/project) duidelijk blijft.

    Past alles binnen het char-budget (BETON-42), dan gaat alles volledig mee.
    Anders vullen we het budget met volledige pagina's (meest recent bijgewerkt
    eerst) en komt de rest als index onderaan (BETON-352) — inkorten tot losse
    eerste alinea's leverde een blob op waarin vrijwel elke pagina alleen zijn
    eigen titel herhaalde. ``budget`` default naar `context_budget()`; 0 of
    negatief = geen limiet.
    """
    if budget is None:
        budget = context_budget()
    if hindsight.enabled():
        if not query and ticket_context:
            query = "\n".join(ticket_context.get(k) or "" for k in ("title", "description_md", "plan_md"))
        return _hindsight_context(conn, project_id, budget, query, ticket_context)
    full = _assemble(conn, project_id)
    if budget <= 0 or len(full) <= budget:
        body = full
    else:
        body = _fill_to_budget(conn, project_id, budget, ticket_context)
    # BETON-420: het guardrail-blok komt ERVOOR en telt niet mee in de
    # budgetvergelijking hierboven — anders zou een guardrail wiki-pagina's
    # verdringen (of zelf verdrongen worden). Zijn omvang is per constructie
    # begrensd door het plafond op het aantal projectbrede guardrails.
    block = guardrail_block(conn, project_id)
    return f"{block}\n\n{body}".strip() if block else body
