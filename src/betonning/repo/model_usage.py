"""Read recorded execution metadata alongside the current model mapping."""
from __future__ import annotations

import json
import sqlite3

from . import model_classes


def for_item(conn: sqlite3.Connection, item_id: int, ref: str, user: sqlite3.Row) -> dict:
    cls = model_classes.class_of_item(conn, item_id)
    query = ("SELECT r.id AS request_id, u.handle, x.id AS run_id, x.phase, "
             "x.started_at, x.ended_at, x.external_run_id, x.evidence, x.model_usage "
             "FROM execution_runs x JOIN execution_requests r ON r.id=x.request_id "
             "JOIN users u ON u.id=r.user_id WHERE r.item_id=?")
    params = [item_id]
    if user['kind'] != 'human':
        query += ' AND r.user_id=?'
        params.append(user['id'])
    rows = conn.execute(query + ' ORDER BY x.id', params)
    runs = []
    for row in rows:
        usage = json.loads(row['model_usage']) if row['model_usage'] is not None else None
        started, ended = row['started_at'], row['ended_at']
        runs.append({
            'request_id': row['request_id'], 'run_id': row['run_id'],
            'external_run_id': row['external_run_id'], 'agent': row['handle'],
            'phase': row['phase'],
            'current_advice': {'class': cls, 'model': model_classes.model_for(conn, row['handle'], cls)},
            'advice_source': 'current model_classes and item labels; not a historical snapshot',
            'reported_usage': usage, 'usage_source': 'executor completion report' if usage is not None else None,
            'duration_seconds': ended - started if started is not None and ended is not None and ended >= started else None,
            'duration_source': 'execution_runs timestamps' if started is not None and ended is not None and ended >= started else None,
            'evidence': json.loads(row['evidence']), 'evidence_source': 'executor completion report',
        })
    return {'ref': ref, 'current_class': cls, 'runs': runs}
