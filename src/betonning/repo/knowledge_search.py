"""Scoped lexical recall over the current local sources."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, replace
from heapq import nlargest
import json
import logging
import re
import sqlite3
import unicodedata

log = logging.getLogger(__name__)

PASSAGE_SIZE = 640
MAX_RESULTS = 12
MAX_ANCHORS = 3
MAX_NEIGHBORS = 4
MAX_DECISIONS = 3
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
    plain = _REF.sub(" ", plain)
    numbers = set(re.findall(r"(?<!\w)[0-9]{2,6}(?!\w)", plain))
    if len(numbers) >= 2:
        terms.update(sorted(numbers)[:8])
    for word in _WORD.finditer(plain):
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
    notes: tuple[tuple[str, str], ...] = ()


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
    from . import items

    # The API authorizes the project. Every anchor and related endpoint must
    # independently remain in that project, including after a ticket move.
    return f"""
        p.id = :project_id AND p.archived_at IS NULL AND i.archived_at IS NULL
        AND {items.task_sql('i')}
        AND (i.id = :current_item OR (:reuse AND p.wiki_compile_enabled = 1))
    """


_TICKET_FIELDS = """i.id AS item_id, i.project_id, i.title, i.seq, p.key, s.name AS state, s.grp,
    i.human_test_pending, i.human_test_by_id, i.description_md, i.updated_at AS item_updated_at"""
_TICKET_FROM = """
    FROM items i JOIN projects p ON p.id = i.project_id
    LEFT JOIN states s ON s.id = i.state_id
"""
_COMMENT_FIELDS = "c.id, c.body_md, c.answer_text, c.updated_at, c.kind"


def _ticket_passage(row: sqlite3.Row, kind: str, excerpt: str) -> Passage:
    return Passage(kind, row["id"], row["title"], excerpt.strip(), row["updated_at"],
                   f"{row['key']}-{row['seq']}", project_key=row["key"], item_id=row["item_id"])


def _ticket_hits(conn: sqlite3.Connection, params: dict, refs: set[tuple[str, int]],
                 terms: set[str], *, directed: bool):
    from . import states

    scope = _ticket_scope()
    existing_reuse = f"(i.id = :current_item OR {states.state_closed_sql('s')})"
    key = params["project_key"]
    for ref_key, seq in sorted(refs)[:48]:
        if key != ref_key:
            continue
        row = conn.execute(f"""
            SELECT {_TICKET_FIELDS}, i.id, i.updated_at {_TICKET_FROM}
            WHERE {scope} AND i.seq = :seq
        """, {**params, "seq": seq}).fetchone()
        if row:
            yield _ticket_passage(row, "ticket", _excerpt(row["description_md"], terms)), 2, 0

    if directed and params["current_item"] is not None:
        row = conn.execute(f"""
            SELECT {_TICKET_FIELDS}, i.id, i.updated_at {_TICKET_FROM}
            WHERE {scope} AND i.id = :current_item
        """, params).fetchone()
        if row:
            yield _ticket_passage(row, "ticket", _excerpt(row["description_md"], terms)), 3, 0

    for row in _fts_rows(conn, f"""
        SELECT {_TICKET_FIELDS}, i.id, i.updated_at {_TICKET_FROM}
        JOIN items_fts ON items_fts.rowid = i.id
        WHERE {scope} AND items_fts MATCH :match
    """, params):
        title_hits = len(terms & _words(row["title"]))
        if not title_hits and row["item_id"] != params["current_item"] and not states.is_closed_group(row["grp"]):
            continue
        excerpt = _excerpt(row["description_md"], terms)
        score = 2 * title_hits + len(terms & _words(excerpt))
        if score:
            yield _ticket_passage(row, "ticket", excerpt), 0, score

    for row in _fts_rows(conn, f"""
        SELECT {_TICKET_FIELDS}, {_COMMENT_FIELDS} {_TICKET_FROM}
        JOIN comments c ON c.item_id = i.id
        JOIN comments_fts ON comments_fts.rowid = c.id
        WHERE {scope} AND {existing_reuse} AND c.withdrawn_at IS NULL AND comments_fts MATCH :match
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


