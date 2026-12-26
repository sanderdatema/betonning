"""Voluntary product feedback from authenticated agents."""
from __future__ import annotations

import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from .. import feedback_peer
from ..deps import current_human, current_user, get_db
from ..repo import feedback

router = APIRouter(tags=["feedback"])

# Accept short observations only. Do not copy URLs, credentials or pasted conversations.
_UNSAFE = re.compile(
    r"(?i)@|://|www\.|\b(?:bearer\s+|bt_|sk-|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16})"
    r"|(?:password|passwd|wachtwoord|token|secret|api[ _-]?key|authorization|cookie)\s*[:=]"
    r"|\b[A-Za-z0-9_-]{32,}\b|/(?:Users|home)/|\x00|```|-----BEGIN "
    r"|(?:^|\n)\s*(?:assistant|system|user|gebruiker|agent)\s*:"
)


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: Literal["bug", "usability", "feature", "instructions"]
    title: str = Field(min_length=8, max_length=160)
    description: str = Field(min_length=12, max_length=1200)
    suggestion: str | None = Field(default=None, max_length=500)
    tool: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,63}$")
    source_project: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{1,20}$")
    session_id: UUID
    existing_ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{1,20}-[0-9]{1,18}$")
    distinct_reason: str | None = Field(default=None, min_length=8, max_length=300)
    source_refs: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9]{1,20}-[0-9]{1,18}$")]] = Field(
        default_factory=list, max_length=16,
    )
    source_refs_consent: StrictBool = False
    additional_evidence: str | None = Field(default=None, min_length=12, max_length=500)

    @model_validator(mode="after")
    def validate_optional_fields(self):
        if self.source_refs and not self.source_refs_consent:
            raise ValueError("Source references require explicit user consent.")
        if self.additional_evidence and not self.existing_ref:
            raise ValueError("Additional evidence requires a confirmed existing_ref.")
        return self

    @field_validator("title", "description", "suggestion", "tool", "distinct_reason", "additional_evidence")
    @classmethod
    def safe_text(cls, value):
        if value is not None and (not feedback.normalize(value) or _UNSAFE.search(value)):
            raise ValueError("Provide a short anonymized observation without credentials or raw output.")
        return value


@router.get("/feedback")
def list_feedback(
    request: Request,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    conn=Depends(get_db), user=Depends(current_user),
):
    peer = request.app.state.feedback_peer
    if peer.origin and user["kind"] == "agent":
        result = feedback_peer.exchange(peer, "GET", params={"limit": limit, "offset": offset})
        return {**result, "mode": "central"}
    try:
        return feedback.list_feedback(conn, user, limit, offset)
    except PermissionError:
        raise HTTPException(403, "Feedback listing unavailable for this credential.") from None


@router.get("/feedback/findings")
def list_findings(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    conn=Depends(get_db), user=Depends(current_user),
):
    try:
        return feedback.list_findings(conn, user, limit, offset)
    except PermissionError:
        raise HTTPException(403, "Feedback listing unavailable for this credential.") from None


class FindingReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["open", "rejected", "linked"]
    rationale: str = Field(min_length=1, max_length=1200)
    followup_ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9]{1,20}-[0-9]{1,18}$")

    @model_validator(mode="after")
    def validate_followup(self):
        if (self.decision == "linked") != (self.followup_ref is not None):
            raise ValueError("Provide a follow-up reference for a linked decision only.")
        return self


@router.post("/feedback/{ref}/review")
def review_finding(ref: str, body: FindingReview, conn=Depends(get_db), user=Depends(current_human)):
    try:
        return feedback.review_finding(conn, user, ref, body)
    except LookupError:
        raise HTTPException(404, "Feedback finding not found.") from None
    except PermissionError:
        raise HTTPException(403, "Invalid or inaccessible feedback target.") from None
    except feedback.InvalidDecision:
        raise HTTPException(422, "A finding cannot link to itself.") from None


@router.post("/feedback")
def submit_feedback(request: Request, body: Feedback, conn=Depends(get_db), user=Depends(current_user)):
    if user["kind"] != "agent":
        raise HTTPException(403, "Agent feedback only.")
    peer = request.app.state.feedback_peer
    if peer.origin:
        payload = body.model_dump(mode="json", exclude_none=True, include={
            "category", "title", "description", "suggestion", "tool", "existing_ref",
            "distinct_reason", "additional_evidence",
        })
        payload["session_id"] = peer.session_alias(user["id"], body.session_id)
        return feedback_peer.exchange(peer, "POST", payload=payload)
    try:
        return feedback.submit(conn, user, body)
    except feedback.InvalidDecision:
        raise HTTPException(409, "Submit the report again and review current candidates.") from None
    except PermissionError:
        raise HTTPException(403, "Invalid or inaccessible feedback source.") from None


def require_peer(request: Request, conn=Depends(get_db)):
    peer = request.app.state.feedback_peer
    if not peer.accepts(request.headers.get("authorization", "")) or feedback.get_peer_actor(conn) is None:
        raise HTTPException(401, "Feedback peer authentication required.")


@router.get("/feedback/peer", dependencies=[Depends(require_peer)])
def list_peer_feedback(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    conn=Depends(get_db),
):
    return feedback.list_peer_feedback(conn, limit, offset)


@router.post("/feedback/peer", dependencies=[Depends(require_peer)])
def receive_feedback(body: Feedback, conn=Depends(get_db)):
    if body.source_refs or body.source_project or body.source_refs_consent:
        raise HTTPException(422, "Local source references cannot be shared.")
    try:
        return feedback.submit_peer_feedback(conn, body)
    except (feedback.InvalidDecision, PermissionError):
        raise HTTPException(409, "Refresh the central feedback list before retrying.") from None
