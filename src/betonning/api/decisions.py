"""Read project decisions and record human decisions about topic pauses."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from .. import db
from ..deps import current_human, current_user, get_db, require_project
from ..repo import decisions, projects

router = APIRouter(tags=["decisions"])
DecisionId = Annotated[int, Field(gt=0, le=2**63 - 1)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProjectScope(Input):
    kind: Literal["project"]


class LabelScope(Input):
    kind: Literal["label"]
    label: str = Field(min_length=1, max_length=300)


class Record(Input):
    source: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=2000)


class Decision(Record):
    kind: Literal["decision"]
    scope: Annotated[ProjectScope | LabelScope, Field(discriminator="kind")]
    supersedes: DecisionId | None = None


class Pause(Record):
    kind: Literal["pause"]
    scope: LabelScope
    resume_condition: str = Field(min_length=1, max_length=1000)
    supersedes: DecisionId | None = None


class Resume(Record):
    kind: Literal["resume"]
    supersedes: DecisionId
    condition_met: StrictBool

    @field_validator("condition_met")
    @classmethod
    def require_confirmation(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Confirm that the pause's resume condition has been met.")
        return value


@router.get("/projects/{key}/decisions")
def list_decisions(
    key: str, effective_only: bool = True,
    limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
    conn=Depends(get_db), _=Depends(current_user),
) -> list[dict]:
    project = require_project(conn, key)
    return decisions.list_for_project(conn, project["id"], effective_only=effective_only, limit=limit, offset=offset)


@router.post("/projects/{key}/decisions", status_code=201)
def create_decision(
    key: str, body: Annotated[Decision | Pause | Resume, Body(discriminator="kind")],
    conn=Depends(get_db), human=Depends(current_human),
) -> dict:
    scope_label = body.scope.label if not isinstance(body, Resume) and isinstance(body.scope, LabelScope) else None
    try:
        with db.transaction(conn):
            project = require_project(conn, key)
            projects.require_writable(conn, project["id"])
            return decisions.create(
                conn, project["id"], kind=body.kind, source=body.source, reason=body.reason,
                scope_label=scope_label, resume_condition=body.resume_condition if isinstance(body, Pause) else None,
                supersedes=body.supersedes, actor_id=human["id"],
            )
    except LookupError as exc:
        raise HTTPException(422, str(exc)) from exc
    except decisions.SupersessionConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/projects/{key}/decisions/{decision_id}")
def get_decision(
    key: str, decision_id: Annotated[int, Path(gt=0, le=2**63 - 1)],
    conn=Depends(get_db), _=Depends(current_user),
) -> dict:
    project = require_project(conn, key)
    decision = decisions.get(conn, project["id"], decision_id)
    if decision is None:
        raise HTTPException(404, "Decision unavailable")
    return decision