def _direct_neighbors(conn, params, item_id, seen):
    excluded = {f"seen{i}": value for i, value in enumerate(sorted(seen))}
    marks = ", ".join(f":{name}" for name in excluded)
    return conn.execute(f"""
        WITH adjacent(id) AS (
            SELECT related_item_id FROM relations WHERE item_id = :anchor AND type != 'prefer_before'
            UNION
            SELECT item_id FROM relations WHERE related_item_id = :anchor AND type != 'prefer_before'
        )
        SELECT {_TICKET_FIELDS}, i.id, i.updated_at {_TICKET_FROM}
        JOIN adjacent a ON a.id = i.id
        WHERE {_ticket_scope()} AND i.id NOT IN ({marks})
        ORDER BY EXISTS (SELECT 1 FROM work_completions w WHERE w.item_id = i.id) DESC,
                 i.id DESC LIMIT :limit
    """, {**params, **excluded, "anchor": item_id, "limit": MAX_NEIGHBORS}).fetchall()


def _decision_passage(row, params, terms):
    status = ("historical_decision" if row["superseded_by"] else
              {"decision": "effective_decision", "pause": "active_pause", "resume": "resume"}[row["kind"]])
    notes = [
        (status, ""),
        ("label_scope", row["scope_label"]) if row["scope_label"] else ("project_scope", ""),
        ("decision_source", row["source"][:PASSAGE_SIZE]),
    ]
    if row["superseded_by"]:
        notes.append(("superseded_by", f"{params['project_key']}:decision-{row['superseded_by']}"))
    if row["resume_condition"] and status == "active_pause":
        notes.append(("resume_condition", row["resume_condition"][:PASSAGE_SIZE]))
    return Passage(
        "decision", row["id"], "", _excerpt(row["reason"], terms), row["created_at"],
        f"{params['project_key']}:decision-{row['id']}", project_key=params["project_key"], notes=tuple(notes),
    )


def _decision_hits(conn, params, text, terms):
    from . import decisions

    explicit = {int(match) for match in re.findall(
        r"(?<![\w:-])(?:decision|besluit)-([0-9]{1,18})(?![\w-])", text, re.I,
    )}
    explicit.update(
        int(match) for match in re.findall(
            rf"(?<![\w:-]){re.escape(params['project_key'])}:decision-([0-9]{{1,18}})(?![\w-])", text, re.I,
        )
    )
    explicit = set(sorted(explicit)[:48])
    # Topic applicability is checked against the directed ticket's live labels.
    # For free queries, report matched decisions with their scope stated.
    rows = decisions.recall_rows(conn, params["project_id"], params["current_item"])

    def ranked():
        for row in rows:
            exact = row["id"] in explicit
            topic_pause = row["applies_to_item"] and row["kind"] == "pause" and row["superseded_by"] is None
            if (params["current_item"] is not None and row["scope_label"] is not None
                    and not row["applies_to_item"] and not exact):
                continue
            lexical = len(terms & _words(" ".join(filter(None, (row["source"], row["reason"], row["scope_label"])))))
            if exact or topic_pause or lexical:
                yield exact, topic_pause, lexical, row["id"], row

    selected = {}
    for _, _, _, _, row in nlargest(MAX_DECISIONS, ranked(), key=lambda hit: hit[:-1]):
        successor = row["superseded_by"]
        if successor and successor not in selected:
            current = decisions.get_row(conn, params["project_id"], successor)
            if current is not None:
                selected[successor] = _decision_passage(current, params, terms)
        selected.setdefault(row["id"], _decision_passage(row, params, terms))
    return list(selected.values())


