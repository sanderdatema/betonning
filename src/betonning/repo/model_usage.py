"""Read execution evidence alongside the current mapping without changing it."""
from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_right

from . import model_classes

_METRICS = ('active_seconds', 'input_tokens', 'output_tokens', 'cost_usd', 'tool_calls', 'retries', 'escalations')


def advice_for(conn: sqlite3.Connection, item_id: int, handle: str | None) -> dict:
    cls = model_classes.class_of_item(conn, item_id)
    return {'class': cls, 'model': model_classes.model_for(conn, handle, cls), 'effort': None}


def _comparison(advice, usage, *, choice=None, usage_source=None):
    advice = advice or {}
    usage = usage or {}
    choice = choice or {}
    advised_effort = advice.get('effort') or choice.get('advised_effort')
    return {
        'model_matches': _same_known(advice.get('model'), usage.get('model')),
        'effort_matches': _same_known(advised_effort, usage.get('effort')),
        'advised_effort_source': ('executor claim' if choice.get('advised_effort') and
                                  advice.get('effort') is None else None),
        'deviation_reason': usage.get('deviation_reason') or choice.get('deviation_reason'),
        'deviation_source': (usage_source if usage.get('deviation_reason') else
                             'executor claim' if choice.get('deviation_reason') else None),
    }


def _same_known(left, right):
    return left == right if left is not None and right is not None else None


def _totals(reports):
    """Combine nonoverlapping reported measurements and mark incomplete totals."""
    values: dict[str, list[int | float]] = {key: [] for key in _METRICS}
    complete = {key: bool(reports) for key in _METRICS}
    for report in reports:
        branches: dict[str | None, list[dict]] = {}
        for child in (report or {}).get('delegated_runs') or []:
            branches.setdefault(child.get('parent_id'), []).append(child)

        def collect(run, run_id, remaining):
            descendants = branches.get(run_id, ())
            for key in remaining:
                amount = run.get(key)
                if amount is None:
                    complete[key] = False
                else:
                    values[key].append(amount)
            child_metrics = tuple(
                key for key in remaining if run.get('usage_scope') != 'inclusive' or run.get(key) is None
            )
            for child in descendants:
                collect(child, child['id'], child_metrics)

        collect(report or {}, None, _METRICS)
    totals = {}
    for key in _METRICS:
        amount = sum(values[key]) if values[key] else None
        if isinstance(amount, float) and not math.isfinite(amount):
            amount = None
            complete[key] = False
        totals[key] = {'reported_value': amount, 'complete': complete[key]}
    return totals


def _signals(conn, item_id, project_id):
    """Collect human workflow observations and run boundaries by event order."""
    states = {row['name']: row['grp'] for row in conn.execute(
        'SELECT name, grp FROM states WHERE project_id=?', (project_id,),
    )}
    claimed, completed, observed = [], {}, []
    rows = conn.execute(
        "SELECT e.id, e.type, e.payload, e.created_at, u.handle "
        "FROM events e LEFT JOIN users u ON u.id=e.actor_id "
        "LEFT JOIN execution_outcomes o ON o.event_id=e.id "
        "WHERE e.item_id=? AND (e.type IN ('execution.claimed','execution.completed') OR "
        "(e.type='item.updated' AND u.kind='human' AND o.event_id IS NULL AND "
        "(json_type(e.payload,'$.content_revision')='object' OR json_type(e.payload,'$.state')='object'))) "
        "ORDER BY e.id", (item_id,),
    )
    for row in rows:
        if row['type'] == 'execution.claimed':
            claimed.append(row['id'])
        elif row['type'] == 'execution.completed':
            payload = json.loads(row['payload'])
            completed[payload.get('execution_id'), payload.get('fence')] = row['id']
        else:
            payload = json.loads(row['payload'])
            revision = payload.get('content_revision')
            if isinstance(revision, dict):
                observed.append(_signal(row, 'content_revision', revision.get('reason'), 'temporal_association'))
            state = payload.get('state')
            if isinstance(state, dict) and states.get(state.get('from')) == 'completed' and states.get(state.get('to')) in (
                'backlog', 'unstarted', 'started',
            ):
                observed.append(_signal(row, 'reopening', None, 'temporal_association'))
    return claimed, completed, observed


