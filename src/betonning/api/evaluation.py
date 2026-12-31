"""Authentication and validation for evaluation findings on task tickets."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import db
from ..deps import current_human, current_user, get_db
from ..models import EvidenceAttachmentIds, FollowupProposalIn, TicketRef
from ..outbound import outbound
from ..repo import evaluation

router = APIRouter(tags=["items"])

Category = Literal["bug", "suspicion", "improvement", "design_question", "preference", "performance", "limitation"]
Decision = Literal["open", "rejected", "linked", "converted"]


class FindingIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: Category
    title: str = Field(min_length=1, max_length=300)
    notes_md: str | None = Field(default=None, min_length=1, max_length=6000)
    evidence_md: str | None = Field(default=None, min_length=1, max_length=6000)
    origin: str | None = Field(default=None, min_length=1, max_length=300)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    followup_proposal: FollowupProposalIn | None = None
    evidence_attachment_ids: EvidenceAttachmentIds = Field(default_factory=list)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Decision
    reason: str = Field(min_length=1, max_length=1200)
    followup_ref: TicketRef | None = None

    @model_validator(mode="after")
    def validate_followup(self):
        if self.decision != "linked" and self.followup_ref is not None:
            raise ValueError("Provide a follow-up ticket reference for a linked decision only.")
        return self


_ERROR_STATUS = {
    "ticket_missing": 404,
    "finding_missing": 404,
    "target_forbidden": 403,
    "human_only": 403,
    "archived": 409,
    "locked": 409,
    "already_resolved": 409,
    "missing_backlog": 409,
    "request_reuse": 409,
    "invalid_target": 422,
    "invalid_evidence": 422,
    "proposal_requires_link": 422,
}


def _http_error(error):
    code = error.args[0]
    return HTTPException(_ERROR_STATUS[code], outbound(f"evaluation.{code}"))


@router.get("/items/{ref}/evaluations")
def list_findings(
    ref: str,
    status: Decision | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
    conn=Depends(get_db),
    user=Depends(current_user),
):
    try:
        with db.transaction(conn, immediate=False):
            return evaluation.list_findings(conn, ref, user, status=status, limit=limit, offset=offset)
    except evaluation.EvaluationError as error:
        raise _http_error(error) from None


@router.post("/items/{ref}/evaluations", status_code=201)
def record_finding(ref: str, body: FindingIn, conn=Depends(get_db), user=Depends(current_user)):
    try:
        return evaluation.record_finding(conn, ref, user, **body.model_dump())
    except evaluation.EvaluationError as error:
        raise _http_error(error) from None


@router.post("/items/{ref}/evaluations/{finding_id}/decision")
def decide(
    ref: str,
    finding_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    body: DecisionIn,
    conn=Depends(get_db),
    user=Depends(current_human),
):
    try:
        return evaluation.decide(conn, ref, finding_id, user, **body.model_dump())
    except evaluation.EvaluationError as error:
        raise _http_error(error) from None