def _ticket_transitions(conn, row):
    """Read the recorded reopen and latest handoff, independently of edits to notes."""
    from . import states

    events = conn.execute(f"""
        SELECT e.id, e.created_at, json_extract(e.payload, '$.handover_comment_id') AS handover_id,
               u.kind = 'human' AND json_extract(e.payload, '$.human_test_pending.from') = 1
                 AND COALESCE(e.actor_id = :tester, 0) AND after.grp = 'completed' AS test_accepted,
               {states.state_closed_sql('before')} AND {states.state_open_sql('after')} AS reopened
        FROM events e
        LEFT JOIN states before ON before.project_id = :project
            AND before.name = json_extract(e.payload, '$.state.from')
        LEFT JOIN states after ON after.project_id = :project
            AND after.name = json_extract(e.payload, '$.state.to')
        LEFT JOIN users u ON u.id = e.actor_id
        WHERE e.item_id = :item AND e.type = 'item.updated'
          AND (json_type(e.payload, '$.state') IS NOT NULL
            OR json_type(e.payload, '$.assignee') IS NOT NULL
            OR json_type(e.payload, '$.human_test_pending') IS NOT NULL)
        ORDER BY e.id DESC
    """, {"item": row["item_id"], "project": row["project_id"], "tester": row["human_test_by_id"]})
    latest = next(events, None)
    if latest is None:
        return None, None, None
    # A reassignment invalidates an old handoff. It does not erase the last
    # reopen or invalidate an accepted test by itself.
    accepted = latest if latest["test_accepted"] else None
    reopened = latest if latest["reopened"] else None
    for event in events:
        if reopened is None and event["reopened"]:
            reopened = event
        if accepted is None and reopened is None and event["test_accepted"]:
            accepted = event
        if reopened is not None:
            break
    return latest, reopened, accepted


def _completion_passage(row, saved, terms, *, historical, note):
    notes = [("historical_result" if historical else "recorded_result", "")]
    if note is not None:
        notes.append(("result_comment", f"{row['key']}-{row['seq']}#comment-{note['id']}"))
    checks = saved["checks"]
    # Preserve failures, limitations and a passing observation when mixed.
    best: dict[str, tuple[int, str]] = {}
    for check in checks:
        outcome = check["outcome"]
        scope = " · ".join(filter(None, (check.get("criterion"), check["name"])))
        detail = check.get("detail") or check.get("skip_reason")
        value = f"{scope} — {detail}" if detail else scope
        score = len(terms & _words(value))
        if outcome not in best or score > best[outcome][0]:
            best[outcome] = (score, value)
    for outcome in ("failed", "skipped", "passed"):
        if outcome in best:
            _, value = best[outcome]
            notes.append((f"check_{outcome}", _excerpt(value, terms)))
    if len(checks) > len(best):
        notes.append(("more_checks", str(len(checks) - len(best))))
    return Passage(
        "completion", saved["id"], row["title"], _excerpt(note["body_md"], terms) if note else "",
        saved["created_at"], f"{row['key']}-{row['seq']}", item_id=row["item_id"],
        project_key=row["key"], notes=tuple(notes),
    )


def _discussion(conn, item_id, terms, *, omit, matched):
    from . import comments

    # Select open questions, the newest human answer, a withdrawal and recent
    # discussion separately so that a newer note cannot bury an open question.
    fields = """c.*, author.kind AS author_kind, answerer.kind AS answerer_kind,
                legacy.body_md AS legacy_answer"""
    source = f"""SELECT {fields} FROM comments c
        LEFT JOIN users author ON author.id = c.author_id
        LEFT JOIN users answerer ON answerer.id = c.answered_by
        LEFT JOIN comments legacy ON legacy.id = c.answer_comment_id AND legacy.item_id = c.item_id
        WHERE c.item_id = ? AND """
    ranked = (
        (comments.question_open_sql("c"), "c.id DESC", 2),
        ("c.answered_at IS NOT NULL AND answerer.kind = 'human'", "c.updated_at DESC, c.id DESC", 2),
        ("c.withdrawn_at IS NOT NULL", "c.withdrawn_at DESC, c.id DESC", 1),
        ("c.id = ?", "c.id DESC", 1),
        ("c.withdrawn_at IS NULL", "c.updated_at DESC, c.id DESC", 5),
    )
    seen = set(omit)
    for condition, order, limit in ranked:
        args = (item_id, matched, limit) if condition == "c.id = ?" else (item_id, limit)
        rows = conn.execute(f"{source}{condition} ORDER BY {order} LIMIT ?", args)
        for comment in rows:
            if comment["id"] in seen:
                continue
            seen.add(comment["id"])
            notes: tuple[tuple[str, str], ...]
            if comment["withdrawn_at"]:
                notes = (("withdrawn_question", _excerpt(comment["withdrawn_reason"] or "", terms)),)
            elif comment["answered_at"]:
                answer = comment["answer_text"] or comment["legacy_answer"] or ""
                key = "human_answer" if comment["answerer_kind"] == "human" else "recorded_answer"
                notes = ((key, _excerpt(answer, terms)),)
            elif comment["kind"] == "question":
                notes = (("open_question", ""),)
                if comment["recommended_answer"]:
                    notes += (("proposed_answer", _excerpt(comment["recommended_answer"], terms)),)
            else:
                key = "human_note" if comment["author_kind"] == "human" else "discussion_note"
                notes = ((key, ""),)
            yield comment, notes


