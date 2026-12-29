"""Assemble a read-only resumption brief from recorded evidence and current policy."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .. import credential_policy, question_assign
from . import (
    access, comments, completion, decisions, evaluation, guardrails, items, rollouts,
    users, work_packages, work_queue,
)
from .work_context import _digest


def _project_selection(conn, project_id, key, limit):
    rows = conn.execute(
        f"""SELECT i.seq
            FROM items i JOIN states s ON s.id=i.state_id
            WHERE i.project_id=? AND i.archived_at IS NULL AND {items.task_sql('i')}
                  AND s.grp != 'cancelled'
            ORDER BY CASE
                WHEN i.human_test_pending OR s.grp='started' THEN 0
                WHEN EXISTS (SELECT 1 FROM comments c WHERE c.item_id=i.id
                             AND {comments.question_open_sql('c')}) THEN 0
                WHEN EXISTS (SELECT 1 FROM evaluation_findings f
                             WHERE f.item_id=i.id AND f.status='open')
                  OR EXISTS (SELECT 1 FROM rollout_items ri WHERE ri.item_id=i.id AND ri.active=1) THEN 1
                WHEN s.grp='unstarted' THEN 2
                WHEN s.grp='completed' THEN 3
                ELSE 4 END,
                i.updated_at DESC, i.seq DESC
            LIMIT ?""",
        (project_id, limit + 1),
    ).fetchall()
    return [{"ref": f"{key}-{row['seq']}"} for row in rows[:limit]], len(rows) > limit


def _verified_local(conn, latest, item_id):
    if latest and any(check["outcome"] == "passed" for check in latest["checks"]):
        return latest
    row = completion.latest_verified(conn, item_id) if latest else None
    return completion.serialize(row) if row is not None else None


def _recovery_point(conn, item_id, latest, rollout):
    candidates = []
    local = _verified_local(conn, latest, item_id)
    if local:
        candidates.append({
            "source": "completion", "id": local["id"], "at": local["created_at"],
            "files": local["files"], "result_md": local["result_md"],
            "evidence": [check for check in local["checks"] if check["outcome"] == "passed"],
        })
    run = conn.execute(
        """SELECT r.id, r.ended_at, r.evidence FROM execution_runs r
           JOIN execution_requests x ON x.id=r.request_id
           WHERE x.item_id=? AND r.phase='completed' AND r.ended_at IS NOT NULL
           ORDER BY r.ended_at DESC LIMIT 1""", (item_id,),
    ).fetchone()
    if run and (evidence := json.loads(run["evidence"])):
        candidates.append({
            "source": "execution", "id": run["id"],
            "at": datetime.fromtimestamp(run["ended_at"], timezone.utc).isoformat(),
            "files": [e["reference"] for e in evidence if e["kind"] == "artifact"] or None,
            "evidence": evidence,
        })
    if rollout and not any(env["outcome"] == "passed" for env in rollout["environments"]):
        rollout = rollouts.latest_verified(conn, item_id)
    if rollout:
        candidates.append({
            "source": "rollout", "id": rollout["id"], "at": rollout["recorded_at"],
            "files": None, "evidence": [env for env in rollout["environments"] if env["outcome"] == "passed"],
        })
    return max(candidates, default=None, key=lambda point: datetime.fromisoformat(point["at"]))


def _rollout(conn, item_id, rollout):
    if rollout is None:
        return {"outcome": "unknown", "expected_commit": None, "environments": []}
    expected = rollout["commit"]
    environments = [
        {
            "name": env["name"], "expected_commit": expected, "observed_commit": env["commit"],
            "outcome": env["outcome"] if env["outcome"] != "passed" or env["commit"] == expected else "mismatch",
            "rollout_id": env["rollout_id"], "recorded_at": env["recorded_at"],
            "matches_commit": None if env["commit"] is None else env["commit"] == expected,
            "restart": env["restart"], "health_check": env["health_check"],
        }
        for env in rollouts.observations_for_commit(conn, item_id, expected)
    ]
    outcomes = {env["outcome"] for env in environments}
    return {"id": rollout["id"], "recorded_at": rollout["recorded_at"],
            "outcome": outcomes.pop() if len(outcomes) == 1 else "partial",
            "latest_attempt_outcome": rollout["outcome"], "expected_commit": expected,
            "environments": environments}


def _pending_test_steps(conn, item_id):
    row = conn.execute(
        """SELECT json_extract(payload, '$.handover_md') AS steps
           FROM events WHERE item_id=? AND type='item.updated'
             AND json_extract(payload, '$.human_test_pending.to')=1
           ORDER BY id DESC LIMIT 1""", (item_id,),
    ).fetchone()
    return row["steps"] if row is not None else None


def _evidence(conn, row, item, progress):
    if row is None:
        return {"recovery_point": None, "local_completion": None,
                "technical_checks": [], "human_checks": [], "rollout": _rollout(conn, None, None),
                "findings": None, "risks": ["ticket_unavailable"]}
    item_id = row["id"]
    saved = completion.latest(conn, item_id)
    latest = completion.serialize(saved) if saved is not None else None
    rollout = next(iter(rollouts.list_for_item(conn, item_id, limit=1, before_id=None)), None)
    observed_rollout = _rollout(conn, item_id, rollout)
    recovery = _recovery_point(conn, item_id, latest, rollout)
    checks = [
        {**check, "recorded_at": latest["created_at"]}
        for check in latest.get("checks", []) if check["outcome"] != "passed"
    ] if latest is not None else []
    human_checks = []
    for question in comments.open_questions_for_item(conn, item_id):
        recipient = question_assign.resolve_human_addressee(conn, item, question["body_md"])
        human_checks.append({
            "kind": "question", "id": question["id"], "owner": recipient["handle"] if recipient else None,
            "created_at": question["created_at"], "question_md": question["body_md"],
        })
    if row["human_test_by"] and progress["status"] != "completed":
        human_checks.append({
            "kind": "human_test", "owner": row["human_test_by"],
            "status": "pending" if row["human_test_pending"] else "required",
            "handover_md": _pending_test_steps(conn, item_id) if row["human_test_pending"] else None,
        })

    findings = evaluation.outstanding(conn, item_id)
    risks = []
    if recovery is None and progress["status"] in ("completed", "in_progress", "human_test"):
        risks.append("missing_verification")
    elif recovery:
        scope_evidence_at = (latest or {}).get("created_at", recovery["at"])
        revision = conn.execute(
            "SELECT created_at FROM item_content_revisions WHERE item_id=? ORDER BY revision DESC LIMIT 1",
            (item_id,),
        ).fetchone()
        if revision and datetime.fromisoformat(revision["created_at"]) > datetime.fromisoformat(scope_evidence_at):
            risks.append("scope_changed_since_verification")
    if checks:
        risks.append("open_technical_checks")
    if rollout and observed_rollout["outcome"] != "passed":
        risks.append("rollout_incomplete")
    if rollout and latest and latest["created_at"] > rollout["recorded_at"]:
        risks.append("rollout_precedes_local_completion")
    if latest and row["grp"] in ("started", "unstarted") and not row["human_test_pending"]:
        risks.append("completion_differs_from_current_state")
    if findings["count"]:
        risks.append("open_evaluation_findings")
    return {
        "recovery_point": recovery, "local_completion": latest,
        "technical_checks": checks, "human_checks": human_checks,
        "rollout": observed_rollout, "findings": findings, "risks": risks,
    }


def _next_action(entry, approval, archived, can_work):
    if (entry["status"] == "completed" and not entry["human_checks"] and not entry["risks"]
            and entry["scope"] in (None, "unchanged")):
        return "complete"
    if approval and approval["expired"]:
        return "renew_approval"
    if archived:
        return "await_project_restore"
    if entry["scope"] in ("changed", "unrecorded"):
        return "review_approval_scope"
    if entry["scope"] == "unavailable":
        return "review_missing_ticket" if entry["status"] == "missing" else "review_archived_ticket"
    if any(check["kind"] == "question" for check in entry["human_checks"]):
        return "await_human"
    if (entry["blocker"] or {}).get("topic_pauses"):
        return "await_topic_resume"
    action = entry["action"]
    if action == "await_dependencies" and entry["preparation"] and can_work and not entry["risks"]:
        return "review_preparation"
    if action not in ("complete", "review_before_start", "review_before_continuing"):
        return action
    if "rollout_incomplete" in entry["risks"]:
        return "verify_rollout"
    if any(risk != "open_evaluation_findings" for risk in entry["risks"]):
        return "verify_evidence"
    if entry["findings"] and entry["findings"]["count"]:
        return "review_findings"
    return action


def brief(conn, project, user, *, package_id=None, limit=25, since_revision=None):
    pid, key = project["id"], project["key"]
    now = work_packages._now()
    approval, excluded_refs, exclusions, stop_conditions, goal = None, [], [], [], None
    has_more = False
    if package_id is None:
        selected, has_more = _project_selection(conn, pid, key, limit)
    else:
        package = work_packages.get(conn, pid, package_id)
        if package is None:
            return None
        selected = json.loads(package["selection"])
        approval = {"by": package["approver"], "at": package["approved_at"],
                    "valid_until": package["valid_until"],
                    "expired": datetime.fromisoformat(package["valid_until"]) <= now}
        goal = package["goal"]
        excluded_refs = json.loads(package["excluded_refs"])
        exclusions = json.loads(package["exclusions"])
        stop_conditions = json.loads(package["stop_conditions"])

    seqs = [items.parse_ref(entry["ref"])[1] for entry in selected]
    rows = work_queue.ticket_rows(conn, pid, sequences=seqs)
    by_seq = {row["seq"]: row for row in rows}
    signals, pauses, relations = work_queue.work_inputs(conn, pid, rows)
    labels = items._labels_bulk(conn, [row["id"] for row in rows])
    relevant_labels = {label.casefold() for assigned in labels.values() for label in assigned}
    active_decisions = [
        decision for decision in decisions.list_for_project(conn, pid, effective_only=True, limit=-1, offset=0)
        if decision["scope"]["kind"] == "project" or decision["scope"]["label"].casefold() in relevant_labels
    ]
    visible = users.visible_queue_ids(conn, user)
    allowed = credential_policy.projects(user)
    can_work = work_queue.can_assign(conn, project, user)
    rights = {
        "user": user["handle"], "can_write": "write" in credential_policy.scopes(user),
        "can_assign": can_work, "project_access": access.effective_level(conn, pid, user),
        "project_archived": bool(project["archived_at"]),
    }

    entries = []
    for selected_entry, seq in zip(selected, seqs, strict=True):
        row = by_seq.get(seq)
        item_id = row["id"] if row is not None else None
        progress = work_packages.ticket_progress(
            row, ref=selected_entry["ref"], signal=signals.get(item_id), pauses=pauses.get(item_id),
            links=relations.get(item_id, {}), user=user, can_work=can_work, visible=visible, allowed=allowed,
        )
        item = items.get_required(conn, item_id) if item_id is not None else None
        scope, current_scope = None, work_packages.ticket_scope(item) if item is not None else None
        if approval:
            if item is None or item["archived_at"]:
                scope = "unavailable"
            elif "scope" not in selected_entry:
                scope = "unrecorded"
            else:
                scope = "unchanged" if selected_entry["scope"] == current_scope else "changed"
        entry = {
            **progress, **_evidence(conn, row, item, progress), "scope": scope, "title": item["title"] if item else None,
            "content_revision": item["content_revision"] if item else None,
            "guardrails": guardrails.delivery_context(conn, pid, item_id=item_id)["applicable_guardrails"] if item else [],
            "preparation": selected_entry.get("preparation"),
        }
        entry["action"] = _next_action(entry, approval, rights["project_archived"], can_work)
        entries.append(entry)

    next_action = {"kind": "review_more_tickets" if has_more else "complete"}
    for entry in entries:
        if entry["action"] == "complete":
            continue
        if "ref" not in next_action:
            next_action = {"kind": entry["action"], "ref": entry["ref"]}
        elif approval:
            entry["action"] = "await_previous_ticket"
    result = {
        "project": key, "package_id": package_id, "goal": goal, "approval": approval,
        "rights": rights, "excluded_refs": excluded_refs, "exclusions": exclusions,
        "stop_conditions": stop_conditions, "decisions": active_decisions,
        "tickets": entries, "has_more": has_more, "next_action": next_action,
    }
    revision = _digest([user["id"], pid, result])
    status = "full" if since_revision is None else "unchanged" if since_revision == revision else "changed"
    return {**result, "revision": revision, "status": status, "observed_at": now.isoformat()}
