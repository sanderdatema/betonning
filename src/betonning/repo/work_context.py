"""Current work context and revisions for a single task."""

from __future__ import annotations

import hashlib
import json
import sqlite3

from .. import credential_policy
from ..config import env
from ..outbound import outbound
from . import access, comments, decisions, events, execution, freshness, guardrails, item_reads, items, model_classes, model_usage, relations, states, users, wiki

# A character ceiling keeps the runtime independent of model tokenizers.
# The synthetic baseline measures actual tokens in the MCP response.
KNOWLEDGE_CHARS = 1400


def _digest(value) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def _ticket_path(ref: str) -> str:
    project, seq = ref.rsplit("-", 1)
    return f"/{project}/{seq}"


def _public_base() -> str:
    return (env("BETONNING_PUBLIC_URL", "http://localhost:8000") or "http://localhost:8000").rstrip("/")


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
            return {"status": "available", "parents": parents, **_plan(ref, parent),
                    "url": _public_base() + _ticket_path(ref)}
        parent_id = parent["parent_id"]
    return {"status": "no_plan" if parent_id is None else "unavailable", "parents": parents}


def _discussion(conn: sqlite3.Connection, item_id: int, ticket_url: str) -> list[dict]:
    result = []
    for row in comments.list_for_item(conn, item_id):
        comment = comments.serialize(conn, row)
        # Delivery state is transient and has no bearing on the conversation.
        comment.pop("answer_locked")
        comment["url"] = f"{ticket_url}#cmt-{comment['id']}"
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
    if item["manual_work_owner_id"] not in (None, user["id"]):
        causes.append({"code": "manual_work_owned", "owner": signals["manual_work_owner"]})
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


def _knowledge(conn, item, context, base):
    ticket = {key: item[key] for key in ("id", "title", "description_md", "plan_md")}
    covered = [ticket["description_md"], ticket["plan_md"]]
    covered.extend(comment["body_md"] for comment in context["discussion"])
    covered.extend(comment.get("answer_text") for comment in context["discussion"])
    covered.extend(rule["guardrail_md"] for rule in context["guardrails"]["active"])
    parent = context["parent_plan"]
    if parent and parent["status"] == "available":
        covered.append(parent["plan_md"])
    covered = [body for body in covered if body]

    sources = []
    remaining = KNOWLEDGE_CHARS
    for hit in wiki.recall_passages(conn, item["project_id"], ticket, supplemental=True):
        excerpt = hit.excerpt
        if excerpt and any(excerpt in body for body in covered):
            continue
        if hit.kind == "wiki":
            scope = f"/projects/{hit.project_key}" if hit.project_key else ""
            path = f"{scope}/wiki/{hit.ref}"
        elif hit.kind == "decision":
            path = f"/api/v1/projects/{hit.project_key}/decisions/{hit.source_id}"
        else:
            path = _ticket_path(hit.ref)
            if hit.kind == "comment":
                path += f"#cmt-{hit.source_id}"
            elif hit.kind == "completion":
                note = next((value for key, value in hit.notes if key == "result_comment"), None)
                if note:
                    path += f"#cmt-{note.rsplit('-', 1)[-1]}"

        source = {"kind": hit.kind, "ref": hit.ref, "url": base + path}
        if hit.kind == "wiki":
            source.update(title=hit.title, source_kind=hit.source_kind, updated_at=hit.date)
            if hit.heading:
                source["heading"] = hit.heading
        elif hit.kind in ("ticket", "finding"):
            source["title"] = hit.title
        if excerpt:
            source["excerpt"] = excerpt
        details = [outbound(f"recall.{key}", value=value) for key, value in hit.notes
                   if key not in ("ticket_description", "result_comment")]
        if details:
            source["details"] = " ".join(details)
        size = len(json.dumps(source, ensure_ascii=False)) + 2
        if size <= remaining:
            sources.append(source)
            remaining -= size
            if excerpt:
                covered.append(excerpt)
    return sources


def snapshot(conn: sqlite3.Connection, item: sqlite3.Row, user: sqlite3.Row) -> dict:
    """Assemble a compact read model inside the caller's transaction."""
    detail = items.serialize(conn, item, viewer_id=user["id"])
    allowed = credential_policy.projects(user)
    parent_plan = _parent_plan(conn, item, allowed)
    state = states.get_by_name(conn, item["project_id"], detail["state"]) if detail["state"] else None
    delivery = guardrails.delivery_context(conn, item["project_id"], item_id=item["id"])
    assignment = {k: detail[k] for k in ("assignee", "human_test_by", "human_test_pending")}
    assignment["manual_work_owner"] = detail["work_signals"].get("manual_work_owner")
    assignment["model_for_you"] = (
        model_classes.hint_for(conn, item["id"], user["handle"]) if user["kind"] == "agent" else None
    )
    ref = detail["ref"]
    base = _public_base()
    ticket_url = base + _ticket_path(ref)
    if user["kind"] == "agent":
        evidence = model_usage.latest_advice_evidence(conn, item["id"], ref, user["id"])
        if evidence is not None:
            assignment["model_advice_evidence"] = evidence
    context = {
        "item": {k: detail[k] for k in (
            "ref", "title", "description_md", "state", "content_revision", "labels", "priority",
            "deferred_until", "locked_at", "archived_at",
        )} | {"url": ticket_url},
        "plan": _plan(ref, item) if item["plan_md"] else None,
        "parent_plan": parent_plan,
        "discussion": _discussion(conn, item["id"], ticket_url),
        "assignment": assignment,
        "guardrails": {
            "active": [rule | {"url": base + _ticket_path(rule["ref"])}
                       for rule in delivery["applicable_guardrails"]],
            "proposals": _proposals(conn, item, ref, delivery["applicable_guardrails"]),
            "warning": delivery["guardrails_warning"],
        },
        "stop_conditions": _stop_conditions(conn, item, detail, user, state, allowed, parent_plan),
    }
    context["knowledge"] = _knowledge(conn, item, context, base)
    # Bind per-section hashes to the task and reader. The token carries no ticket
    # data and never grants access. A fresh authorized snapshot drives all writes.
    identity = _digest([ref, user["id"], item["id"]])
    revision = ".".join(["v2", identity, *(_digest(data) for data in context.values())])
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