def _finding_passages(conn, row, ref, terms):
    # Linking or conversion already creates a normal relation. Read only the
    # finding here, without following a decision's target or returning its reason.
    findings = conn.execute("""
        SELECT f.*, d.reason AS rejection_reason
        FROM evaluation_findings f
        LEFT JOIN evaluation_decisions d ON d.id = (
            SELECT id FROM evaluation_decisions WHERE finding_id = f.id AND decision = 'rejected'
            ORDER BY id DESC LIMIT 1
        )
        WHERE f.item_id = ?
        ORDER BY (f.status = 'open') DESC, f.id DESC LIMIT 2
    """, (row["item_id"],))
    for finding in findings:
        status = {"open": "open_finding", "rejected": "rejected_finding"}.get(finding["status"], "linked_finding")
        yield Passage(
            "finding", finding["id"], finding["title"],
            _excerpt("\n\n".join(filter(None, (finding["notes_md"], finding["evidence_md"]))), terms),
            finding["created_at"], ref, item_id=row["item_id"], project_key=row["key"],
            notes=((status, _excerpt(finding["rejection_reason"] or "", terms)),),
        )


def _ticket_bundle(conn, params, passage, terms, *, row=None, related_to=None):
    from . import comments, completion

    if row is None:
        row = conn.execute(f"""
            SELECT {_TICKET_FIELDS}, i.id, i.updated_at {_TICKET_FROM}
            WHERE {_ticket_scope()} AND i.id = :anchor
        """, {**params, "anchor": passage.item_id}).fetchone()
    if row is None:
        return []
    item_id = row["item_id"]
    latest, reopened, accepted = _ticket_transitions(conn, row)
    saved = completion.latest(conn, item_id)
    recorded = completion.serialize(saved) if saved is not None else None
    result_note = comments.get(conn, recorded["comment_id"]) if recorded and recorded["comment_id"] else None
    if result_note is not None and result_note["item_id"] != item_id:
        result_note = None
    edited_result = bool(result_note is not None and recorded and result_note["body_md"] != recorded["result_md"])
    historical = bool(recorded and (
        edited_result
        or (row["grp"] != "completed" and not row["human_test_pending"])
        or (reopened and reopened["created_at"] >= recorded["created_at"])
        or conn.execute("""
            SELECT 1 FROM item_content_revisions
            WHERE item_id = ? AND created_at > ? LIMIT 1
        """, (item_id, recorded["created_at"])).fetchone()
    ))
    notes = [("ticket_description", ""), ("ticket_state", row["state"] or "")]
    if related_to:
        notes.insert(0, ("related_ticket", related_to))
    if reopened and row["grp"] not in ("completed", "cancelled"):
        notes.append(("reopened", str(reopened["id"])))
    if row["human_test_pending"]:
        notes.append(("pending_test", ""))
    elif accepted and row["grp"] == "completed":
        notes.append(("accepted_test", str(accepted["id"])))
    elif row["human_test_by_id"] and row["grp"] not in ("completed", "cancelled"):
        notes.append(("required_test", ""))
    if not (recorded and not historical and any(c["outcome"] == "passed" for c in recorded["checks"])):
        if not (accepted and row["grp"] == "completed"):
            notes.append(("missing_check", ""))
    ticket = replace(_ticket_passage(row, "ticket", _excerpt(row["description_md"], terms)), notes=tuple(notes))
    bundle = [ticket]
    omit = set()
    if recorded:
        if result_note is not None and not edited_result:
            omit.add(result_note["id"])
        bundle.append(_completion_passage(
            row, recorded, terms, historical=historical, note=None if edited_result else result_note,
        ))
        if any(c["outcome"] == "failed" for c in recorded["checks"]):
            prior = completion.latest_verified(conn, item_id, before_id=recorded["id"])
            if prior is not None:
                bundle.append(_completion_passage(row, completion.serialize(prior), terms, historical=True, note=None))
    if latest and latest["handover_id"]:
        note = comments.get(conn, latest["handover_id"])
        if note is not None and note["item_id"] == item_id:
            omit.add(note["id"])
            bundle.append(Passage(
                "comment", note["id"], row["title"], _excerpt(note["body_md"], terms),
                note["updated_at"], ticket.ref, item_id=item_id, project_key=row["key"],
                notes=(("handover", ""),),
            ))
    findings = list(_finding_passages(conn, row, ticket.ref, terms))
    matched = result_note["id"] if edited_result and result_note is not None else (
        passage.source_id if passage.kind == "comment" else None
    )
    for comment, comment_notes in _discussion(conn, item_id, terms, omit=omit, matched=matched):
        bundle.append(Passage(
            "comment", comment["id"], row["title"], _excerpt(comment["body_md"], terms),
            comment["updated_at"], ticket.ref, item_id=item_id, project_key=row["key"], notes=comment_notes,
        ))
        if len(bundle) >= (6 if not related_to else 4):
            break
    return [*bundle, *findings]


