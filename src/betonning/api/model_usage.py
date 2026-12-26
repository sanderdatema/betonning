"""Per-item model evidence and human attribution of observed outcomes."""
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from .. import db
from ..api_error_codes import CATALOG
from ..deps import current_human, current_user, get_db, require_item
from ..repo import model_usage, projects

router = APIRouter(tags=['model-usage'])
StoredID = Annotated[int, Path(ge=1, le=2**63 - 1)]


class OutcomeIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    kind: Literal['correction', 'reopening', 'regression']
    rationale: str = Field(min_length=1, max_length=2000)


@router.get('/items/{ref}/model-usage')
def get_model_usage(ref: str, conn: sqlite3.Connection = Depends(get_db),
                    user: sqlite3.Row = Depends(current_user)) -> dict:
    with db.transaction(conn, immediate=False):
        item = require_item(conn, ref)
        return model_usage.for_item(conn, item, ref, user)


@router.put('/items/{ref}/model-usage/runs/{run_id}/outcomes/{event_id}')
def attribute_outcome(ref: str, run_id: StoredID, event_id: StoredID, body: OutcomeIn,
                      conn: sqlite3.Connection = Depends(get_db),
                      human: sqlite3.Row = Depends(current_human)) -> dict:
    """Record a human's evidence-based interpretation of a source event."""
    with db.transaction(conn):
        item = require_item(conn, ref)
        projects.require_writable(conn, item['project_id'])
        try:
            model_usage.attribute_outcome(conn, item['id'], run_id, event_id,
                                          body.kind, body.rationale, human['id'])
        except LookupError as exc:
            raise HTTPException(404, CATALOG[exc.args[0]]['nl']) from exc
        except ValueError as exc:
            raise HTTPException(409, CATALOG[str(exc)]['nl']) from exc
    return {'run_id': run_id, 'event_id': event_id, 'kind': body.kind}
