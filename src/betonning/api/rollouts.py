"""Register observed rollout evidence and look it up by ticket."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .. import credential_policy, db
from ..api_error_codes import CATALOG
from ..deps import current_user, get_db, require_item
from ..repo import items, projects, rollouts
from .completion import CompletionCheck
from .items import _require_task_mutation, _require_unlocked

router = APIRouter(tags=["rollouts"])

_MAX_SQLITE_INT = (1 << 63) - 1
_RequestId = Annotated[
    str, StringConstraints(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")
]
_Ref = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=50)]
_Commit = Annotated[
    str, StringConstraints(pattern=r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$", to_lower=True)
]


def _normalize_ref(ref: str) -> str:
    key, seq = items.parse_ref(ref)
    if seq > _MAX_SQLITE_INT:
        raise ValueError("Invalid ticket sequence")
    return f"{key.upper()}-{seq}"


class RolloutEnvironment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    outcome: Literal["passed", "failed", "skipped"]
    commit: _Commit | None = Field(description="Observed active commit, or null if unknown.")
    restart: CompletionCheck
    health_check: CompletionCheck


class RolloutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: _RequestId
    refs: list[_Ref] = Field(min_length=1, max_length=50)
    commit: _Commit = Field(description="Git commit recorded or rolled out.")
    environments: list[RolloutEnvironment] = Field(
        max_length=10, description="Observed environments; use an empty list for a local commit without rollout."
    )

    @field_validator("refs")
    @classmethod
    def normalize_refs(cls, refs: list[str]) -> list[str]:
        normalized = [_normalize_ref(ref) for ref in refs]
        if len(set(normalized)) != len(refs):
            raise ValueError("Ticket refs must be unique")
        return sorted(normalized)

    @model_validator(mode="after")
    def validate_environments(self) -> RolloutIn:
        names = {environment.name.casefold() for environment in self.environments}
        if len(names) != len(self.environments):
            raise ValueError("Environment names must be unique")
        for environment in self.environments:
            checks = (environment.restart.outcome, environment.health_check.outcome)
            if environment.outcome == "passed" and (
                environment.commit != self.commit or checks != ("passed", "passed")
            ):
                raise ValueError("A passed environment requires the rollout commit and two passed checks")
            if environment.outcome == "skipped" and checks != ("skipped", "skipped"):
                raise ValueError("A skipped environment requires two skipped checks")
        return self


@router.post("/rollouts")
def register_rollout(
    body: RolloutIn,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    """Atomically store one observation for all referenced tickets."""
    allowed = credential_policy.projects(user)
    if allowed is not None and any(ref.rsplit("-", 1)[0] not in allowed for ref in body.refs):
        raise HTTPException(403, "Target outside the credential's project scope")

    environments = [
        env.model_dump() for env in sorted(body.environments, key=lambda env: env.name)
    ]
    outcomes = {env.outcome for env in body.environments}
    outcome = "skipped" if not outcomes else outcomes.pop() if len(outcomes) == 1 else "partial"
    with db.transaction(conn):
        targets = [require_item(conn, ref) for ref in body.refs]
        item_ids = {item["id"] for item in targets}
        existing = rollouts.by_request(conn, user["id"], body.request_id)
        if existing is not None:
            if (
                existing["commit"] != body.commit
                or existing["environments"] != environments
                or rollouts.original_item_ids(conn, existing["id"]) != item_ids
            ):
                raise HTTPException(409, "Request ID already used for different rollout evidence")
            return {**existing, "refs": body.refs, "replayed": True}

        for item in targets:
            _require_task_mutation(item)
            _require_unlocked(item, user)
        for project_id in {item["project_id"] for item in targets}:
            projects.require_writable(conn, project_id)

        result = rollouts.create(
            conn,
            actor_id=user["id"],
            request_id=body.request_id,
            commit=body.commit,
            environments=environments,
            outcome=outcome,
            item_ids=item_ids,
        )
    return {**result, "refs": body.refs, "replayed": False}


@router.get("/items/{ref}/rollouts")
def list_rollouts(
    ref: str,
    limit: int = Query(default=10, ge=1, le=20),
    before_id: int | None = Query(default=None, ge=1, le=_MAX_SQLITE_INT),
    conn: sqlite3.Connection = Depends(get_db),
    _: sqlite3.Row = Depends(current_user),
) -> dict:
    """List recent evidence for a ticket without disclosing other ticket refs."""
    try:
        ref = _normalize_ref(ref)
    except ValueError as exc:
        raise HTTPException(404, "Invalid ticket ref") from exc
    item = require_item(conn, ref)
    return {
        "ref": ref,
        "rollouts": rollouts.list_for_item(conn, item["id"], limit=limit, before_id=before_id),
    }


class RolloutLinkCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: _RequestId
    target_ref: _Ref

    @field_validator("target_ref")
    @classmethod
    def normalize_target(cls, ref: str) -> str:
        return _normalize_ref(ref)


@router.post("/items/{ref}/rollouts/{rollout_id}/correct-link")
def correct_rollout_link(
    ref: str,
    rollout_id: Annotated[int, Field(ge=1, le=_MAX_SQLITE_INT)],
    body: RolloutLinkCorrection,
    conn: sqlite3.Connection = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> dict:
    """Move one local commit link. People and the original recorder may correct it."""
    try:
        ref = _normalize_ref(ref)
    except ValueError as exc:
        raise HTTPException(404, f"Ongeldige ref: {ref}") from exc
    if ref == body.target_ref:
        raise HTTPException(422, CATALOG["delivery_same_ticket"]["nl"])

    with db.transaction(conn):
        source = require_item(conn, ref)
        link = rollouts.item_link(conn, source["id"], rollout_id)
        if link is None:
            raise HTTPException(404, CATALOG["delivery_link_missing"]["nl"])
        if not rollouts.may_correct(user, link["actor_id"]):
            raise HTTPException(403, CATALOG["delivery_correction_forbidden"]["nl"])
        target = require_item(conn, body.target_ref)
        for item in (source, target):
            _require_task_mutation(item)
            _require_unlocked(item, user)
            projects.require_writable(conn, item["project_id"])
            if item["archived_at"] is not None:
                raise HTTPException(409, CATALOG["delivery_ticket_archived"]["nl"])

        existing = rollouts.correction_by_request(conn, user["id"], body.request_id)
        if existing is not None:
            if existing != (rollout_id, source["id"], target["id"]):
                raise HTTPException(409, CATALOG["delivery_correction_request_used"]["nl"])
            return {"replayed": True}
        if not link["active"]:
            raise HTTPException(409, CATALOG["delivery_link_missing"]["nl"])
        rollouts.correct_link(conn, link, source["id"], target["id"], user["id"], body.request_id)
    return {"replayed": False}
