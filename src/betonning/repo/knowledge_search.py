"""Scoped lexical recall over the current local sources."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import json
import logging
import re
import sqlite3
import unicodedata

log = logging.getLogger(__name__)

PASSAGE_SIZE = 640
MAX_RESULTS = 12
_WORD = re.compile(r"[^\W_]+")
_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+([^\r\n]+)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_LINK = re.compile(r"\[\[([a-z0-9-]+(?::[a-z0-9-]+)?)(?:\|[^\]\n]*)?\]\]", re.I | re.ASCII)
_QUALIFIED = re.compile(r"(?<![\w:-])([a-z0-9-]+:[a-z0-9-]+)(?![\w-])", re.I | re.ASCII)
_REF = re.compile(r"(?<![\w-])([a-z0-9]{1,20})-([0-9]{1,19})(?![\w-])", re.I | re.ASCII)
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.I | re.ASCII)
_STOP = frozenset("""
    aan als bij dat deze die dit door een eenzelfde gaat gedaan geen gaan had heeft het hier hoe hun
    iets is kan kunnen maar mag maken mee meer met moet naar niet nog nu of om onder ons ook
    op over per reeds staan te tegen toch tot uit van veel voor volgens waar waarom waren was
    wat welke wel werd wie wij wil willen worden wordt zijn zo zou zonder
    about after all also and any are been before being both but can could did does doing down
    each few for from had has have here how into its just like may more most must need now
    off once one only other our out over own same should some such than that the their them then
    there these they this those through too under until upon use very want was were what when
    where which while who why will with would you your
""".split())


def _windows(text: str):
    """Yield short contiguous excerpts, keeping ordinary words intact."""
    start = 0
    while start < len(text):
        end = min(start + PASSAGE_SIZE, len(text))
        if end < len(text):
            split = max(text.rfind(char, start + PASSAGE_SIZE // 2, end + 1) for char in "\n\t ")
            if split != -1:
                end = split
        yield start, text[start:end]
        start = end


def _wiki_passages(body: str):
    heading = ""
    heading_start = 0
    start = offset = 0
    fence = ""
    for line in body.splitlines(keepends=True):
        marker = _FENCE.match(line)
        if marker:
            run, tail = marker.groups()
            if not fence:
                fence = run
            elif run.startswith(fence) and not tail.strip():
                fence = ""
        elif not fence and (match := _HEADING.match(line)) and match[1].strip():
            if offset > start:
                yield from _section(body[start:offset], start, heading, heading_start)
            heading = re.sub(r"[ \t]+#+$", "", match[1].rstrip())[:240]
            heading_start = offset + match.start(1)
            start = offset + len(line)
        offset += len(line)
    yield from _section(body[start:], start, heading, heading_start)


def _section(text: str, offset: int, heading: str, heading_start: int):
    for start, chunk in _windows(text):
        if chunk.strip():
            yield heading, heading_start + 1, chunk, offset + start + 1
    if not text.strip() and (heading or offset == 0):
        yield heading, heading_start + 1, "", offset + 1


def wiki_passages_json(body: str) -> str:
    """SQLite callback used by the migration and canonical page write triggers."""
    return json.dumps(list(_wiki_passages(body)))


def _normalized(word: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFD", word.lower())
                   if not unicodedata.combining(char))


def _words(text: str) -> set[str]:
    return {_normalized(match[0]) for match in _WORD.finditer(text)}


def _link_target(target: str) -> str:
    scope, separator, slug = target.rpartition(":")
    if scope and scope != "global":
        scope = scope.upper()
    return f"{scope}{separator}{slug.lower()}"


def _query(text: str) -> tuple[set[str], set[str], set[tuple[str, int]]]:
    links = {_link_target(match[1]) for match in _LINK.finditer(text)}
    plain = _LINK.sub(" ", text)
    links.update(_link_target(match[1]) for match in _QUALIFIED.finditer(plain))
    plain = _QUALIFIED.sub(" ", plain)
    unqualified_links = " ".join(sorted(link for link in links if ":" not in link))
    refs = {(match[1].upper(), int(match[2]))
            for match in _REF.finditer(plain + " " + unqualified_links)
            if int(match[2]) <= 2**63 - 1}
    terms = set()
    for word in _WORD.finditer(_REF.sub(" ", plain)):
        if 3 <= len(word[0]) <= 64:
            term = _normalized(word[0])
            if term not in _STOP and not term.isdecimal():
                terms.add(term)
        if len(terms) >= 48:
            break
    return terms, links, refs


@dataclass(frozen=True)
class Passage:
    kind: str
    source_id: int
    title: str
    excerpt: str
    date: str
    ref: str
    heading: str = ""
    project_key: str | None = None
    item_id: int | None = None
    source_kind: str = ""
    source_author_id: int | None = None
    protected: bool = False


_WIKI_SCOPE = """
    w.hindsight_digest IS NULL AND (w.project_id IS NULL OR
        (p.id = :project_id AND p.archived_at IS NULL))