def _attributed_outcomes(conn, item_id, user):
    query = (
        "SELECT e.id, e.type, e.created_at, source.handle, o.run_id, o.kind, o.rationale, "
        "reviewer.handle AS attributed_by, o.created_at AS attributed_at "
        "FROM execution_outcomes o JOIN events e ON e.id=o.event_id "
        "JOIN execution_runs x ON x.id=o.run_id JOIN execution_requests r ON r.id=x.request_id "
        "LEFT JOIN users source ON source.id=e.actor_id LEFT JOIN users reviewer ON reviewer.id=o.actor_id "
        "WHERE r.item_id=?"
    )
    params = [item_id]
    if user['kind'] != 'human':
        query += ' AND r.user_id=?'
        params.append(user['id'])
    results: dict[int, list[dict]] = {}
    for row in conn.execute(query + ' ORDER BY e.id', params):
        results.setdefault(row['run_id'], []).append(
            _signal(row, row['kind'], row['rationale'], 'human_attributed') | {
                'attributed_by': row['attributed_by'], 'attributed_at': row['attributed_at'],
            }
        )
    return results


def _signal(row, kind, rationale, attribution):
    return {
        'kind': kind, 'event_id': row['id'], 'event_type': row['type'],
        'actor': row['handle'], 'created_at': row['created_at'],
        'attribution': attribution, 'rationale': rationale,
    }


def _completion_event(conn, run):
    return conn.execute(
        "SELECT id FROM events WHERE item_id=? AND type='execution.completed' "
        "AND json_extract(payload,'$.execution_id')=? AND json_extract(payload,'$.fence')=?",
        (run['item_id'], run['request_id'], run['fence']),
    ).fetchone()


def attribute_outcome(conn, item_id, run_id, event_id, kind, rationale, actor_id):
    """Attach human interpretation to one completed result and source event."""
    run = conn.execute(
        "SELECT x.*, r.item_id FROM execution_runs x JOIN execution_requests r ON r.id=x.request_id "
        "WHERE x.id=? AND r.item_id=? AND x.phase='completed'", (run_id, item_id),
    ).fetchone()
    event = conn.execute(
        "SELECT e.* FROM events e JOIN users u ON u.id=e.actor_id "
        "WHERE e.id=? AND e.item_id=? AND u.kind='human' "
        "AND e.type IN ('item.updated', 'comment.created', 'evaluation.decided')", (event_id, item_id),
    ).fetchone()
    completed = _completion_event(conn, run) if run is not None else None
    if event is None or completed is None or event_id <= completed['id']:
        raise LookupError('model_usage_outcome_source')
    existing = conn.execute('SELECT * FROM execution_outcomes WHERE event_id=?', (event_id,)).fetchone()
    if existing is not None:
        if (existing['run_id'], existing['kind'], existing['rationale'], existing['actor_id']) != (
            run_id, kind, rationale, actor_id,
        ):
            raise ValueError('model_usage_outcome_conflict')
        return
    conn.execute(
        'INSERT INTO execution_outcomes(event_id,run_id,kind,actor_id,rationale) VALUES(?,?,?,?,?)',
        (event_id, run_id, kind, actor_id, rationale),
    )


