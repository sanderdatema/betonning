"""Current work context and revisions for a single task."""

from __future__ import annotations

import hashlib
import json
import sqlite3

from .. import credential_policy
from ..outbound import outbound
from . import access, comments, decisions, events, execution, freshness, guardrails, item_reads, items, model_classes, model_usage, relations, states, users


def _digest(value) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def _plan(ref: str, item: sqlite3.Row) -> dict:
    return {"source_ref": ref, "content_revision": item["content_revision"], "plan_md": item["plan_md"]}


def _parent_plan(conn: sqlite3.Connection, item: sqlite3.Row, allowed: frozenset[str] | None) -> dict | None:
    parent_id = item["parent_id"]
    if parent_id is None:
        return None
    parents = []
    visited = {item["id"]}
    while parent_id is not None and parent_id not in visited:
        visited.add(parent_id)
        parent = conn.execute(
            "SELECT i.*, p.key AS project_key FROM items i JOIN projects p ON p.id=i.project_id WHERE i.id=?",
            (parent_id,),
        ).fetchone()
        if parent is None or not items.is_task(parent) or (allowed is not None and parent["project_key"] not in allowed):
            break
        ref = f'{parent["project_key"]}-{parent["seq"]}'
        parents.append(ref)
        if parent["plan_md"]:
            return {"status": "available", "parents": parents, **_plan(ref, parent)}
        parent_id = parent["parent_id"]
    return {"status": "no_plan" if parent_id is None else "unavailable", "parents": parents}


def _discussion(conn: sqlite3.Connection, item_id: int) -> list[dict]:
    result = []
    for row in comments.list_for_item(conn, item_id):
        comment = comments.serialize(conn, row)
        # Delivery state is transient and has no bearing on the conversation.
        comment.pop("answer_locked")
        result.append({k: v for k, v in comment.items() if v is not None})
    return result


def _proposals(conn: sqlite3.Connection, item: sqlite3.Row, ref: str, active: list[dict]) -> list[dict]:
    key = ref.rsplit("-", 1)[0]
    active_refs = {rule["ref"] for rule in active}
    rows = conn.execute(
        """SELECT i.*, gp.scope_kind AS proposal_scope,
           EXISTS (
               SELECT 1 FROM item_guardrail_proposal_labels g JOIN item_labels il ON il.label_id=g.label_id
               WHERE g.item_id=i.id AND il.item_id=?
           ) AS proposal_label_matches
           FROM items i JOIN item_guardrail_proposals gp ON gp.item_id=i.id
           WHERE i.project_id=? AND i.archived_at IS NULL ORDER BY i.seq""",
        (item["id"], item["project_id"]),
    )
    proposals = []
    for rule in rows:
        source_ref = f'{key}-{rule["seq"]}'
        if not (
            rule["id"] == item["id"] or rule["guardrail_origin_id"] == item["id"]
            or source_ref in active_refs
            or (rule["item_type"] == "guardrail" and (
                rule["proposal_scope"] == "project" or rule["proposal_label_matches"]
            ))
        ):
            continue
        proposal = items._guardrail_proposal(conn, rule, lambda uid: users.handle_of(conn, uid))
        if proposal is not None:
            proposals.append({"source_ref": source_ref, **proposal})
    return proposals


