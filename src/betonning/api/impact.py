"""Read-only project impact preview for candidate tickets."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import db
from ..deps import current_user, get_db, require_project
from ..models import OrderingTarget
from ..repo import impact
from .coordination import FilePath

router = APIRouter(tags=["items"])
Target = Annotated[str, Field(min_length=1, max_length=80)]
Label = Annotated[str, Field(min_length=1, max_length=300)]


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    description_md: str | None = Field(default=None, max_length=60000)
    plan_md: str | None = Field(default=None, max_length=60000)
    labels: list[Label] | None = Field(default=None, max_length=100)
    key: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_-]{0,79}$")
    files: list[FilePath] = Field(default_factory=list, max_length=100)
    interface_version: str | None = Field(default=None, max_length=200)
    scope: str | None = Field(default=None, max_length=2000)
    parent: Target | None = None
    blocked_by: list[Target] = Field(default_factory=list, max_length=50)
    prefer_after: list[OrderingTarget] = Field(default_factory=list, max_length=50)
    relates_to: list[Target] = Field(default_factory=list, max_length=50)


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Draft] = Field(min_length=1, max_length=50)
    exclude_refs: list[Target] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def unique_keys(self):
        keys = [item.key for item in self.items if item.key is not None]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate batch key.")
        return self


@router.post("/projects/{key}/items/impact-preview")
def preview_impact(
    key: str,
    body: Preview,
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """Compare draft tickets with project history and each other without writing."""
    with db.transaction(conn, immediate=False):
        project = require_project(conn, key)
        return impact.preview(conn, project, [draft.model_dump() for draft in body.items], body.exclude_refs)
