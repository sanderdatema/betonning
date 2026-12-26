"""Approve a bounded package and read its current resumption advice."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator

from .. import db
from ..deps import current_human, current_user, get_db, require_project
from ..repo import projects, resumption, work_packages

router = APIRouter(tags=["work-packages"])
PackageId = Annotated[int, Path(ge=1, le=2**63 - 1)]
TicketRef = Annotated[str, Field(min_length=3, max_length=64)]
Condition = Annotated[str, Field(min_length=1, max_length=1000)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SelectedTicket(Input):
    ref: TicketRef
    preparation: Condition | None = None


class Approval(Input):
    approved: StrictBool
    goal: str = Field(min_length=1, max_length=2000)
    selection: list[SelectedTicket] = Field(min_length=1, max_length=100)
    excluded_refs: list[TicketRef] = Field(default_factory=list, max_length=100)
    exclusions: list[Condition] = Field(default_factory=list, max_length=20)
    stop_conditions: list[Condition] = Field(min_length=1, max_length=20)
    valid_until: AwareDatetime

    @field_validator("approved")
    @classmethod
    def require_approval(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Confirm approval of the work package.")
        return value


@router.post("/projects/{key}/work-packages", status_code=201)
def approve_package(key: str, body: Approval, conn=Depends(get_db), human=Depends(current_human)) -> dict:
    try:
        with db.transaction(conn):
            project = require_project(conn, key)
            projects.require_writable(conn, project["id"])
            package_id = work_packages.approve(
                conn, project, goal=body.goal, selection=[entry.model_dump() for entry in body.selection],
                excluded_refs=body.excluded_refs, exclusions=body.exclusions, stop_conditions=body.stop_conditions,
                valid_until=body.valid_until, actor_id=human["id"],
            )
    except work_packages.InvalidPackage as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": package_id, "project": project["key"]}


@router.get("/projects/{key}/work-packages/{package_id}")
def resume_package(key: str, package_id: PackageId, conn=Depends(get_db), user=Depends(current_user)) -> dict:
    with db.transaction(conn, immediate=False):
        project = require_project(conn, key)
        package = work_packages.resume(conn, project, package_id, user)
        if package is None:
            raise HTTPException(404, "Unknown work package.")
        return package


@router.get("/projects/{key}/resume")
def resume_work(
    key: str,
    package_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    since_revision: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
    conn=Depends(get_db),
    user=Depends(current_user),
) -> dict:
    with db.transaction(conn, immediate=False):
        project = require_project(conn, key)
        result = resumption.brief(conn, project, user, package_id=package_id, limit=limit,
                                  since_revision=since_revision)
        if result is None:
            raise HTTPException(404, "Unknown work package.")
        return result