def _stop_conditions(
    conn: sqlite3.Connection, item: sqlite3.Row, detail: dict, user: sqlite3.Row,
    state: sqlite3.Row | None, allowed: frozenset[str] | None, parent_plan: dict | None,
) -> list[dict]:
    causes: list[dict] = []
    for field in ("project_archived_at", "archived_at", "locked_at", "deferred_until", "has_open_question"):
        if detail[field]:
            causes.append({"code": field})
    if detail["human_test_pending"]:
        handoff = events.latest_test_handoff(conn, item["id"])
        assigned_tester = user["kind"] == "human" and user["id"] == item["human_test_by_id"] == item["assignee_id"]
        causes.append({
            "code": "human_test_pending",
            "owner": detail["human_test_by"],
            "handover_md": handoff["handover_md"] if handoff else None,
            "next_step": outbound("test.review" if assigned_tester else "test.wait"),
        })
    if state is None or state["grp"] not in ("started", "unstarted") or state["blocks_work"]:
        causes.append({"code": "state_unavailable"})
    if "write" not in credential_policy.scopes(user) or access.effective_level(conn, item["project_id"], user) != "assign":
        causes.append({"code": "work_permission"})
    assignee_id = item["assignee_id"]
    if assignee_id is not None and assignee_id not in users.visible_queue_ids(conn, user):
        causes.append({
            "code": "different_assignee", "owner": detail["assignee"],
            "next_step": outbound("test.wait" if detail["human_test_pending"] else "work.await_assignment"),
        })
    signals = detail["work_signals"]
    blockers = signals["blocked_by"]
    if blockers:
        visible = [ref for ref in blockers if allowed is None or ref.rsplit("-", 1)[0] in allowed]
        causes.append({"code": "blocked_by", "refs": visible, "restricted": len(visible) != len(blockers)})
    if relations.for_item(conn, item["id"]).get("duplicate_of"):
        causes.append({"code": "duplicate"})
    run = signals["execution"]
    if run and run["status"] in execution.ACTIVE:
        causes.append({"code": "managed_execution", **run})
    if parent_plan and parent_plan["status"] == "unavailable":
        causes.append({"code": "parent_plan_unavailable"})
    pauses = decisions.pauses_for_item(conn, item["project_id"], item["id"])
    if pauses:
        causes.append({"code": "project_pause", "pauses": pauses})
    return causes


def snapshot(conn: sqlite3.Connection, item: sqlite3.Row, user: sqlite3.Row) -> dict:
    """Assemble a compact read model inside the caller's transaction."""
    detail = items.serialize(conn, item, viewer_id=user["id"])
    allowed = credential_policy.projects(user)
    parent_plan = _parent_plan(conn, item, allowed)
    state = states.get_by_name(conn, item["project_id"], detail["state"]) if detail["state"] else None
    delivery = guardrails.delivery_context(conn, item["project_id"], item_id=item["id"])
    assignment = {k: detail[k] for k in ("assignee", "human_test_by", "human_test_pending")}
    assignment["model_for_you"] = (
        model_classes.hint_for(conn, item["id"], user["handle"]) if user["kind"] == "agent" else None
    )
    ref = detail["ref"]
    if user["kind"] == "agent":
        evidence = model_usage.latest_advice_evidence(conn, item["id"], ref, user["id"])
        if evidence is not None:
            assignment["model_advice_evidence"] = evidence
    context = {
        "item": {k: detail[k] for k in (
            "ref", "title", "description_md", "state", "content_revision", "labels", "priority",
            "deferred_until", "locked_at", "archived_at",
        )},
        "plan": _plan(ref, item) if item["plan_md"] else None,
        "parent_plan": parent_plan,
        "discussion": _discussion(conn, item["id"]),
        "assignment": assignment,
        "guardrails": {
            "active": delivery["applicable_guardrails"],
            "proposals": _proposals(conn, item, ref, delivery["applicable_guardrails"]),
            "warning": delivery["guardrails_warning"],
        },
        "stop_conditions": _stop_conditions(conn, item, detail, user, state, allowed, parent_plan),
    }
    # Bind per-section hashes to the task and reader. The token carries no ticket
    # data and never grants access. A fresh authorized snapshot drives all writes.
    identity = _digest([ref, user["id"], item["id"]])
    revision = ".".join(["v1", identity, *(_digest(data) for data in context.values())])
    return {"ref": ref, "revision": revision, "last_event_id": item_reads.last_event_id(conn, item["id"]),
            "freshness": freshness.for_item(conn, item), "context": context}


def changes(snapshot: dict, previous: str | None) -> dict:
    current = snapshot["revision"].split(".")
    prior = previous.split(".") if previous else []
    if len(prior) != len(current) or prior[:2] != current[:2]:
        return {**snapshot, "status": "full"}
    changed = {
        name: value for (name, value), old, new in zip(snapshot["context"].items(), prior[2:], current[2:])
        if old != new
    }
    return {**snapshot, "status": "changed" if changed else "unchanged", "context": changed}