"""
_WIKI_FIELDS = "w.id, w.slug, w.title, w.updated_at, w.source_kind, w.source_author_id, w.protected, p.key"
_WIKI_FROM = "FROM wiki_pages w LEFT JOIN projects p ON p.id = w.project_id"


def _wiki_passage(row: sqlite3.Row, heading: str, excerpt: str) -> Passage:
    return Passage(
        "wiki", row["id"], row["title"], excerpt.strip(), row["updated_at"], row["slug"],
        heading=heading, project_key=row["key"], source_kind=row["source_kind"],
        source_author_id=row["source_author_id"], protected=bool(row["protected"]),
    )


def _explicit_pages(conn: sqlite3.Connection, project_id: int | None, links: set[str]) -> list[sqlite3.Row]:
    if not links:
        return []
    # Qualified links cannot expand the scope. A bare slug follows the wiki's
    # project-first lookup with a global fallback.
    by_slug: dict[str, sqlite3.Row] = {}
    slugs = sorted({link.rsplit(":", 1)[-1] for link in links})[:48]
    names = {f"slug{i}": slug for i, slug in enumerate(slugs)}
    marks = ", ".join(f":{name}" for name in names)
    rows = conn.execute(f"""
        SELECT {_WIKI_FIELDS}, w.body_md {_WIKI_FROM}
        WHERE {_WIKI_SCOPE} AND w.slug IN ({marks})
        ORDER BY w.project_id IS NULL, w.id
    """, {"project_id": project_id, **names}).fetchall()
    result = []
    for row in rows:
        slug = row["slug"]
        scope = row["key"] or "global"
        first = by_slug.setdefault(slug, row)
        if f"{scope}:{slug}" in links or (slug in links and row is first):
            result.append(row)
    return result


def _fts_rows(conn: sqlite3.Connection, sql: str, params: dict) -> list[sqlite3.Row]:
    if not params["match"]:
        return []
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.DatabaseError as exc:
        if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_CORRUPT:
            raise
        log.warning("Local knowledge index is corrupt. Rebuild indexes from their source data.")
        return []


def _matched_pages(conn: sqlite3.Connection, params: dict):
    return _fts_rows(conn, f"""
        SELECT {_WIKI_FIELDS}, k.heading, k.body_md
        {_WIKI_FROM}
        JOIN wiki_passages k ON k.page_id = w.id
        JOIN wiki_passages_fts ON wiki_passages_fts.rowid = k.id
        WHERE {_WIKI_SCOPE} AND wiki_passages_fts MATCH :match
          AND substr(w.body_md, k.body_start, length(k.body_md)) = k.body_md
          AND substr(w.body_md, k.heading_start, length(k.heading)) = k.heading
    """, params)


def _ticket_scope() -> str:
    from . import items, states

    return f"""
        p.id = :project_id AND p.archived_at IS NULL AND i.archived_at IS NULL
        AND {items.task_sql('i')}
        AND (i.id = :current_item OR (:reuse AND p.wiki_compile_enabled = 1
            AND {states.state_closed_sql('s')}))
    """


_TICKET_FIELDS = "i.id AS item_id, i.title, i.seq, p.key"
_TICKET_FROM = """
    FROM items i JOIN projects p ON p.id = i.project_id
    LEFT JOIN states s ON s.id = i.state_id
