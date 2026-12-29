"""Human-approved work selections evaluated against the current queue."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from .. import credential_policy
from . import execution, items, users, work_queue


class InvalidPackage(ValueError):
    """The proposed scope or validity cannot be approved."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def ticket_scope(item) -> dict:
    return {field: item[field] for field in ("id", "title", "content_revision", "parent_id")}


def _sequences(project, refs) -> list[int]:
    sequences = []
    for ref in refs:
        try:
            key, seq = items.parse_ref(ref)
        except ValueError as exc:
            raise InvalidPackage("Use ticket refs from this project.") from exc
        if key.upper() != project["key"] or not 1 <= seq < 2**63:
            raise InvalidPackage("Use ticket refs from this project.")
        sequences.append(seq)
    return sequences


def approve(
    conn: sqlite3.Connection, project, *, goal: str, selection: list[dict],
    excluded_refs: list[str], exclusions: list[str], stop_conditions: list[str],
    valid_until: datetime, actor_id: int,
) -> int:
    if valid_until <= _now():
        raise InvalidPackage("The approval must expire in the future.")
    selected = _sequences(project, [entry["ref"] for entry in selection])
    excluded = _sequences(project, excluded_refs)
    scope = set(selected + excluded)
    if len(scope) != len(selected) + len(excluded):
        raise InvalidPackage("Each ref may occur once across selection and exclusions.")
    rows = work_queue.ticket_rows(conn, project["id"], sequences=scope)
    if len(rows) != len(scope):
        raise InvalidPackage("All selection and exclusion refs must identify existing project tickets.")

    key = project["key"]
    selected_ids = {row["seq"]: row["id"] for row in rows}
    selection = [
        {**entry, "ref": f"{key}-{seq}", "scope": ticket_scope(items.get_required(conn, selected_ids[seq]))}
        for entry, seq in zip(selection, selected, strict=True)
    ]
    cursor = conn.execute(
        """INSERT INTO work_packages
           (project_id, goal, selection, excluded_refs, exclusions, stop_conditions, valid_until, approved_by)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (project["id"], goal, json.dumps(selection), json.dumps([f"{key}-{seq}" for seq in excluded]),
         json.dumps(exclusions), json.dumps(stop_conditions), valid_until.astimezone(timezone.utc).isoformat(), actor_id),
    )
    package_id = cursor.lastrowid
    assert package_id is not None
    return package_id


def _action(status, row, signal, pauses, *, user, can_work, links):
    if status in ("human_test", "question"):
        return "await_human"
    if pauses:
        return "await_topic_resume"
    if status == "in_progress":
        if not can_work or row["assignee_id"] != user["id"]:
            return "contact_owner"
        if row["locked_at"] or row["blocks_work"] or links.get("duplicate_of"):
            return "review_unavailable"
        if (signal["execution"] or {}).get("status") in execution.ACTIVE:
            return "review_execution"
        return "await_dependencies" if signal["blocked_by"] else "review_before_continuing"
    return {
        "blocked": "await_dependencies",
        "ready": "review_before_start",
        "backlog": "await_backlog_release",
        "deferred": "await_deferral",
        "not_assignable": "review_assignment",
        "unavailable": "review_unavailable",
    }[status]


def ticket_progress(row, *, ref, signal, pauses, links, user, can_work, visible, allowed):
    if row is None:
        return {"ref": ref, "state": None, "owner": None, "status": "missing", "open_check": None,
                "blocker": None, "action": "review_missing_ticket"}
    check = None
    if row["human_test_pending"]:
        check = {"kind": "human_test", "owner": row["human_test_by"]}
    elif row["question"]:
        check = {"kind": "question", "question_id": row["question"], "owner": row["assignee"]}
    blockers = work_queue.visible_blockers(signal["blocked_by"], allowed)
    if row["locked_at"]:
        blockers["locked"] = True
    if row["blocks_work"]:
        blockers["state_blocks_work"] = True
    if row["deferred_until"]:
        blockers["deferred_until"] = row["deferred_until"]
    if links.get("duplicate_of"):
        blockers["duplicate"] = True
    if pauses:
        blockers["topic_pauses"] = pauses
    if (signal["execution"] or {}).get("status") in execution.ACTIVE:
        blockers["execution"] = signal["execution"]
    if row["grp"] == "completed" and not row["human_test_pending"]:
        status, action = "completed", "complete"
    elif row["grp"] == "cancelled":
        status, action = "cancelled", "review_cancelled_ticket"
    elif row["archived_at"]:
        status, action = "archived", "review_archived_ticket"
    else:
        status = work_queue.eligibility(row, can_work=can_work, visible=visible, signal=signal,
                                        pauses=pauses, links=links)
        action = _action(status, row, signal, pauses, user=user, can_work=can_work, links=links)
    return {"ref": ref, "state": row["state"], "owner": row["assignee"], "status": status, "open_check": check,
            "blocker": blockers if any(blockers.values()) else None, "action": action}


def get(conn: sqlite3.Connection, project_id: int, package_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT w.*, u.handle AS approver FROM work_packages w
           LEFT JOIN users u ON u.id = w.approved_by
           WHERE w.project_id = ? AND w.id = ?""",
        (project_id, package_id),
    ).fetchone()


def resume(conn: sqlite3.Connection, project, package_id: int, user) -> dict | None:
    package = get(conn, project["id"], package_id)
    if package is None:
        return None

    selection = json.loads(package["selection"])
    seqs = _sequences(project, [entry["ref"] for entry in selection])
    rows = work_queue.ticket_rows(conn, project["id"], sequences=seqs)
    signals, pauses, links = work_queue.work_inputs(conn, project["id"], rows)
    by_seq = {row["seq"]: row for row in rows}
    can_work = work_queue.can_assign(conn, project, user)
    visible = users.visible_queue_ids(conn, user)
    allowed = credential_policy.projects(user)
    expired = datetime.fromisoformat(package["valid_until"]) <= _now()
    entries = []
    first_unfinished = None
    for entry, seq in zip(selection, seqs, strict=True):
        row = by_seq.get(seq)
        item_id = row["id"] if row is not None else None
        progress = ticket_progress(
            row, ref=entry["ref"], signal=signals.get(item_id), pauses=pauses.get(item_id),
            links=links.get(item_id, {}), user=user, can_work=can_work, visible=visible, allowed=allowed,
        )
        preparation = entry.get("preparation")
        if progress["status"] != "completed":
            if expired:
                progress["action"] = "renew_approval"
            elif project["archived_at"]:
                progress["action"] = "await_project_restore"
            elif first_unfinished is not None:
                progress["action"] = "await_previous_ticket"
            if first_unfinished is None:
                first_unfinished = progress
        progress["preparation"] = (
            {"description": preparation, "available": progress["status"] == "blocked"
             and progress["action"] == "await_dependencies"}
            if preparation else None
        )
        entries.append(progress)

    next_action = {"kind": "complete"}
    if first_unfinished is not None:
        preparation = first_unfinished["preparation"]
        kind = "prepare" if preparation and preparation["available"] else first_unfinished["action"]
        next_action = {"kind": kind, "ref": first_unfinished["ref"]}
    return {
        "id": package_id, "project": project["key"], "goal": package["goal"],
        "approval": {"by": package["approver"], "at": package["approved_at"],
                     "valid_until": package["valid_until"], "expired": expired},
        "excluded_refs": json.loads(package["excluded_refs"]), "exclusions": json.loads(package["exclusions"]),
        "stop_conditions": json.loads(package["stop_conditions"]), "selection": entries, "next_action": next_action,
    }
