"""Projects-endpoints: projecten, states en de gefilterde items-lijst."""

from __future__ import annotations

import sqlite3
from contextlib import nullcontext
from graphlib import CycleError, TopologicalSorter
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from ..api_error_codes import CATALOG
from ..deps import current_human, current_user, get_db, require_item, require_project
from ..models import (
    AccessLevelUpdate,
    BatchItem,
    RelationCreate,
    RelationType,
    ItemCreate,
    ItemUpdate,
    LabelCreate,
    LabelUpdate,
    MilestoneCreate,
    MilestoneUpdate,
    ProjectCreate,
    ProjectUpdate,
    StateCreate,
    StateUpdate,
    TriageOptIn,
)
from ..repo import access, work_queue
from ..repo import events as events_repo
from ..repo import items as items_repo
from ..repo import labels as labels_repo
from ..repo import milestones as milestones_repo
from ..repo import overview as overview_repo
from ..repo import projects as projects_repo
from ..repo import states as states_repo
from ..repo import relations as relations_repo
from ..repo import users as users_repo
from .. import credential_policy
from .. import db as db_module
from .. import mentions as mentions_mod
from .. import webhooks
from .items import (
    _require_unlocked, _resolve_label_id, _resolve_state_id, _resolve_tester_id,
    add_relation, apply_item_update, resolve_item_fields,
)

from ..repo import model_classes as model_classes_repo

router = APIRouter(tags=["projects"])