def search(
    conn: sqlite3.Connection, project_id: int | None, *, project_key: str,
    query: str | None, ticket_context: dict | None, reuse_tickets: bool,
    supplemental: bool = False,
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
    results = _decision_hits(conn, params, text, terms) if project_id is not None else []
    if supplemental:
        # Active pauses already appear as complete stop conditions.
        results = [hit for hit in results if ("active_pause", "") not in hit.notes]
    seen_items = set()
    seen_pages = set()
    anchors = 0
    neighbors = 0
    for passage, _, _ in hits:
        if passage.kind == "wiki":
            if passage.source_id not in seen_pages:
                seen_pages.add(passage.source_id)
                results.append(passage)
        elif passage.item_id not in seen_items:
            seen_items.add(passage.item_id)
            if anchors >= MAX_ANCHORS:
                continue
            anchors += 1
            bundle = _ticket_bundle(conn, params, passage, terms)
            if not bundle:
                continue
            if supplemental and passage.item_id == params["current_item"]:
                # The full description and discussion are already in work context.
                bundle = [replace(hit, excerpt="") if hit.kind == "completion" else hit
                          for hit in bundle if hit.kind in ("completion", "finding")]
            anchor_index = len(results)
            results.extend(bundle[:2])
            if neighbors < MAX_NEIGHBORS and (ticket_context is None or passage.item_id == params["current_item"]):
                adjacent = _direct_neighbors(conn, params, passage.item_id, seen_items)
                linked = []
                for row in adjacent[:MAX_NEIGHBORS - neighbors]:
                    seen_items.add(row["item_id"])
                    linked.append(_ticket_bundle(conn, params, passage, terms, row=row, related_to=passage.ref))
                neighbors += len(linked)
                if len(linked) > 1 and not supplemental:
                    results[anchor_index] = replace(bundle[0], notes=(*bundle[0].notes, ("multiple_neighbors", "")))
                # Surface each candidate before their additional discussion.
                for related in linked:
                    results.extend(related[:2])
                for related in linked:
                    results.extend(related[2:])
            results.extend(bundle[2:])
        if len(results) >= MAX_RESULTS:
            break
    return results[:MAX_RESULTS]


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
