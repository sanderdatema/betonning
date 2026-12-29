"""Administrative transfer of complete wiki snapshots."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import credential_policy, hindsight, hindsight_tickets
from ..deps import current_human, current_user, get_db
from ..outbound import outbound
from ..repo import wiki_migration as repo

router = APIRouter(prefix="/wiki-migration", tags=["wiki"])


def _unrestricted(user, scope):
    if credential_policy.projects(user) is not None or scope not in credential_policy.scopes(user):
        raise HTTPException(403, "An unrestricted project credential with the required scope is needed.")


@router.get("/export")
def export(history: bool = False, after: Annotated[int, Query(ge=0)] = 0,
           limit: Annotated[int, Query(ge=1, le=40)] = 40,
           conn=Depends(get_db), user=Depends(current_user)):
    _unrestricted(user, "read")
    try:
        return repo.batch(conn, history, after, limit)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


class ActivateLocal(BaseModel):
    # External-only documents and derived sources are outside the SQLite catalogue.
    external_sources_reconciled: Literal[True]


@router.post("/activate-local")
def activate_local(body: ActivateLocal, request: Request,
                   conn=Depends(get_db), user=Depends(current_human)):
    _unrestricted(user, "admin")
    _unrestricted(user, "memory:write")
    try:
        with hindsight_tickets.delivery_lock(request.app.state.db_path):
            repo.activate_local(conn)
    except BlockingIOError:
        raise HTTPException(409, outbound("wiki.cutover_busy")) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"mode": "local"}


class FinalizeRow(BaseModel):
    history: bool
    id: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/{operation}")
def finalize(operation: Literal["finalize", "rehydrate"], rows: Annotated[list[FinalizeRow], Field(min_length=1, max_length=40)],
             conn=Depends(get_db), user=Depends(current_user)):
    _unrestricted(user, "admin")
    _unrestricted(user, "memory:write")
    if not hindsight.enabled():
        raise HTTPException(409, "Hindsight must be configured before finalization.")
    try:
        for row in rows:
            repo.finalize(conn, row.history, row.id, row.sha256, rehydrate=operation == "rehydrate")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"verified": len(rows)}