"""
_COMMENT_FIELDS = "c.id, c.body_md, c.answer_text, c.updated_at"


def _ticket_passage(row: sqlite3.Row, kind: str, excerpt: str) -> Passage:
    return Passage(kind, row["id"], row["title"], excerpt.strip(), row["updated_at"],
                   f"{row['key']}-{row['seq']}", project_key=row["key"], item_id=row["item_id"])


def _ticket_hits(conn: sqlite3.Connection, params: dict, refs: set[tuple[str, int]],
                 terms: set[str], *, directed: bool):
    scope = _ticket_scope()
    key = params["project_key"]
    for ref_key, seq in sorted(refs):
        if key != ref_key:
            continue
        row = conn.execute(f"""
            SELECT {_TICKET_FIELDS}, i.id, i.description_md, i.updated_at {_TICKET_FROM}
            WHERE {scope} AND i.seq = :seq
        """, {**params, "seq": seq}).fetchone()
        if row:
            yield _ticket_passage(row, "ticket", _excerpt(row["description_md"], terms)), 2, 0

    if directed and params["current_item"] is not None:
        row = conn.execute(f"""
            SELECT {_TICKET_FIELDS}, {_COMMENT_FIELDS} {_TICKET_FROM}
            JOIN comments c ON c.item_id = i.id
            WHERE {scope} AND i.id = :current_item AND c.withdrawn_at IS NULL
            ORDER BY c.updated_at DESC, c.id DESC LIMIT 1
        """, params).fetchone()
        if row:
            yield _ticket_passage(row, "comment", _excerpt(_comment_text(row), terms)), 1, 0

    for row in _fts_rows(conn, f"""
        SELECT {_TICKET_FIELDS}, i.id, i.description_md, i.updated_at {_TICKET_FROM}
        JOIN items_fts ON items_fts.rowid = i.id
        WHERE {scope} AND items_fts MATCH :match
    """, params):
        title_hits = len(terms & _words(row["title"]))
        excerpt = _excerpt(row["description_md"], terms)
        score = 2 * title_hits + len(terms & _words(excerpt))
        if score:
            yield _ticket_passage(row, "ticket", excerpt), 0, score

    for row in _fts_rows(conn, f"""
        SELECT {_TICKET_FIELDS}, {_COMMENT_FIELDS} {_TICKET_FROM}
        JOIN comments c ON c.item_id = i.id
        JOIN comments_fts ON comments_fts.rowid = c.id
        WHERE {scope} AND c.withdrawn_at IS NULL AND comments_fts MATCH :match
    """, params):
        excerpt = _excerpt(_comment_text(row), terms)
        score = len(terms & _words(excerpt))
        if score:
            yield _ticket_passage(row, "comment", excerpt), 0, score


def _comment_text(row: sqlite3.Row) -> str:
    return "\n\n".join(filter(None, (row["body_md"], row["answer_text"])))


def _excerpt(text: str, terms: set[str]) -> str:
    return max((chunk for _, chunk in _windows(text)),
               key=lambda chunk: len(terms & _words(chunk)), default="")


def search(
    conn: sqlite3.Connection, project_id: int | None, *, project_key: str,
    query: str | None, ticket_context: dict | None, reuse_tickets: bool,
) -> list[Passage]:
    """Search within the caller's read snapshot, scoping candidates in SQL."""
    task = "\n".join((ticket_context or {}).get(key) or ""
                     for key in ("title", "description_md", "plan_md"))
    text = task if query is None else query
    terms, links, refs = _query(text)
    first = text.strip().casefold()
    if _SLUG.fullmatch(first):
        links.add(first)
    params = {
        "project_id": project_id, "project_key": project_key,
        "current_item": (ticket_context or {}).get("id"), "reuse": reuse_tickets,
        "match": " OR ".join(f'"{term}"' for term in sorted(terms)),
    }
    hits: list[tuple[Passage, int, int]] = []
    exact_pages = _explicit_pages(conn, project_id, links)
    exact_ids = {row["id"] for row in exact_pages}
    shadowed = first if any(row["slug"] == first for row in exact_pages) else None
    for row in exact_pages:
        heading, _, excerpt, _ = max(
            _wiki_passages(row["body_md"]),
            key=lambda part: len(terms & _words(part[0] + " " + part[2])),
        )
        hits.append((_wiki_passage(row, heading, excerpt), 2, 0))
    for row in _matched_pages(conn, params):
        if row["id"] in exact_ids or row["slug"] == shadowed:
            continue
        title_hits = len(terms & _words(row["title"] + " " + row["slug"]))
        score = 2 * title_hits + len(terms & _words(row["heading"])) + len(terms & _words(row["body_md"]))
        if score:
            hits.append((_wiki_passage(row, row["heading"], row["body_md"]), 0, score))
    if project_id is not None and (reuse_tickets or params["current_item"] is not None):
        hits.extend(_ticket_hits(conn, params, refs, terms, directed=query is None))
    hits.sort(key=lambda hit: (
        hit[1], hit[2], bool(hit[0].project_key), hit[0].date, hit[0].source_id,
    ), reverse=True)
    results = []
    seen = set()
    for passage, _, _ in hits:
        key = (passage.kind, passage.source_id) if passage.kind == "wiki" else ("ticket", passage.item_id)
        if key not in seen:
            seen.add(key)
            results.append(passage)
        if len(results) >= MAX_RESULTS:
            break
    return results


def rebuild_indexes(conn: sqlite3.Connection) -> None:
    """Rebuild derivable full-text indexes after restoring a local database."""
    from .. import db

    with nullcontext() if conn.in_transaction else db.transaction(conn):
        for name in ("items_fts", "comments_fts", "wiki_passages_fts"):
            conn.execute(f"INSERT INTO {name}({name}) VALUES ('rebuild')")
        # Repair the passage rows as well. Rebuilding FTS first makes the
        # delete triggers safe even when the restored postings were incomplete.
        conn.execute("DELETE FROM wiki_passages")
        conn.execute("""
            INSERT INTO wiki_passages(page_id, title, slug, heading, heading_start, body_md, body_start)
            SELECT w.id, w.title, w.slug, value->>0, value->>1, value->>2, value->>3
            FROM wiki_pages w, json_each(wiki_passages_json(w.body_md))
            WHERE w.hindsight_digest IS NULL
        """)