@router.get("/projects")
def list_projects(
    archived: bool = False,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    rows = projects_repo.list_all(conn, include_archived=archived)
    # Laatste activiteit per project (BETON-475), voor de "Stille projecten" in
    # de kiezer; dezelfde gegroepeerde query als het Overzicht, dus constant in
    # het aantal projecten.
    allowed = credential_policy.projects(user)
    if allowed is not None:
        rows = [row for row in rows if row["key"] in allowed]
    activity = overview_repo.last_activity(conn)
    with_work = projects_repo.with_todo_or_backlog(conn)
    for r in rows:
        r["last_activity_at"] = activity.get(r["id"])
        r["has_todo_or_backlog"] = r["id"] in with_work
    return rows


@router.post("/projects", status_code=201)
def create_project(
    body: ProjectCreate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    if projects_repo.get_by_key(conn, body.key) is not None:
        raise HTTPException(status_code=409, detail=f"Project bestaat al: {body.key}")
    with db_module.transaction(conn):
        return projects_repo.create(
            conn, key=body.key, name=body.name, description=body.description
        )


@router.patch("/projects/{key}")
def update_project(
    key: str,
    body: ProjectUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Werk naam/omschrijving van een project bij (BETON-26)."""
    project = require_project(conn, key)
    with db_module.transaction(conn):
        projects_repo.update(conn, project["id"], body.model_dump(exclude_unset=True))
    return projects_repo.serialize(require_project(conn, key))


# BETON-482: archiveren en herstellen zijn mens-only. Archiveren haalt het
# project uit alle sweeps (BETON-413), inclusief triage; dat beslist een mens.
@router.delete("/projects/{key}", status_code=204)
def archive_project(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_human),
) -> None:
    project = require_project(conn, key)
    with db_module.transaction(conn):
        projects_repo.archive(conn, project["id"])


@router.post("/projects/{key}/restore")
def restore_project(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_human),
) -> dict:
    project = require_project(conn, key)
    with db_module.transaction(conn):
        projects_repo.restore(conn, project["id"])
    return projects_repo.serialize(require_project(conn, key))


@router.put("/projects/{key}/auto-lock")
def set_auto_lock(
    key: str,
    body: TriageOptIn,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_human),
) -> dict:
    """Human-only control of automatic comment-limit locks; existing locks remain."""
    project = require_project(conn, key)
    with db_module.transaction(conn):
        projects_repo.set_auto_lock_enabled(conn, project["id"], body.enabled)
    return projects_repo.serialize(require_project(conn, key))


@router.put("/projects/{key}/triage")
def set_triage_optin(
    key: str,
    body: TriageOptIn,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Zet de per-project triage-opt-in aan/uit (fase 3, BETON-22)."""
    project = require_project(conn, key)
    with db_module.transaction(conn):
        projects_repo.set_triage_enabled(conn, project["id"], body.enabled)
    return projects_repo.serialize(require_project(conn, key))


@router.post("/projects/{key}/triage/backfill")
def backfill_triage(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Plan de bestaande items van een (opt-in) project opnieuw voor triage in.

    De triage-loop pikt ze daarna in zijn eigen tempo op (debounce/interval =
    rate-limit). Vereist dat het project opt-in heeft (anders 400)."""
    project = require_project(conn, key)
    if not project["triage_enabled"]:
        raise HTTPException(
            status_code=400,
            detail="Triage staat uit voor dit project; zet eerst opt-in aan.",
        )
    with db_module.transaction(conn):
        queued = projects_repo.backfill_untriage(conn, project["id"])
    return {"queued": queued}


@router.put("/projects/{key}/wiki-compile")
def set_knowledge_ticket_reuse(
    key: str,
    body: TriageOptIn,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Control local recall of completed tickets for this project."""
    project = require_project(conn, key)
    with db_module.transaction(conn):
        projects_repo.set_knowledge_ticket_reuse(conn, project["id"], body.enabled)
    return projects_repo.serialize(require_project(conn, key))


@router.get("/projects/{key}/access")
def get_access(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Per-project agent-toegang: per-type defaults + per-agent overrides met het
    effectieve niveau (BETON-123)."""
    project = require_project(conn, key)
    return access.list_access(conn, project["id"])


@router.put("/projects/{key}/access/type/{agent_type}")
def set_type_access(
    key: str,
    agent_type: str,
    body: AccessLevelUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_human),
) -> dict:
    """Zet (of wis met level=null) de default voor een agent-type op dit project.
    Mens-only: anders zet een agent zijn eigen grens op `assign`."""
    project = require_project(conn, key)
    if agent_type not in ("coding", "hermes"):
        raise HTTPException(
            status_code=422, detail=f"Onbekend agent-type: {agent_type}"
        )
    with db_module.transaction(conn):
        access.set_type_access(conn, project["id"], agent_type, body.level)
    return access.list_access(conn, project["id"])


@router.put("/projects/{key}/access/agent/{handle}")
def set_agent_access(
    key: str,
    handle: str,
    body: AccessLevelUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_human),
) -> dict:
    """Zet (of wis met level=null → inherit) de override voor één agent op dit
    project. Mens-only, net als de type-default."""
    project = require_project(conn, key)
    user = users_repo.get_by_handle(conn, handle)
    if user is None or user["kind"] != "agent":
        raise HTTPException(status_code=404, detail=f"Onbekende agent: {handle}")
    with db_module.transaction(conn):
        access.set_agent_access(conn, project["id"], user["id"], body.level)
    return access.list_access(conn, project["id"])


@router.get("/projects/{key}/states")
def list_states(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    project = require_project(conn, key)
    return states_repo.list_for_project(conn, project["id"])


@router.post("/projects/{key}/states", status_code=201)
def create_state(
    key: str,
    body: StateCreate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    project = require_project(conn, key)
    if states_repo.get_by_name(conn, project["id"], body.name) is not None:
        raise HTTPException(status_code=409, detail=f"State bestaat al: {body.name}")
    return states_repo.create(
        conn,
        project_id=project["id"],
        name=body.name,
        group=body.group,
        color=body.color,
        sort_order=body.sort_order,
        is_default=body.is_default,
        closed=body.closed,
        blocks_work=body.blocks_work,
    )


@router.patch("/projects/{key}/states/{name}")
def update_state(
    key: str,
    name: str,
    body: StateUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Werk metadata (naam/kleur/volgorde/uitvoeringsbeleid) van een bestaande
    state bij (BETON-177). Hernoemen is veilig — items refereren via state_id —
    maar de nieuwe naam moet uniek zijn binnen het project (anders 409)."""
    project = require_project(conn, key)
    state = states_repo.get_by_name(conn, project["id"], name)
    if state is None:
        raise HTTPException(status_code=404, detail=f"Onbekende state: {name}")
    fields = body.model_dump(exclude_unset=True)
    new_name = fields.get("name")
    if new_name is not None and new_name.strip().lower() != state["name"].lower():
        if states_repo.get_by_name(conn, project["id"], new_name) is not None:
            raise HTTPException(status_code=409, detail=f"State bestaat al: {new_name}")
    return states_repo.update(conn, state["id"], fields)


@router.delete("/projects/{key}/states/{name}", status_code=204)
def delete_state(
    key: str,
    name: str,
    target: str | None = Query(default=None, min_length=1),
    expected_count: int | None = Query(default=None, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> None:
    """Delete an empty column, or atomically move its tickets to a chosen column."""
    with db_module.transaction(conn):
        project = require_project(conn, key)
        state = states_repo.get_by_name(conn, project["id"], name)
        if state is None:
            raise HTTPException(status_code=404, detail=f"Onbekende state: {name}")
        remaining = states_repo.list_for_project(conn, project["id"])
        if len(remaining) <= 1:
            raise HTTPException(status_code=409, detail="Laatste kolom van een project kan niet verwijderd worden")
        info = next(s for s in remaining if s["id"] == state["id"])
        if expected_count is not None and expected_count != info["item_count"]:
            raise HTTPException(409, "Het aantal tickets in deze kolom is gewijzigd; controleer de bevestiging opnieuw")
        destination = states_repo.get_by_name(conn, project["id"], target) if target else None
        if target and (destination is None or destination["id"] == state["id"]):
            raise HTTPException(422, "Kies een andere bestaande kolom in dit project")
        if info["item_count"] and destination is None:
            raise HTTPException(409, detail=(
                f"Kolom '{name}' bevat nog {info['item_count']} item(s) — verplaats ze eerst naar een andere kolom"))
        if info["deferred_reference_count"] and destination is None:
            raise HTTPException(409, "Uitgestelde tickets verwijzen naar deze kolom; kies een doelkolom")
        if destination is not None:
            if user["kind"] != "human":
                raise HTTPException(403, "Alleen een mens mag tickets verplaatsen bij het verwijderen van een kolom")
            refs = states_repo.item_refs(conn, project["id"], state["id"])
            for ref in refs:
                item = items_repo.get_by_ref(conn, ref)
                assert item is not None
                _require_unlocked(item, user)
                apply_item_update(conn, ref, ItemUpdate(state=destination["name"]), user, within_transaction=True)
            states_repo.retarget_column_references(conn, state["id"], destination["id"])
        elif state["is_default"]:
            fallback = next(s for s in remaining if s["id"] != state["id"])
            states_repo.retarget_column_references(conn, state["id"], fallback["id"])
        states_repo.delete(conn, state["id"])
        events_repo.record(conn, type="state.deleted", item_id=None, actor_id=user["id"],
                           payload={"project": key, "name": name, "target": destination["name"] if destination else None,
                                    "moved_count": info["item_count"]})


@router.get("/projects/{key}/labels")
def list_labels(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    project = require_project(conn, key)
    return labels_repo.list_for_project(conn, project["id"])


@router.post("/projects/{key}/labels", status_code=201)
def create_label(
    key: str,
    body: LabelCreate,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    if user["kind"] == "agent" and body.name.strip().lower() in model_classes_repo.LEGACY_LABELS:
        raise HTTPException(422, "Gebruik een werkklasse: routine, standaard, complex of zeer-complex; geen modelnaam als label")
    project = require_project(conn, key)
    if labels_repo.get_by_name(conn, project["id"], body.name) is not None:
        raise HTTPException(status_code=409, detail=f"Label bestaat al: {body.name}")
    return labels_repo.create(
        conn, project_id=project["id"], name=body.name, color=body.color
    )


# `:path` — labelnamen mogen een `/` bevatten (`Kind/Bug`, BETON-449).
@router.patch("/projects/{key}/labels/{name:path}")
def update_label(
    key: str,
    name: str,
    body: LabelUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Label-kleur wijzigen (BETON-461). Alleen `color`; hernoemen niet."""
    project = require_project(conn, key)
    label = labels_repo.get_by_name(conn, project["id"], name)
    if label is None:
        raise HTTPException(status_code=404, detail=f"Onbekend label: {name}")
    with db_module.transaction(conn):
        return labels_repo.set_color(conn, label["id"], body.color)


@router.delete("/projects/{key}/labels/{name:path}", status_code=204)
def delete_label(
    key: str,
    name: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> None:
    project = require_project(conn, key)
    label = labels_repo.get_by_name(conn, project["id"], name)
    if label is None:
        raise HTTPException(status_code=404, detail=f"Onbekend label: {name}")
    labels_repo.delete(conn, label["id"])


@router.get("/projects/{key}/milestones")
def list_milestones(
    key: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    project = require_project(conn, key)
    return milestones_repo.list_for_project(conn, project["id"])


@router.post("/projects/{key}/milestones", status_code=201)
def create_milestone(
    key: str,
    body: MilestoneCreate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    project = require_project(conn, key)
    if milestones_repo.get_by_name(conn, project["id"], body.name) is not None:
        raise HTTPException(
            status_code=409, detail=f"Milestone bestaat al: {body.name}"
        )
    return milestones_repo.create(
        conn, project_id=project["id"], name=body.name, due_date=body.due_date
    )


@router.patch("/projects/{key}/milestones/{name}")
def update_milestone(
    key: str,
    name: str,
    body: MilestoneUpdate,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    project = require_project(conn, key)
    ms = milestones_repo.get_by_name(conn, project["id"], name)
    if ms is None:
        raise HTTPException(status_code=404, detail=f"Onbekende milestone: {name}")
    return milestones_repo.update(conn, ms["id"], body.model_dump(exclude_unset=True))


@router.delete("/projects/{key}/milestones/{name}", status_code=204)
def delete_milestone(
    key: str,
    name: str,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> None:
    project = require_project(conn, key)
    ms = milestones_repo.get_by_name(conn, project["id"], name)
    if ms is None:
        raise HTTPException(status_code=404, detail=f"Onbekende milestone: {name}")
    with db_module.transaction(conn):
        milestones_repo.delete(conn, ms["id"])


@router.get("/projects/{key}/work-queue")
def project_work_queue(
    key: str,
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    next_only: bool = False,
    detail: work_queue.QueueDetail | None = None,
    previous_revision: str | None = None,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    """Take a consistent read snapshot without claiming work or changing ticket state."""
    conn.execute("SAVEPOINT queue_read")
    try:
        project = require_project(conn, key)
        return work_queue.work_queue(
            conn, project, user, limit=limit, next_only=next_only, detail=detail,
            previous_revision=previous_revision, installation=request.app.state.db_path,
        )
    finally:
        conn.execute("RELEASE queue_read")


@router.get("/projects/{key}/items")
def list_items(
    key: str,
    state: str | None = None,
    priority: str | None = None,
    workload: str | None = None,
    label: str | None = None,
    assignee: str | None = None,
    milestone: str | None = None,
    q: str | None = None,
    due_before: str | None = None,
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int | None = Query(default=None, ge=0),
    # BETON-359: default None = ongewijzigd gedrag — élke bestaande aanroeper
    # (UI zonder dit query-param, MCP list_items, rechtstreekse REST-clients)
    # krijgt precies wat hij al kreeg. Alleen de UI-board-fetch stuurt dit mee.
    closed_limit: int | None = Query(default=None, ge=1, le=500),
    archived: bool = False,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    project = require_project(conn, key)
    tickets = items_repo.list_items(
        conn,
        project["id"],
        # BETON-294: has_unread is per user; gebatcht in _compact_rows (geen N+1).
        viewer_id=user["id"],
        state=state,
        priority=priority,
        workload=workload,
        label=label,
        assignee=assignee,
        milestone=milestone,
        q=q,
        due_before=due_before,
        limit=limit,
        offset=offset,
        closed_limit=closed_limit,
        include_archived=archived,
    )
    allowed = credential_policy.projects(user)
    return [items_repo.restrict_references(ticket, allowed) for ticket in tickets]


@router.get("/projects/{key}/state-counts")
def state_counts(
    key: str,
    archived: bool = False,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict[str, int]:
    """Aantal items per state-naam (BETON-359) — de UI vergelijkt dit met wat
    een begrensde (`closed_limit`) kolom daadwerkelijk ophaalde om te weten of
    er een "toon meer" nodig is."""
    project = require_project(conn, key)
    return items_repo.state_counts(conn, project["id"], include_archived=archived)


@router.post("/projects/{key}/items", status_code=201)
def create_item(
    key: str,
    body: ItemCreate,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    project = require_project(conn, key)
    resolved = resolve_item_fields(
        conn,
        project,
        state=body.state,
        assignee=body.assignee,
        parent=body.parent,
        milestone=body.milestone,
    )
    # BETON-212: een uitsteldatum bij aanmaken plaatst het item meteen in de
    # deferred-state (spiegelt de PATCH-flip in api/items.py) — anders staat het
    # met een toekomstige deferred_until nog in de actieve kolom. Een expliciet
    # meegegeven state wint (dan geen impliciete flip).
    if body.deferred_until and not body.state:
        resolved["state_id"] = _resolve_state_id(conn, project, "deferred")
    label_ids = [_resolve_label_id(conn, project, name) for name in body.labels]
    with nullcontext() if conn.in_transaction else db_module.transaction(conn):
        if user["kind"] == "agent":
            state = states_repo.get_for_create(conn, project["id"], resolved.get("state_id"))
            assignee = users_repo.get(conn, resolved["assignee_id"]) if resolved.get("assignee_id") else None
            agent_work = assignee is None or (
                assignee["kind"] == "agent" and assignee["agent_type"] in (None, "coding")
            )
            if (state and state["grp"] in ("unstarted", "started")
                    and not state["blocks_work"] and not body.deferred_until and agent_work):
                classes = {name.lower() for name in body.labels} & set(model_classes_repo.CLASSES)
                if len(classes) != 1:
                    raise HTTPException(
                        422, "Choose exactly one work-class label: routine, standaard, complex, or zeer-complex. "
                        "The work class determines the recommended model and reasoning effort.",
                    )
        row = items_repo.create(
            conn,
            project_id=project["id"],
            title=body.title,
            description_md=body.description_md,
            item_type=body.item_type,
            priority=body.priority,
            workload=body.workload,
            created_by=user["id"],
            due_date=body.due_date or None,
            deferred_until=body.deferred_until or None,
            plan_md=body.plan_md or None,
            human_test_by_id=_resolve_tester_id(conn, body.human_test_by),
            coordination_only=body.coordination_only,
            **resolved,
        )
        if label_ids:
            labels_repo.set_for_item(conn, row["id"], label_ids)
        data = items_repo.serialize(conn, row)
        data["model_for_you"] = (
            model_classes_repo.hint_for(conn, row["id"], user["handle"])
            if user["kind"] == "agent" else None
        )
        if body.human_test_by and user["kind"] == "agent" and data["state"]:
            state = states_repo.get_by_name(conn, project["id"], data["state"])
            assert state is not None
            if states_repo.is_closed_group(state["grp"]):
                raise HTTPException(422, CATALOG["test_open"]["nl"])
        payload = {"ref": data["ref"], "title": data["title"]}
        if body.plan_md:
            # BETON-430: net als bij PATCH alleen een marker, nooit de inhoud
            # (het plan kan groot zijn; events/webhooks blijven klein).
            payload["plan_md"] = {"changed": True, "cleared": False}
        event = events_repo.record(
            conn,
            type="item.created",
            item_id=row["id"],
            actor_id=user["id"],
            payload=payload,
        )
        webhooks.fanout(
            conn, event=event, mentions=mentions_mod.parse(body.description_md)
        )
    return data


@router.post("/projects/{key}/items/batch", status_code=201)
def create_linked_items(
    key: str,
    body: Annotated[list[BatchItem], Body(min_length=1, max_length=50)],
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    """Create linked tickets and their events together, returning stored relations in input order."""
    require_project(conn, key)
    keys = {}
    for i, spec in enumerate(body):
        if spec.key:
            if spec.key in keys:
                raise HTTPException(422, f"Duplicate batch key: {spec.key}")
            keys[spec.key] = i
    links: list[tuple[int, RelationType, str, str | None]] = []
    parents: TopologicalSorter[int] = TopologicalSorter()
    blockers: TopologicalSorter[int] = TopologicalSorter()
    relation_kinds: tuple[RelationType, ...] = ("blocked_by", "relates_to", "implemented_by")
    for i, spec in enumerate(body):
        parents.add(i)
        if spec.parent in keys:
            parents.add(i, keys[spec.parent])
        for kind in relation_kinds:
            for target in getattr(spec, kind):
                links.append((i, kind, target, None))
                if kind == "blocked_by" and target in keys:
                    blockers.add(i, keys[target])
        for advice in spec.prefer_after:
            links.append((i, "prefer_after", advice.target, advice.reason))
    if len(links) > 250:
        raise HTTPException(422, "Maximum 250 relations per batch.")
    try:
        order = list(parents.static_order())
        blockers.prepare()
    except CycleError as exc:
        raise HTTPException(422, "Cycle in parent or blocked_by references.") from exc

    created: dict[int, dict] = {}
    with db_module.transaction(conn):
        # Resolve external refs before allocating sequence numbers. A typo must
        # never accidentally select a new ticket or bypass a project scope.
        allowed = credential_policy.projects(user)
        targets = {target for _, _, target, _ in links} | {s.parent for s in body if s.parent}
        for target in targets - keys.keys():
            if len(target) > 80 or len(target.rpartition("-")[2]) > 18:
                raise HTTPException(422, "Invalid batch target.")
            if allowed is not None and target.strip().rsplit("-", 1)[0].upper() not in allowed:
                raise HTTPException(403, "Target outside allowed projects.")
            external = require_item(conn, target)
            projects_repo.require_writable(conn, external["project_id"])
        for i in order:
            spec = body[i]
            parent = created[keys[spec.parent]]["ref"] if spec.parent in keys else spec.parent
            created[i] = create_item(key, spec.model_copy(update={"parent": parent}), conn, user)
        for i, kind, target, reason in links:
            ref = created[keys[target]]["ref"] if target in keys else target
            add_relation(created[i]["ref"], RelationCreate(type=kind, target=ref, reason=reason), conn, user)
        result = []
        for i, spec in enumerate(body):
            item = created[i]
            result.append({
                "key": spec.key, "ref": item["ref"], "parent": item["parent"],
                "labels": item["labels"], "has_plan": item["has_plan"],
                "model_for_you": item["model_for_you"],
                **({"item_type": "plan"} if item["item_type"] == "plan" else {}),
                "relations": relations_repo.for_item(conn, item["id"]),
            })
    return result


@router.get("/projects/{key}/activity")
def project_activity(
    key: str,
    since: int | None = None,
    actor: str | None = None,
    type: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> list[dict]:
    """Activiteitenfeed voor één project (BETON-372): events van al zijn items,
    nieuwste eerst. Spiegelt `GET /items/{ref}/activity` (`events_repo.serialize`)
    maar dan gebatcht over meerdere items — vandaar `serialize_bulk` i.p.v. een
    `serialize()`-call per event."""
    project = require_project(conn, key)
    actor_id = None
    if actor is not None:
        actor_row = users_repo.get_by_handle(conn, actor)
        if actor_row is None:
            raise HTTPException(status_code=404, detail=f"Onbekende user: {actor}")
        actor_id = actor_row["id"]
    types = [type] if type else None
    rows = events_repo.list_for_project(
        conn,
        project["id"],
        project["key"],
        since_id=since,
        actor_id=actor_id,
        types=types,
        limit=limit,
    )
    allowed = credential_policy.projects(user)
    return [events_repo.restrict_references(event, allowed) for event in events_repo.serialize_bulk(conn, rows)]
