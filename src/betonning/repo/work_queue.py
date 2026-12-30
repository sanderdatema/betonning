"""Read-only project scheduling. Only the selected ticket needs its full text."""
from __future__ import annotations

import hashlib
import heapq
import json
import sqlite3
from collections import Counter, OrderedDict, defaultdict
from threading import Lock
from typing import Literal
from uuid import uuid4

from .. import credential_policy
from ..models import PRIORITIES
from ..outbound import outbound
from . import (
    access, comments, decisions, execution, freshness, guardrails, item_reads, items,
    model_classes, relations, states, users,
)

QueueDetail = Literal["compact", "execution", "full"]

# Only fingerprints of exposed snapshots are kept. Older revisions and revisions
# from another server process safely fall back to a fresh authorized snapshot.
_REVISION_NAMESPACE = uuid4().hex
_REVISION_LIMIT = 256
_revisions: OrderedDict[str, tuple[tuple, dict[str, str]]] = OrderedDict()
_revisions_lock = Lock()


def _fingerprint(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _revisioned(result, scope, previous_revision, *, next_only):
    field = "item" if next_only else "ready"
    selection = ([result[field]] if result[field] else []) if next_only else result[field]
    metadata = {key: value for key, value in result.items() if key != field}
    fingerprints = {item["ref"]: _fingerprint(item) for item in selection}
    order = list(fingerprints)
    revision = _fingerprint([_REVISION_NAMESPACE, scope, metadata, fingerprints, order])
    with _revisions_lock:
        prior = _revisions.get(previous_revision) if previous_revision is not None else None
        if previous_revision is not None and prior is not None and prior[0] == scope:
            _revisions.move_to_end(previous_revision)
        else:
            prior = None
        _revisions[revision] = (scope, fingerprints)
        _revisions.move_to_end(revision)
        if len(_revisions) > _REVISION_LIMIT:
            _revisions.popitem(last=False)
    if prior is None:
        return {**result, "status": "full", "revision": revision}

    before = prior[1]
    return {
        **metadata,
        "status": "unchanged" if revision == previous_revision else "changed",
        "revision": revision,
        "added": [item for item in selection if item["ref"] not in before],
        "changed": [item for item in selection
                    if item["ref"] in before and before[item["ref"]] != fingerprints[item["ref"]]],
        "removed": [ref for ref in before if ref not in fingerprints],
        "order": order,
    }


def _cycles(graph, limit):
    """Report actual back-edge paths, never the downstream tickets waiting on them."""
    seen, cycles = set(), []
    for root in graph:
        if root in seen:
            continue
        path = {}
        stack = [(root, iter(graph[root]))]
        while stack:
            node, edges = stack[-1]
            path[node] = len(stack) - 1
            seen.add(node)
            target = next(edges, None)
            if target is None:
                stack.pop()
                del path[node]
            elif target in path:
                cycles.append([n for n, _ in stack[path[target]:]])
                if len(cycles) >= limit:
                    return cycles
            elif target in graph and target not in seen:
                stack.append((target, iter(graph[target])))
    return cycles


def _ordered(ready, advice):
    """Respect preferences between eligible peers. Break soft ties and loops by priority."""
    following = defaultdict(list)
    degrees: Counter[str] = Counter()
    for ref in ready:
        for earlier in advice.get(ref, ()):
            if earlier in ready:
                following[earlier].append(ref)
                degrees[ref] += 1
    ranked = sorted((PRIORITIES.index(row["priority"]), row["seq"], ref)
                    for ref, row in ready.items())
    available = [entry for entry in ranked if not degrees[entry[2]]]
    emitted: set[str] = set()
    fallback = iter(ranked)
    while len(emitted) < len(ready):
        if available:
            _, _, ref = heapq.heappop(available)
        else:
            ref = next(r for _, _, r in fallback if r not in emitted)
        emitted.add(ref)
        yield ref
        for other in following[ref]:
            degrees[other] -= 1
            if not degrees[other] and other not in emitted:
                row = ready[other]
                heapq.heappush(available, (PRIORITIES.index(row["priority"]), row["seq"], other))


def _selected(conn, row, summary, allowed, *, next_only):
    ticket = items.get_required(conn, row["id"])
    delivery = guardrails.delivery_context(conn, ticket["project_id"], item_id=ticket["id"])
    related = relations.for_item_detail(conn, row["id"])
    if allowed is not None:
        for kind, targets in related.items():
            related[kind] = [t for t in targets if t["ref"].rsplit("-", 1)[0] in allowed]
    detail = {
        **summary,
        "state": row["state"],
        "updated_at": ticket["updated_at"],
        "last_event_id": item_reads.last_event_id(conn, row["id"]),
        "description_md": ticket["description_md"],
        "has_comments": comments.count_for_item(conn, row["id"]) > 0,
        "plan_md": ticket["plan_md"],
        "has_plan": bool(ticket["plan_md"]),
        "content_revision": ticket["content_revision"],
        **delivery,
        # Keep the existing REST projection for clients using the old split.
        "project_guardrails": [r for r in delivery["applicable_guardrails"] if r["scope_kind"] == "project"],
        "guardrail_md": None,
        "relations_detail": {kind: targets for kind, targets in related.items() if targets},
    }
    if next_only:
        detail["freshness"] = freshness.for_item(conn, ticket)
    return detail


def can_assign(conn, project, user, *, level=None):
    return (not project["archived_at"] and "write" in credential_policy.scopes(user)
            and (level or access.effective_level(conn, project["id"], user)) == "assign")


def ticket_rows(conn, project_id, *, sequences=None):
    """Read live queue rows or the full lifecycle of a specific selection."""
    if sequences is None:
        selected = f"i.archived_at IS NULL AND {states.state_open_sql('s')}"
        params = ()
    elif not sequences:
        return []
    else:
        selected = "i.seq IN (" + ",".join("?" for _ in sequences) + ")"
        params = tuple(sequences)
    return conn.execute(
        f"""SELECT i.id, i.seq, i.title, i.priority, i.workload, i.assignee_id, i.coordination_only,
                   i.content_revision, COALESCE(i.plan_md, '') != '' AS has_plan,
                   a.handle AS assignee, t.handle AS human_test_by, i.human_test_pending,
                   s.name AS state, s.grp, s.blocks_work, i.locked_at, i.deferred_until,
                   i.archived_at, (SELECT c.id FROM comments c WHERE c.item_id=i.id
                          AND {comments.question_open_sql('c')}
                          ORDER BY c.id LIMIT 1) AS question
            FROM items i LEFT JOIN states s ON s.id=i.state_id
            LEFT JOIN users a ON a.id=i.assignee_id LEFT JOIN users t ON t.id=i.human_test_by_id
            WHERE i.project_id=? AND {selected} AND {items.task_sql('i')}
            ORDER BY i.seq""", (project_id, *params),
    ).fetchall()


def work_inputs(conn, project_id, rows):
    ids = [row["id"] for row in rows]
    signals = items.work_signals_bulk(conn, ids)
    pauses = decisions.pauses_by_item(conn, project_id, ids)
    links = {}
    for start in range(0, len(ids), 500):
        links.update(items._relations_bulk(conn, ids[start:start + 500]))
    return signals, pauses, links


def eligibility(row, *, can_work, visible, signal, pauses, links):
    if row["human_test_pending"]:
        return "human_test"
    if row["question"]:
        return "question"
    if row["deferred_until"] or row["state"] == "deferred":
        return "deferred"
    if row["grp"] in ("backlog", "started"):
        return "backlog" if row["grp"] == "backlog" else "in_progress"
    if row["grp"] != "unstarted" or row["blocks_work"] or row["locked_at"]:
        return "unavailable"
    if not can_work or (row["assignee_id"] is not None and row["assignee_id"] not in visible):
        return "not_assignable"
    if links.get("duplicate_of") or (signal["execution"] or {}).get("status") in execution.ACTIVE:
        return "unavailable"
    if pauses:
        return "paused"
    return "blocked" if signal["blocked_by"] else "ready"


def visible_blockers(deps, allowed):
    shown = [r for r in deps if allowed is None or r.rsplit("-", 1)[0] in allowed]
    entry: dict[str, list[str] | bool] = {"waiting_for": shown}
    if len(shown) < len(deps):
        entry["restricted_blocker"] = True
    return entry


def subtask_waits(conn, parent_ids, allowed, *, signals=None):
    """Return a reason when every remaining direct child is waiting."""
    if not parent_ids:
        return {}
    children = defaultdict(list)
    for start in range(0, len(parent_ids), 500):
        ids = parent_ids[start:start + 500]
        marks = ",".join("?" for _ in ids)
        for child in conn.execute(
            f"""SELECT i.id, i.parent_id, p.key AS project,
                       i.human_test_pending OR EXISTS (
                           SELECT 1 FROM comments c WHERE c.item_id=i.id
                               AND {comments.question_open_sql('c')}
                       ) AS awaiting_human
                FROM items i JOIN projects p ON p.id=i.project_id
                LEFT JOIN states s ON s.id=i.state_id
                WHERE i.parent_id IN ({marks}) AND i.archived_at IS NULL
                    AND ({states.state_open_sql('s')} OR i.human_test_pending)
                    AND {items.task_sql('i')}""", ids,
        ):
            children[child["parent_id"]].append(child)

    signals = signals or {}
    missing = [c["id"] for group in children.values() for c in group
               if not c["awaiting_human"] and c["id"] not in signals]
    child_signals = signals | items.work_signals_bulk(conn, missing) if missing else signals
    result = {}
    for parent_id, group in children.items():
        human = dependencies = restricted = False
        for child in group:
            if child["awaiting_human"]:
                human = True
            elif child_signals[child["id"]]["blocked_by"]:
                dependencies = True
            else:
                break
            if allowed is not None and child["project"] not in allowed:
                restricted = True
        else:
            if restricted:
                reason = "restricted"
            elif human and dependencies:
                reason = "human_review_and_dependencies"
            else:
                reason = "human_review" if human else "dependencies"
            result[parent_id] = {"reason": reason, "message": outbound(f"subtask_wait.{reason}")}
    return result


def work_queue(
    conn: sqlite3.Connection, project, user, *, limit: int, next_only: bool,
    detail: QueueDetail | None = None, previous_revision: str | None = None,
    installation: str | None = None,
) -> dict:
    key, pid = project["key"], project["id"]
    allowed = credential_policy.projects(user)
    visible = users.visible_queue_ids(conn, user)
    if previous_revision is not None and detail is None:
        detail = "execution"
    level = access.effective_level(conn, pid, user) if detail is not None else None
    can_work = can_assign(conn, project, user, level=level)
    rows = ticket_rows(conn, pid)
    signals, pauses_by_item, links = work_inputs(conn, pid, rows)
    subtask_wait_by_item = subtask_waits(
        conn, [row["id"] for row in rows if row["coordination_only"]], allowed, signals=signals,
    )
    ready, graph, advice = {}, {}, {}
    blocked, waiting, paused, coordinating = [], [], [], []
    counts: Counter[str] = Counter()
    for row in rows:
        ref = f"{key}-{row['seq']}"
        signal = signals[row["id"]]
        deps = signal["blocked_by"]
        graph[ref] = deps
        rel = links.get(row["id"], {})
        pauses = pauses_by_item.get(row["id"])
        if pauses:
            paused.append({"ref": ref, "decisions": pauses})
        status = eligibility(row, can_work=can_work, visible=visible, signal=signal, pauses=pauses, links=rel)
        if status in ("human_test", "question"):
            waiting.append({"ref": ref, "reason": status})
        elif status == "blocked":
            blocked.append({"ref": ref, **visible_blockers(deps, allowed)})
        elif status == "ready":
            if wait := subtask_wait_by_item.get(row["id"]):
                coordinating.append({"ref": ref, **wait})
            else:
                ready[ref] = row
                advice[ref] = rel.get("prefer_after", [])
        elif status != "paused":
            counts[status] += 1

    order = list(_ordered(ready, advice))
    subtask_wait = {
        "waiting_for_subtasks_count": len(coordinating),
        "waiting_for_subtasks": coordinating[:limit],
    }
    result = {
        "project": key, "ready_count": len(order), "blocked_count": len(blocked),
        "backlog_count": counts["backlog"], "in_progress_count": counts["in_progress"],
        "deferred_count": counts["deferred"], "not_assignable_count": counts["not_assignable"],
        "unavailable_count": counts["unavailable"], "waiting_for_human_count": len(waiting),
        "waiting_for_human": waiting[:limit], "cycles": _cycles(graph, limit),
        "paused_count": len(paused), "paused": paused[:limit],
        **subtask_wait,
    }
    if not order:
        result["reason"] = outbound("queue.empty" if can_work else "queue.unavailable")
    selected = order[:1] if next_only else order[:limit]
    labels = items._labels_bulk(conn, [ready[ref]["id"] for ref in selected]) if detail != "compact" else {}
    mapping = (model_classes.get_all(conn).get(user["handle"], {})
               if detail != "compact" and user["kind"] == "agent" else {})
    summaries, human_test_required = [], []
    for ref in selected:
        row = ready[ref]
        if row["human_test_by"]:
            human_test_required.append(ref)
        if detail == "compact":
            summaries.append({"ref": ref, "title": row["title"], "priority": row["priority"]})
            continue
        cls = next((c for c in reversed(model_classes.CLASSES) if c in labels.get(row["id"], [])), None)
        summary = {
            "ref": ref, "title": row["title"], "priority": row["priority"],
            "assignee": row["assignee"], "workload": row["workload"], "work_class": cls,
            "model_for_you": {"class": cls, "model": mapping[cls]} if cls in mapping else None,
            "human_test_by": row["human_test_by"],
            "prefer_after": [peer for peer in advice[ref] if peer in ready],
        }
        if row["coordination_only"]:
            summary["coordination_only"] = True
        if detail == "full" or (detail is None and next_only):
            summary = _selected(conn, row, summary, allowed, next_only=next_only)
        elif detail == "execution":
            summary.update(state=row["state"], content_revision=row["content_revision"],
                           has_plan=bool(row["has_plan"]))
        summaries.append(summary)
    if detail is not None:
        result.update(blocked=blocked[:limit], parallel_possible=len(order) > 1,
                      human_test_required=human_test_required)
        if next_only:
            result["item"] = summaries[0] if summaries else None
            if selected:
                result["reason"] = outbound("queue.choice", priority=ready[selected[0]]["priority"])
        else:
            result["ready"] = summaries
        scope = (installation, key, pid, user["id"], user["handle"], sorted(credential_policy.scopes(user)),
                 sorted(allowed) if allowed is not None else None, visible, level,
                 bool(project["archived_at"]), limit, next_only, detail)
        return _revisioned(result, scope, previous_revision, next_only=next_only)
    if next_only:
        if not selected:
            return {**result, "item": None, "blocked": blocked[:limit]}
        ref = selected[0]
        return {"project": key, "item": summaries[0],
                "reason": outbound("queue.choice", priority=ready[ref]["priority"]),
                "paused_count": len(paused), "paused": paused[:limit],
                **(subtask_wait if coordinating else {})}
    return {**result, "ready": summaries, "blocked": blocked[:limit],
            "parallel_possible": len(order) > 1, "human_test_required": human_test_required}
