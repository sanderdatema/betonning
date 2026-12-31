"""Record delivery evidence and request a ticket's completed state."""

import json
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .. import credential_policy, db
from ..deps import current_user, get_db, require_item
from ..models import CommentCreate, ItemUpdate
from ..outbound import outbound
from ..repo import comments, completion, evaluation, events, item_reads, items, states, work_context
from .items import (
    _require_task_mutation,
    apply_comment,
    apply_item_update,
    check_comment_auto_lock,
)

router = APIRouter(tags=["items"])
FilePath = Annotated[str, Field(min_length=1, max_length=500)]


class CompletionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=300)
    outcome: Literal["passed", "failed", "skipped"]
    detail: str | None = Field(default=None, min_length=1, max_length=1000)
    skip_reason: str | None = Field(default=None, min_length=1, max_length=1000)
    criterion: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def validate_skip(self):
        if (self.outcome == "skipped") != (self.skip_reason is not None):
            raise ValueError("skip_reason is required only for a skipped check")
        return self


class CompleteWorkIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    state: str = Field(default="done", min_length=1, max_length=300)
    result_md: str = Field(min_length=1, max_length=800)
    files: list[FilePath] = Field(max_length=50)
    checks: list[CompletionCheck] = Field(min_length=1, max_length=30)
    handover_md: str | None = Field(default=None, min_length=1, max_length=300)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    expected_revision: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("handover_md", mode="before")
    @classmethod
    def validate_handover(cls, value):
        return ItemUpdate.validate_handover(value)


def _saved_response(conn, item_id, current, result, *, replayed):
    stored_note = comments.get(conn, result["comment_id"]) if result["comment_id"] else None
    handoff = events.latest_test_handoff(conn, item_id) if current["human_test_pending"] else None
    current["last_event_id"] = item_reads.last_event_id(conn, item_id)
    if handoff is not None:
        current["human_test_handoff_id"] = handoff["id"]
    return {
        "item": current,
        "comment": comments.serialize(conn, stored_note) if stored_note is not None else None,
        "completion": completion.serialize(result),
        "human_test_handoff": (
            {"id": handoff["id"], "tester": current["human_test_by"], "handover_md": handoff["handover_md"]}
            if handoff is not None else None
        ),
        "replayed": replayed,
    }


@router.post("/items/{ref}/complete-work")
def complete_work(
    ref: str,
    body: CompleteWorkIn,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    request_json = json.dumps(
        body.model_dump(exclude={"idempotency_key", "expected_revision"}), ensure_ascii=False, sort_keys=True,
    )
    with db.transaction(conn):
        item = require_item(conn, ref)
        _require_task_mutation(item)
        current = items.serialize(conn, item, viewer_id=user["id"])
        allowed = credential_policy.projects(user)
        items.restrict_references(current, allowed)
        current["open_findings"] = evaluation.outstanding(conn, item["id"])
        previous = None
        if body.idempotency_key:
            previous = completion.by_key(conn, item["id"], user["id"], body.idempotency_key)
            if previous is not None and previous["request_json"] != request_json:
                raise HTTPException(409, outbound("completion.key_reuse"))
        else:
            latest = completion.latest(conn, item["id"])
            if (
                latest is not None
                and latest["actor_id"] == user["id"]
                and latest["request_json"] == request_json
                and latest["effective_state"] == current["state"]
                and bool(latest["human_test_pending"]) == current["human_test_pending"]
            ):
                previous = latest
        if previous is not None:
            return _saved_response(conn, item["id"], current, previous, replayed=True)

        if body.expected_revision is not None:
            snapshot = work_context.snapshot(conn, item, user)
            if snapshot["revision"] != body.expected_revision:
                raise HTTPException(409, outbound("work.context_changed"))
            if snapshot["context"]["stop_conditions"]:
                raise HTTPException(409, detail={"stop_conditions": snapshot["context"]["stop_conditions"]})

        destination = states.get_by_name(conn, item["project_id"], body.state)
        if destination is None or destination["grp"] != "completed":
            raise HTTPException(422, outbound("completion.completed_state"))
        note = apply_comment(
            conn, ref, CommentCreate(body_md=body.result_md), user, within_transaction=True,
        )
        apply_item_update(
            conn, ref, ItemUpdate(state=body.state, handover_md=body.handover_md),
            user, within_transaction=True,
        )
        updated = items.get_required(conn, item["id"])
        if updated["locked_at"] is None:
            check_comment_auto_lock(conn, updated)
        saved = items.serialize(conn, items.get_required(conn, item["id"]), viewer_id=user["id"])
        items.restrict_references(saved, allowed)
        saved["open_findings"] = current["open_findings"]
        result = completion.record(
            conn, item_id=item["id"], actor_id=user["id"], comment_id=note["id"],
            idempotency_key=body.idempotency_key, request_json=request_json,
            effective_state=saved["state"], human_test_pending=saved["human_test_pending"],
        )
        return _saved_response(conn, item["id"], saved, result, replayed=False)
