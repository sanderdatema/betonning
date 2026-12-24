"""Authenticated read-only access to the installed agent guides."""
from fastapi import APIRouter, Depends, HTTPException

from ..agent_skills import NAMES, guide
from ..deps import current_user

router = APIRouter(tags=["skills"], dependencies=[Depends(current_user)])


@router.get("/skills")
def list_skills() -> list[dict[str, str]]:
    return [{k: v for k, v in guide(name).items() if k != "body_md"} for name in NAMES]


@router.get("/skills/{name}")
def get_skill(name: str) -> dict[str, str]:
    if name not in NAMES:
        raise HTTPException(404, "Unknown skill")
    return guide(name)
