"""Read-only per-item model usage and execution evidence."""
import sqlite3

from fastapi import APIRouter, Depends

from ..deps import current_user, get_db, require_item
from ..repo import model_usage

router = APIRouter(tags=['model-usage'])


@router.get('/items/{ref}/model-usage')
def get_model_usage(ref: str, conn: sqlite3.Connection = Depends(get_db),
                    user: sqlite3.Row = Depends(current_user)) -> dict:
    item = require_item(conn, ref)
    return model_usage.for_item(conn, item['id'], ref, user)