def for_item(conn: sqlite3.Connection, item: sqlite3.Row, ref: str, user: sqlite3.Row) -> dict:
    item_id = item['id']
    cls = model_classes.class_of_item(conn, item_id)
    query = ("SELECT r.id AS request_id, u.handle, x.id AS run_id, x.phase, x.fence, "
             "x.claimed_at, x.started_at, x.ended_at, x.external_run_id, x.evidence, x.model_decision, x.model_usage "
             "FROM execution_runs x JOIN execution_requests r ON r.id=x.request_id "
             "JOIN users u ON u.id=r.user_id WHERE r.item_id=?")
    params = [item_id]
    if user['kind'] != 'human':
        query += ' AND r.user_id=?'
        params.append(user['id'])
    rows = conn.execute(query + ' ORDER BY x.id', params).fetchall()
    runs, reports = [], []
    claimed, completed, observed = _signals(conn, item_id, item['project_id']) if rows else ([], {}, [])
    observed_ids = [signal['event_id'] for signal in observed]
    attributed = _attributed_outcomes(conn, item_id, user) if rows else {}
    for row in rows:
        usage = json.loads(row['model_usage']) if row['model_usage'] is not None else None
        decision = json.loads(row['model_decision']) if row['model_decision'] is not None else None
        started, ended = row['started_at'], row['ended_at']
        duration = ended - started if started is not None and ended is not None and ended >= started else None
        advised = decision['advice'] if decision is not None else None
        choice = decision['choice'] if decision is not None else None
        current = {'class': cls, 'model': model_classes.model_for(conn, row['handle'], cls), 'effort': None}
        end_event = completed.get((row['request_id'], row['fence']))
        outcomes = attributed.get(row['run_id'], [])
        if end_event is not None:
            next_claim = bisect_right(claimed, end_event)
            end_index = bisect_right(observed_ids, claimed[next_claim]) if next_claim < len(claimed) else len(observed)
            outcomes.extend(observed[bisect_right(observed_ids, end_event):end_index])
        usage_source = ('executor completion report' if row['phase'] == 'completed' else 'executor stop report')
        runs.append({
            'request_id': row['request_id'], 'run_id': row['run_id'], 'fence': row['fence'],
            'external_run_id': row['external_run_id'], 'agent': row['handle'], 'phase': row['phase'],
            'claimed_at': row['claimed_at'], 'started_at': started, 'ended_at': ended,
            'current_advice': current, 'advice_source': 'current model_classes and item labels',
            'model_decision': decision,
            'comparison': {
                'original': _comparison(advised, usage, choice=choice, usage_source=usage_source),
                'current': _comparison(current, usage),
            },
            'reported_usage': usage, 'usage_source': usage_source if usage is not None else None,
            'duration_seconds': duration, 'duration_source': 'execution_runs timestamps' if duration is not None else None,
            'evidence': json.loads(row['evidence']),
            'evidence_source': 'executor completion report' if row['phase'] == 'completed' else None,
            'outcomes': sorted(outcomes, key=lambda outcome: outcome['event_id']),
        })
        reports.append(usage)
    return {
        'ref': ref, 'current_class': cls, 'runs': runs, 'totals': _totals(reports),
        'totals_source': 'visible executor reports; active time is cumulative across distinct runs',
    }


def latest_advice_evidence(conn, item_id: int, ref: str, actor_id: int) -> dict | None:
    row = conn.execute(
        "SELECT x.id, x.model_decision, x.model_usage, "
        "(SELECT COUNT(*) FROM execution_outcomes o WHERE o.run_id=x.id) AS attributed_outcomes "
        "FROM execution_runs x JOIN execution_requests r ON r.id=x.request_id "
        "WHERE r.item_id=? AND r.user_id=? AND x.phase='completed' ORDER BY x.id DESC LIMIT 1",
        (item_id, actor_id),
    ).fetchone()
    if row is None:
        return None
    decision = json.loads(row['model_decision']) if row['model_decision'] is not None else None
    usage = json.loads(row['model_usage']) if row['model_usage'] is not None else None
    advice = decision['advice'] if decision is not None else None
    choice = decision['choice'] if decision is not None else None
    return {
        'ref': ref, 'run_id': row['id'],
        'original_advice': advice,
        'reported_model': usage.get('model') if usage is not None else None,
        'reported_effort': usage.get('effort') if usage is not None else None,
        'comparison': _comparison(advice, usage, choice=choice, usage_source='executor completion report'),
        'human_attributed_outcomes': row['attributed_outcomes'],
    }
