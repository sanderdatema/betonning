"""Read work context and apply explicit start or pause transitions."""

from __future__ import annotations

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .. import db
from ..deps import current_user, get_db, require_item
from ..models import CommentCreate, ItemUpdate
from ..outbound import outbound
from ..repo import comments, execution, item_reads, items, projects, states, users, work_context
from .items import _require_task_mutation, apply_comment, apply_item_update, check_comment_auto_lock

router = APIRouter(tags=["items"])


class WorkTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_revision: str = Field(min_length=1, max_length=512)
    state: str | None = Field(default=None, min_length=1, max_length=300)


class WorkPause(WorkTransition):
    reason: str = Field(min_length=1, max_length=200)
    owner: str = Field(min_length=1, max_length=100)
    next_step: str = Field(min_length=1, max_length=300)


@router.get("/items/{ref}/work-context")
def get_work_context(
    ref: str, previous_revision: Annotated[str | None, Query(max_length=512)] = None,
    conn: sqlite3.Connection = Depends(get_db), user: sqlite3.Row = Depends(current_user),
) -> dict:
    with db.transaction(conn, immediate=False):
        item = require_item(conn, ref)
        _require_task_mutation(item)
        return work_context.changes(work_context.snapshot(conn, item, user), previous_revision)


def _reviewed_context(conn, ref, user, expected_revision):
    item = require_item(conn, ref)
    _require_task_mutation(item)
    projects.require_writable(conn, item["project_id"])
    snapshot = work_context.snapshot(conn, item, user)
    if snapshot["revision"] != expected_revision:
        raise HTTPException(409, outbound("work.context_changed"))
    return item, snapshot["context"]


def _destination(conn, project_id, requested, group, preferred) -> str:
    rows = states.list_for_project(conn, project_id)
    states_in_group = [s["name"] for s in rows if s["group"] == group and not s["blocks_work"]]
    if requested is not None:
        selected = next((name for name in states_in_group if name.casefold() == requested.casefold()), None)
    else:
        selected = next((name for name in states_in_group if name.casefold().replace(" ", "-") == preferred), None)
        if selected is None and len(states_in_group) == 1:
            selected = states_in_group[0]
    if selected is None:
        raise HTTPException(409, detail={"message": outbound("work.choose_state"), "states": states_in_group})
    return selected


def _confirmation(conn, item_id, updated) -> dict:
    return {"ref": updated["ref"], "state": updated["state"], "assignee": updated["assignee"],
            "content_revision": updated["content_revision"],
            "human_test_pending": updated["human_test_pending"],
            "has_open_question": updated["has_open_question"],
            "last_event_id": item_reads.last_event_id(conn, item_id)}


@router.post("/items/{ref}/start-work")
def start_work(
    ref: str, body: WorkTransition, conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    with db.transaction(conn):
        item, reviewed = _reviewed_context(conn, ref, user, body.expected_revision)
        if reviewed["stop_conditions"]:
            raise HTTPException(409, detail={"stop_conditions": reviewed["stop_conditions"]})
        state = _destination(conn, item["project_id"], body.state, "started", "in-progress")
        updated = apply_item_update(conn, ref, ItemUpdate(state=state), user, within_transaction=True)
        return {**_confirmation(conn, item["id"], updated), "owner": updated["assignee"] or user["handle"],
                "next_step": outbound("work.start_next")}


@router.post("/items/{ref}/pause-work")
def pause_work(
    ref: str, body: WorkPause, conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    with db.transaction(conn):
        item, reviewed = _reviewed_context(conn, ref, user, body.expected_revision)
        current_state = reviewed["item"]["state"]
        current = states.get_by_name(conn, item["project_id"], current_state) if current_state else None
        run = execution.latest(conn, item["id"])
        causes = {reason["code"] for reason in reviewed["stop_conditions"]}
        previous = [
            q["prior_assignee_id"] for q in comments.open_questions_for_item(conn, item["id"])
        ] if "different_assignee" in causes else []
        if (item["archived_at"] or item["locked_at"] or item["human_test_pending"] or item["deferred_until"]
                or current is None or current["grp"] not in ("started", "unstarted")
                or "work_permission" in causes
                or ("different_assignee" in causes and user["kind"] == "agent"
                    and not set(previous).intersection(users.visible_queue_ids(conn, user)))
                or (run is not None and run["status"] in execution.ACTIVE)):
            raise HTTPException(409, outbound("work.cannot_pause"))
        state = _destination(conn, item["project_id"], body.state, "unstarted", "todo")
        discussion = reviewed["discussion"]
        note = apply_comment(
            conn, ref, CommentCreate(
                body_md=outbound("work.pause_note", reason=body.reason, owner=body.owner, next_step=body.next_step),
                reviewed_comment_id=discussion[-1]["id"] if discussion else None,
            ), user, within_transaction=True,
        )
        updated = apply_item_update(conn, ref, ItemUpdate(state=state), user, within_transaction=True)
        check_comment_auto_lock(conn, items.get_required(conn, item["id"]))
        return {**_confirmation(conn, item["id"], updated), "owner": body.owner, "next_step": body.next_step,
                "comment_id": note["id"]}
