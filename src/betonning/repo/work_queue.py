"""Read-only project scheduling. Only the selected ticket needs its full text."""
from __future__ import annotations

import heapq
import sqlite3
from collections import Counter, defaultdict

from .. import credential_policy
from ..models import PRIORITIES
from ..outbound import outbound
from . import (
    access, comments, execution, guardrails, item_reads, items,
    model_classes, relations, states, users,
)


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
    degrees = Counter()
    for ref in ready:
        for earlier in advice.get(ref, ()):
            if earlier in ready:
                following[earlier].append(ref)
                degrees[ref] += 1
    ranked = sorted((PRIORITIES.index(row["priority"]), row["seq"], ref)
                    for ref, row in ready.items())
    available = [entry for entry in ranked if not degrees[entry[2]]]
    emitted = set()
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


def _selected(conn, row, summary, allowed):
    ticket = items.get_required(conn, row["id"])
    delivery = guardrails.delivery_context(conn, ticket["project_id"], item_id=ticket["id"])
    detail = relations.for_item_detail(conn, row["id"])
    if allowed is not None:
        for kind, targets in detail.items():
            detail[kind] = [t for t in targets if t["ref"].rsplit("-", 1)[0] in allowed]
    return {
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
        "relations_detail": {kind: targets for kind, targets in detail.items() if targets},
    }


def work_queue(conn: sqlite3.Connection, project, user, *, limit: int, next_only: bool) -> dict:
    key, pid = project["key"], project["id"]
    allowed = credential_policy.projects(user)
    visible = users.visible_queue_ids(conn, user)
    can_work = (not project["archived_at"] and "write" in credential_policy.scopes(user)
                and access.effective_level(conn, pid, user) == "assign")
    rows = conn.execute(
        f"""SELECT i.id, i.seq, i.title, i.priority, i.workload, i.assignee_id,
                   a.handle AS assignee, t.handle AS human_test_by, i.human_test_pending,
                   s.name AS state, s.grp, s.blocks_work, i.locked_at, i.deferred_until,
                   EXISTS(SELECT 1 FROM comments c WHERE c.item_id=i.id
                          AND {comments.question_open_sql('c')}) AS question
            FROM items i LEFT JOIN states s ON s.id=i.state_id
            LEFT JOIN users a ON a.id=i.assignee_id LEFT JOIN users t ON t.id=i.human_test_by_id
            WHERE i.project_id=? AND i.archived_at IS NULL AND {states.state_open_sql('s')}
              AND {items.task_sql('i')}
            ORDER BY i.seq""", (pid,),
    ).fetchall()
    ids = [row["id"] for row in rows]
    signals = items.work_signals_bulk(conn, ids)
    links = {}
    for start in range(0, len(ids), 500):
        links.update(items._relations_bulk(conn, ids[start:start + 500]))
    ready, graph, advice = {}, {}, {}
    blocked, waiting = [], []
    counts = Counter()
    for row in rows:
        ref = f"{key}-{row['seq']}"
        signal = signals[row["id"]]
        deps = signal["blocked_by"]
        graph[ref] = deps
        rel = links.get(row["id"], {})
        if row["human_test_pending"] or row["question"]:
            waiting.append({"ref": ref, "reason": "human_test" if row["human_test_pending"] else "question"})
        elif row["deferred_until"] or row["state"] == "deferred":
            counts["deferred"] += 1
        elif row["grp"] == "backlog":
            counts["backlog"] += 1
        elif row["grp"] == "started":
            counts["in_progress"] += 1
        elif row["grp"] != "unstarted" or row["blocks_work"] or row["locked_at"]:
            counts["unavailable"] += 1
        elif not can_work or (row["assignee_id"] is not None and row["assignee_id"] not in visible):
            counts["not_assignable"] += 1
        elif rel.get("duplicate_of") or (signal["execution"] or {}).get("status") in execution.ACTIVE:
            counts["unavailable"] += 1
        elif deps:
            shown = [r for r in deps if allowed is None or r.rsplit("-", 1)[0] in allowed]
            entry = {"ref": ref, "waiting_for": shown}
            if len(shown) < len(deps):
                entry["restricted_blocker"] = True
            blocked.append(entry)
        else:
            ready[ref] = row
            advice[ref] = rel.get("prefer_after", [])


    order = list(_ordered(ready, advice))
    result = {
        "project": key, "ready_count": len(order), "blocked_count": len(blocked),
        "backlog_count": counts["backlog"], "in_progress_count": counts["in_progress"],
        "deferred_count": counts["deferred"], "not_assignable_count": counts["not_assignable"],
        "unavailable_count": counts["unavailable"], "waiting_for_human_count": len(waiting),
        "waiting_for_human": waiting[:limit], "cycles": _cycles(graph, limit),
    }
    if not order:
        result["reason"] = outbound("queue.empty" if can_work else "queue.unavailable")
    selected = order[:1] if next_only else order[:limit]
    labels = items._labels_bulk(conn, [ready[ref]["id"] for ref in selected])
    mapping = model_classes.get_all(conn).get(user["handle"], {}) if user["kind"] == "agent" else {}
    summaries = []
    for ref in selected:
        row = ready[ref]
        cls = next((c for c in reversed(model_classes.CLASSES) if c in labels.get(row["id"], [])), None)
        summaries.append({
            "ref": ref, "title": row["title"], "priority": row["priority"],
            "assignee": row["assignee"], "workload": row["workload"], "work_class": cls,
            "model_for_you": {"class": cls, "model": mapping[cls]} if cls in mapping else None,
            "human_test_by": row["human_test_by"],
            "prefer_after": [peer for peer in advice[ref] if peer in ready],
        })
    if next_only:
        if not selected:
            return {**result, "item": None, "blocked": blocked[:limit]}
        ref = selected[0]
        return {"project": key, "item": _selected(conn, ready[ref], summaries[0], allowed),
                "reason": outbound("queue.choice", priority=ready[ref]["priority"])}
    return {**result, "ready": summaries, "blocked": blocked[:limit],
            "parallel_possible": len(order) > 1, "human_test_required": [r["ref"] for r in summaries if r["human_test_by"]]}
