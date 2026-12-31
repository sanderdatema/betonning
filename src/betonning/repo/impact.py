"""Project-local impact suggestions backed by bounded, inspectable evidence."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from ..outbound import outbound
from . import evaluation, guardrails, items, states

_HISTORY_LIMIT = 250
_FINDING_LIMIT = 100
_RESULT_LIMIT = 8
_GUARDRAIL_LIMIT = 30
_TEXT_LIMIT = 4000

_WORD = re.compile(r"[^\W_]+")
_CAMEL_CASE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_COMMON = frozenset("""
    aan actie aangepaste aanpassen alleen alle andere daarna deze door een eerst enkele
    ervoor gaat geen geeft gedrag hebben heeft hier huidige iets kunnen maar meer met
    moet naar nodig nieuwe nieuw niets nog onder omdat onze ook over plan opnieuw
    stap stappen taak testen test toevoegen update uitvoeren vanuit vast voor volgens
    wordt worden wijzig wijziging wijzigingen zelf zodat zullen zonder zijn
    als bij dat dit die het hun je kan met name om op te van via welke zorg
    advies applicatie toepassing gebruiker gebruikers gebruik gebruikt systeem
    beschikbaar duidelijk eenvoudig functionaliteit inclusief mogelijk oplossing
    ondersteuning resultaat werken bestaande betreffende ervoor zorgen
    about action add allows also and apply based before both change changes check
    checks code confirm current does done each ensure existing failed feature fix
    fixed for from given have how implement implementation into issue linked manage
    more next new only open existing pass passed plan project record result review
    should some states steps task test testing tests that their then these this
    through ticket todo update use using were what when where which will with work would
    all are can its the via your application available behavior functionality
    includes including make provide support system user users working ensure
""".split())


@dataclass(frozen=True)
class Text:
    field: str
    value: str
    terms: frozenset[str]


@dataclass(frozen=True)
class Subject:
    identity: dict
    title: str
    text: tuple[Text, ...]
    files: frozenset[str]
    version: str | None
    state: str | None = None
    state_group: str | None = None
    completion: dict | None = None
    findings: tuple[dict, ...] = ()
    searchable: bool = True


def _terms(value: str) -> frozenset[str]:
    return frozenset(
        word for word in _WORD.findall(_CAMEL_CASE.sub(" ", value).casefold())
        if len(word) >= 3 and not word.isdecimal() and word not in _COMMON
    )


def _texts(fields: dict, *names: str) -> tuple[Text, ...]:
    return tuple(
        Text(name, fields[name][:_TEXT_LIMIT], _terms(fields[name][:_TEXT_LIMIT]))
        for name in names if fields.get(name)
    )


def _best_text_match(wanted: frozenset[str], fields: tuple[Text, ...]) -> dict | None:
    best_terms: frozenset[str] = frozenset()
    best_field = None
    for field in fields:
        shared = wanted & field.terms
        # A long description and a large plan can share incidental vocabulary.
        # Require a meaningful fraction of one side or several specific terms.
        if len(shared) < 2 or (len(shared) < 4 and len(shared) * 3 < min(len(wanted), len(field.terms))):
            continue
        if len(shared) > len(best_terms):
            best_field, best_terms = field, shared
    if best_field is None:
        return None
    # Prefer the start of the first matching sentence over a generic introduction.
    match = next(
        (word for word in _WORD.finditer(best_field.value) if _terms(word.group()) & best_terms),
        None,
    )
    start = max(0, match.start() - 35) if match else 0
    return {
        "field": best_field.field,
        "terms": sorted(best_terms)[:6],
        "excerpt": " ".join(best_field.value[start:start + 180].split()),
    }


def _draft_subject(index: int, draft: dict) -> Subject:
    identity = {"index": index}
    if draft["key"]:
        identity["key"] = draft["key"]
    return Subject(
        identity, draft["title"], _texts(draft, "title", "scope", "description_md", "plan_md"),
        frozenset(path.strip() for path in draft["files"] if path.strip()), draft["interface_version"],
    )


_HISTORY_SELECT = """
    SELECT i.id, i.seq, i.title, substr(i.description_md, 1, ?) AS description_md,
           substr(i.plan_md, 1, ?) AS plan_md, s.name AS state, s.grp AS state_group,
           c.scope, c.files_json, c.interface_version, w.request_json
    FROM items i
    LEFT JOIN states s ON s.id = i.state_id
    LEFT JOIN item_coordination c ON c.item_id = i.id
    LEFT JOIN work_completions w ON w.id = (
        SELECT id FROM work_completions WHERE item_id = i.id ORDER BY id DESC LIMIT 1
    )
    WHERE i.project_id = ?
