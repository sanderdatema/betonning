"""Advisory work ownership and overlap for ticket planning."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .. import db
from ..deps import current_user, get_db, require_item
from .items import _require_unlocked
from ..repo import coordination

router = APIRouter(tags=["coordination"])

FilePath = Annotated[str, Field(min_length=1, max_length=500)]


class Coordination(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    owner: str | None = Field(default=None, max_length=200)
    scope: str | None = Field(default=None, max_length=2000)
    files: list[FilePath] = Field(default_factory=list, max_length=100)
    interface_version: str | None = Field(default=None, max_length=200)
    integration_status: str | None = Field(default=None, max_length=200)


def _item(conn, ref, *, write=False):
    item = require_item(conn, ref)
    if item["item_type"] != "task":
        raise HTTPException(409, "Coordination is available for tasks only.")
    if write and item["archived_at"] is not None:
        raise HTTPException(409, "Archived items cannot be modified.")
    return item


def _result(conn, item, files=None, interface_version=None, preview=False):
    saved = coordination.get(conn, item["id"])
    effective = saved or {"files": [], "interface_version": None}
    overlaps, truncated = coordination.overlaps(
        conn, item, files if preview and files is not None else effective["files"],
        interface_version if preview and interface_version is not None else effective["interface_version"])
    return {"coordination": saved, "overlaps": overlaps, "overlaps_truncated": truncated}


@router.get("/items/{ref}/coordination")
def get_coordination(ref: str, files: Annotated[list[FilePath] | None, Query(max_length=100)] = None,
                     interface_version: Annotated[str | None, Query(max_length=200)] = None,
                     conn=Depends(get_db), user=Depends(current_user)):
    item = _item(conn, ref)
    return _result(conn, item, files, interface_version, files is not None or interface_version is not None)


@router.put("/items/{ref}/coordination")
def put_coordination(ref: str, body: Coordination, conn=Depends(get_db), user=Depends(current_user)):
    with db.transaction(conn):
        item = _item(conn, ref, write=True)
        _require_unlocked(item, user)
        coordination.save(conn, item["id"], body.model_dump())
        return _result(conn, item)
