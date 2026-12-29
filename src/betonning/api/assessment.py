"""Configure and deliver a blind assessment through a human test handover."""

from __future__ import annotations

import sqlite3
from random import SystemRandom
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .. import db, storage
from ..api_error_codes import CATALOG
from ..deps import current_human, current_user, get_attachments_dir, get_db, require_item
from ..media_headers import media_headers
from ..repo import assessment as assessment_repo
from ..repo import attachments as attachments_repo
from ..repo import projects as projects_repo
from .items import _item_is_closed, _require_task_mutation, _require_unlocked

router = APIRouter(tags=["assessment"])
PATH = "/items/{ref}/assessment"
NO_STORE = {"Cache-Control": "no-store"}


class AssessmentOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None = None
    attachment_id: int | None = Field(default=None, gt=0, strict=True)

    @model_validator(mode="after")
    def one_content_type(self) -> AssessmentOption:
        if (self.text is None) == (self.attachment_id is None):
            raise ValueError("Provide either text or an attachment ID.")
        return self


class AssessmentSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criteria: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    options: list[AssessmentOption] = Field(min_length=2, max_length=8)
    correct_option: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def valid_index(self) -> AssessmentSetup:
        if self.correct_option >= len(self.options):
            raise ValueError("The zero-based correct option must refer to an option.")
        return self


class AssessmentSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def _assessment_error(status: int, code: str) -> HTTPException:
    return HTTPException(status, CATALOG[code]["nl"], headers=NO_STORE)


@router.post(PATH, status_code=201)
def configure_assessment(
    ref: str,
    body: AssessmentSetup,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    with db.transaction(conn):
        item = require_item(conn, ref)
        _require_task_mutation(item)
        _require_unlocked(item, user)
        projects_repo.require_writable(conn, item["project_id"])
        reviewer = item["human_test_by_id"]
        if user["kind"] != "agent" or user["id"] != item["assignee_id"]:
            raise _assessment_error(403, "assessment_author")
        if (
            reviewer is None or item["human_test_pending"]
            or item["archived_at"] is not None or _item_is_closed(conn, item)
        ):
            raise _assessment_error(409, "assessment_setup_state")
        options: list[dict] = []
        content_keys = set()
        for option in body.options:
            content: dict[str, str | int]
            if option.text is not None:
                content_keys.add(("text", option.text))
                content = {"kind": "text", "text": option.text}
            else:
                attachment_id = option.attachment_id
                assert attachment_id is not None
                media = assessment_repo.attachment(conn, item["id"], attachment_id)
                if media is None or media["content_type"] not in attachments_repo.ASSESSMENT_MEDIA_TYPES:
                    raise _assessment_error(422, "assessment_media")
                content_keys.add(("media", media["sha256"]))
                kind = "image" if attachments_repo.is_image(media["content_type"]) else "audio"
                content = {"kind": kind, "attachment_id": attachment_id}
            options.append({"id": uuid4().hex, **content})
        if len(content_keys) != len(options):
            raise _assessment_error(422, "assessment_distinct")
        correct_option_id = options[body.correct_option]["id"]
        SystemRandom().shuffle(options)
        assessment_repo.save(conn, item["id"], reviewer, body.criteria, options, correct_option_id)
    response.headers.update(NO_STORE)
    return {"configured": True}


def _review(conn: sqlite3.Connection, ref: str, user: sqlite3.Row) -> tuple[sqlite3.Row, sqlite3.Row]:
    item = require_item(conn, ref)
    row = assessment_repo.get(conn, item["id"])
    if row is None or (not item["human_test_pending"] and row["selected_option_id"] is None):
        raise _assessment_error(404, "assessment_unavailable")
    if row["reviewer_id"] != user["id"] or (
        item["human_test_pending"] and (
            user["id"] != item["human_test_by_id"] or user["id"] != item["assignee_id"]
        )
    ):
        raise _assessment_error(403, "assessment_reviewer")
    return item, row


def _presentation(ref: str, row: sqlite3.Row) -> dict:
    options = []
    for option in assessment_repo.options(row):
        visible = {"id": option["id"], "kind": option["kind"]}
        if option["kind"] == "text":
            visible["text"] = option["text"]
        else:
            visible["media_url"] = f"/api/v1/items/{ref}/assessment/media/{option['id']}"
        options.append(visible)
    result = {"criteria": row["criteria"], "options": options}
    selected = row["selected_option_id"]
    if selected is not None:
        correct = row["correct_option_id"]
        result["result"] = {
            "selected_option_id": selected,
            "correct_option_id": correct,
            "correct": selected == correct,
        }
    return result


@router.get(PATH)
def get_assessment(
    ref: str,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_human),
) -> dict:
    _, row = _review(conn, ref, user)
    response.headers.update(NO_STORE)
    return _presentation(ref, row)


@router.post(PATH + "/submit")
def submit_assessment(
    ref: str,
    body: AssessmentSubmission,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_human),
) -> dict:
    with db.transaction(conn):
        item, row = _review(conn, ref, user)
        projects_repo.require_writable(conn, item["project_id"])
        if row["selected_option_id"] is not None:
            raise _assessment_error(409, "assessment_submitted")
        if item["archived_at"] is not None:
            raise _assessment_error(409, "assessment_unavailable")
        if not any(option["id"] == body.option_id for option in assessment_repo.options(row)):
            raise _assessment_error(422, "assessment_option")
        if not assessment_repo.submit(conn, item["id"], body.option_id):
            raise _assessment_error(409, "assessment_submitted")
        saved = assessment_repo.get(conn, item["id"])
        assert saved is not None
    response.headers.update(NO_STORE)
    return _presentation(ref, saved)


@router.get(PATH + "/media/{option_id}")
def assessment_media(
    ref: str,
    option_id: str,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_human),
    base: str = Depends(get_attachments_dir),
) -> Response:
    item, row = _review(conn, ref, user)
    option = next((o for o in assessment_repo.options(row) if o["id"] == option_id), None)
    if option is None or option["kind"] == "text":
        raise _assessment_error(404, "assessment_unavailable")
    media = assessment_repo.attachment(conn, item["id"], option["attachment_id"])
    if media is None or media["content_type"] not in attachments_repo.ASSESSMENT_MEDIA_TYPES:
        raise _assessment_error(404, "assessment_unavailable")
    path = storage.disk_path(base, media["sha256"])
    if not path.is_file():
        raise _assessment_error(404, "assessment_unavailable")
    return FileResponse(
        path, media_type=media["content_type"],
        headers={**media_headers("option", immutable=False), **NO_STORE},
    )