"""


def _subject_from_row(row: sqlite3.Row, project_key: str, findings: tuple[dict, ...], *, searchable: bool) -> Subject:
    completion = None
    if row["request_json"] and row["state_group"] == "completed":
        completion = json.loads(row["request_json"])
        completion["checks_md"] = "\n".join(check["name"] for check in completion["checks"])
    files = json.loads(row["files_json"]) if row["files_json"] else []
    return Subject(
        {"ref": f"{project_key}-{row['seq']}"}, row["title"],
        _texts(dict(row), "title", "scope", "description_md", "plan_md"),
        frozenset(files), row["interface_version"], row["state"],
        row["state_group"], completion, findings, searchable,
    )


def _target_seq(target: str, project_key: str) -> int | None:
    # Validate within the bounded range of IDs supported by SQLite.
    key, _, seq = target.strip().rpartition("-")
    if key.upper() != project_key or not re.fullmatch(r"[0-9]{1,18}", seq):
        return None
    return int(seq)


def _declared_targets(draft: dict) -> list[tuple[str, str, str | None]]:
    targets: list[tuple[str, str, str | None]] = [(target, "blocked_by", None) for target in draft["blocked_by"]]
    targets.extend((link["target"], "prefer_after", link["reason"]) for link in draft["prefer_after"])
    targets.extend((target, "relates_to", None) for target in draft["relates_to"])
    if draft["parent"]:
        targets.append((draft["parent"], "parent", None))
    return targets


def _history(conn, project: sqlite3.Row, targets: set[int], excluded: set[int]) -> tuple[list[Subject], bool]:
    project_id, key = project["id"], project["key"]
    findings = evaluation.recent_reviewed_for_project(conn, project_id, limit=_FINDING_LIMIT + 1)
    findings_by_item: dict[int, list[dict]] = {}
    for finding in findings[:_FINDING_LIMIT]:
        findings_by_item.setdefault(finding["item_id"], []).append(finding)
    rows = conn.execute(
        _HISTORY_SELECT + f""" AND {items.task_sql('i')}
            AND i.seq NOT IN (SELECT value FROM json_each(?))
            AND (s.grp = 'completed' OR (i.archived_at IS NULL AND s.grp IS NOT 'cancelled'))
            ORDER BY i.updated_at DESC, i.id DESC LIMIT ?""",
        (_TEXT_LIMIT, _TEXT_LIMIT, project_id, json.dumps(sorted(excluded)), _HISTORY_LIMIT + 1),
    ).fetchall()
    truncated = len(rows) > _HISTORY_LIMIT
    rows = rows[:_HISTORY_LIMIT]
    recent = {row["seq"] for row in rows}
    missing_seqs = targets - excluded - recent
    missing_finding_items = findings_by_item.keys() - {row["id"] for row in rows}
    if missing_seqs or missing_finding_items:
        rows.extend(conn.execute(
            _HISTORY_SELECT + f""" AND {items.task_sql('i')}
                AND i.seq NOT IN (SELECT value FROM json_each(?))
                AND (i.seq IN (SELECT value FROM json_each(?))
                     OR i.id IN (SELECT value FROM json_each(?))) ORDER BY i.seq""",
            (_TEXT_LIMIT, _TEXT_LIMIT, project_id, json.dumps(sorted(excluded)),
             json.dumps(sorted(missing_seqs)), json.dumps(sorted(missing_finding_items))),
        ))
    return [
        _subject_from_row(
            row, key, tuple(findings_by_item.get(row["id"], [])),
            searchable=row["seq"] in recent or row["id"] in findings_by_item,
        )
        for row in rows
    ], truncated or len(findings) > _FINDING_LIMIT


def _historical_evidence(wanted, candidate: Subject, draft_files, topical: dict | None) -> list[dict]:
    evidence = []
    if candidate.completion:
        completion = candidate.completion
        match = _best_text_match(wanted, _texts(completion, "result_md", "checks_md"))
        shared = sorted(draft_files.intersection(completion["files"]))
        if match or (topical and shared):
            outcomes = {status: sum(check["outcome"] == status for check in completion["checks"])
                        for status in ("passed", "failed", "skipped")}
            evidence.append({
                "type": "completion", "files": shared[:5], "checks": outcomes,
                "result_excerpt": completion["result_md"][:180], **(match or {}),
            })
    for finding in candidate.findings:
        match = _best_text_match(wanted, _texts(finding, "title", "evidence_md", "notes_md"))
        if match:
            evidence.append({
                "type": "reviewed_finding", "finding_ref": finding["finding_ref"],
                "status": finding["status"], "followup_ref": finding["followup_ref"], **match,
            })
            break
    return evidence


def _recommend(draft, wanted, candidate, declared):
    evidence = []
    shared = sorted(draft.files & candidate.files)
    mismatch = bool(shared and draft.version and candidate.version and draft.version != candidate.version)
    if shared:
        evidence.append({"type": "shared_files", "files": shared[:5], "count": len(shared)})
    completed_files = draft.files.intersection(candidate.completion["files"]) if candidate.completion else set()
    if completed_files.difference(shared):
        evidence.append({
            "type": "shared_completion_files", "files": sorted(completed_files)[:5],
            "count": len(completed_files),
        })
    if mismatch:
        evidence.append({"type": "interface_mismatch", "draft_version": draft.version,
                         "target_version": candidate.version})
    topical = _best_text_match(wanted, candidate.text)
    if topical:
        evidence.append({"type": "topic_match", **topical})
    historical = _historical_evidence(wanted, candidate, draft.files, topical)
    evidence.extend(historical)

    suggestion = None
    risk = None
    if mismatch:
        suggestion, risk = (90, "warning", "interface_mismatch"), "verify_interface"
    elif shared and candidate.state_group == "started":
        suggestion, risk = (85, "prefer_after", "active_shared_files"), "verify_shared_files"
    elif shared or completed_files:
        suggestion, risk = (80, "warning", "shared_files"), "verify_shared_files"
    elif topical and draft.version and draft.version == candidate.version:
        evidence.append({"type": "interface_match", "version": draft.version})
        suggestion, risk = (70, "warning", "shared_interface"), "verify_interface"
    elif historical:
        suggestion, risk = (60, "relates_to", historical[0]["type"]), "review_prior_evidence"
    elif topical:
        title_terms: frozenset[str] = next((field.terms for field in draft.text if field.field == "title"), frozenset())
        title_overlap = len(title_terms.intersection(topical["terms"]))
        suggestion = (40 + len(topical["terms"]) + min(title_overlap, 3) * 2, "relates_to", "topic_match")
    if declared:
        link_type, reason = declared
        evidence.insert(0, {"type": "declared_link", "relation": link_type})
        score = {"blocked_by": 120, "prefer_after": 110, "relates_to": 100, "parent": 100}[link_type]
        result = score, "relates_to" if link_type == "parent" else link_type, reason or outbound(f"impact.{link_type}")
    elif suggestion:
        score, kind, message = suggestion
        result = score, kind, outbound(f"impact.{message}")
    else:
        return None
    score, kind, reason = result
    # Expose the specific evidence alongside the localized summary.
    if not (declared and declared[1]):
        if shared:
            reason = f"{reason}: {', '.join(shared[:5])}"
        elif completed_files:
            reason = f"{reason}: {', '.join(sorted(completed_files)[:5])}"
        elif topical:
            reason = f"{reason}: {', '.join(topical['terms'])}"
        elif historical and historical[0].get("terms"):
            reason = f"{reason}: {', '.join(historical[0]['terms'])}"
    return score, {
        **candidate.identity, "title": candidate.title, "state": candidate.state,
        "closed": states.is_closed_group(candidate.state_group), "kind": kind, "reason": reason,
        "regression_risk": risk, "evidence": evidence,
    }


def preview(conn: sqlite3.Connection, project: sqlite3.Row, drafts: list[dict], excluded: list[str]) -> dict:
    key = project["key"]
    subjects = [_draft_subject(index, draft) for index, draft in enumerate(drafts)]
    batch_keys = {draft["key"]: index for index, draft in enumerate(drafts) if draft["key"]}
    links: dict[tuple[int, tuple[str, int | str]], tuple[str, str | None]] = {}
    symmetric_links = []
    target_seqs = set()
    for index, draft in enumerate(drafts):
        for target, relation, reason in _declared_targets(draft):
            if target in batch_keys:
                target_identity: tuple[str, int | str] = ("index", batch_keys[target])
            else:
                seq = _target_seq(target, key)
                if seq is None:
                    continue
                target_seqs.add(seq)
                target_identity = ("ref", f"{key}-{seq}")
            links.setdefault((index, target_identity), (relation, reason))
            if relation == "relates_to" and target in batch_keys:
                symmetric_links.append(((batch_keys[target], ("index", index)), (relation, reason)))
    for pair, link in symmetric_links:
        links.setdefault(pair, link)
    excluded_seqs = {seq for ref in excluded if (seq := _target_seq(ref, key)) is not None}
    history, history_truncated = _history(conn, project, target_seqs, excluded_seqs)

    response = []
    rules_by_labels = {}
    candidates = [*subjects, *history]
    for index, (draft, subject) in enumerate(zip(drafts, subjects, strict=True)):
        wanted = frozenset().union(*(field.terms for field in subject.text))
        ranked = []
        for candidate in candidates:
            if candidate is subject:
                continue
            field = "index" if "index" in candidate.identity else "ref"
            declared = links.get((index, (field, candidate.identity[field])))
            if not declared and not candidate.searchable:
                continue
            if recommendation := _recommend(subject, wanted, candidate, declared):
                ranked.append(recommendation)
        ranked.sort(key=lambda result: result[0], reverse=True)
        labels = tuple(sorted(set(draft["labels"] or [])))
        if labels not in rules_by_labels:
            rules_by_labels[labels] = guardrails.for_draft(
                conn, project["id"], labels, limit=_GUARDRAIL_LIMIT + 1,
            )
        rules = rules_by_labels[labels]
        response.append({
            **subject.identity, "recommendations": [result for _, result in ranked[:_RESULT_LIMIT]],
            "truncated": len(ranked) > _RESULT_LIMIT,
            "applicable_guardrails": rules[:_GUARDRAIL_LIMIT],
            "guardrails_truncated": len(rules) > _GUARDRAIL_LIMIT,
        })
    return {"items": response, "history_truncated": history_truncated}
