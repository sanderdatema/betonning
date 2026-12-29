"""Model decisions, measured usage, and result attribution through the API."""
from betonning.repo import items, users
import test_execution
from test_execution import claim, context, path, start

configured = test_execution.configured
worker = test_execution.worker


def usage_path(work):
    return f"/api/v1/items/{work['ref']}/model-usage"


def complete(client, work, fence, usage=None):
    return client.post(path(work, 'complete'), headers=work['headers'], json={
        'fence': fence, 'evidence': [{'kind': 'test', 'reference': 'focused test'}], 'model_usage': usage,
    })


def set_mapping(client, auth, model):
    response = client.put('/api/v1/settings/model-classes', headers=auth,
                          json={'mapping': {'worker': {'routine': model}}})
    assert response.status_code == 200, response.text


def test_execution_preserves_advice_and_accepts_identical_retry(client, auth, conn, configured):
    work = configured
    set_mapping(client, auth, 'original-model')
    response = client.patch(f"/api/v1/items/{work['ref']}", headers=auth, json={'labels': ['routine']})
    assert response.status_code == 200, response.text
    original = context(client, work)
    choice = {'model': 'example-model', 'effort': 'low', 'advised_effort': 'medium',
              'deviation_reason': 'The executor profile required an available model.'}
    claimed = claim(client, work, model_choice=choice, model_advice_revision=original['model_advice_revision'])
    assert claimed.status_code == 200, claimed.text
    fence = claimed.json()['fence']
    set_mapping(client, auth, 'example-model')
    retry = claim(client, work, model_choice=choice, model_advice_revision=original['model_advice_revision'])
    assert retry.status_code == 200, retry.text
    assert retry.json()['run']['model_decision'] == claimed.json()['run']['model_decision']
    assert start(client, work, {'fence': fence}).status_code == 200
    report = {'model': 'example-model', 'effort': 'low', 'input_tokens': 0, 'output_tokens': 12, 'cost_usd': 0,
              'active_seconds': 0, 'tool_calls': 0, 'retries': 0, 'escalations': 0}
    assert complete(client, work, fence, report).status_code == 200
    assert complete(client, work, fence, report).status_code == 200
    assert complete(client, work, fence, {**report, 'output_tokens': 13}).status_code == 409
    response = client.get(usage_path(work), headers=auth)
    assert response.status_code == 200, response.text
    runs = response.json()['runs']
    assert len(runs) == 1
    run = runs[0]
    assert run['model_decision']['advice'] == {'class': 'routine', 'model': 'original-model', 'effort': None}
    assert run['model_decision']['recorded_at'] > 0
    assert run['model_decision']['choice'] == choice
    assert run['current_advice']['model'] == 'example-model'
    assert run['comparison']['original']['model_matches'] is False
    assert run['comparison']['original']['effort_matches'] is False
    assert run['comparison']['current']['model_matches'] is True
    assert run['reported_usage']['input_tokens'] == 0
    assert run['reported_usage']['cost_usd'] == 0
    assert run['duration_seconds'] is not None
    assert run['evidence'][0]['kind'] == 'test'
    assert response.json()['totals']['active_seconds'] == {'reported_value': 0, 'complete': True}


def test_stale_advice_token_does_not_create_run(client, auth, conn, configured):
    work = configured
    response = client.patch(f"/api/v1/items/{work['ref']}", headers=auth, json={'labels': ['routine']})
    assert response.status_code == 200, response.text
    old = context(client, work)
    set_mapping(client, auth, 'new-model')
    response = claim(client, work, model_advice_revision=old['model_advice_revision'])
    assert response.status_code == 409
    assert conn.execute('SELECT COUNT(*) FROM execution_runs').fetchone()[0] == 0


def test_missing_usage_and_historical_advice_remain_unknown(client, auth, conn, configured):
    work = configured
    fence = claim(client, work).json()['fence']
    assert start(client, work, {'fence': fence}).status_code == 200
    # This fixture has the shape left by the migration for an older run.
    conn.execute("INSERT INTO execution_runs(request_id,fence,owner,nonce_hash,phase,claimed_at,lease_until) "
                 "VALUES(?,2,'owner','hash','expired',1,2)", (work['id'],))
    response = client.get(usage_path(work), headers=auth)
    assert response.status_code == 200, response.text
    runs = response.json()['runs']
    assert len(runs) == 2
    assert all(run['reported_usage'] is None for run in runs)
    assert runs[1]['duration_seconds'] is None
    assert runs[1]['model_decision'] is None
    assert runs[1]['comparison']['original']['model_matches'] is None
    assert response.json()['totals']['input_tokens'] == {'reported_value': None, 'complete': False}


def test_delegation_totals_avoid_double_counting_nested_reports(client, auth, configured):
    work = configured
    fence = claim(client, work).json()['fence']
    assert start(client, work, {'fence': fence}).status_code == 200
    children = [
        {'id': 'slice', 'model': 'delegate-model', 'input_tokens': 100, 'output_tokens': 8,
         'tool_calls': 4, 'cost_usd': 0, 'usage_scope': 'inclusive'},
        {'id': 'nested', 'parent_id': 'slice', 'input_tokens': 40, 'output_tokens': 5, 'tool_calls': 1},
    ]
    report = {'usage_scope': 'self', 'input_tokens': 50, 'output_tokens': 12, 'active_seconds': 0,
              'tool_calls': 3, 'retries': 1, 'escalations': 1, 'delegated_runs': children}
    circular = {**report, 'delegated_runs': [{'id': 'a', 'parent_id': 'b', 'usage_scope': 'self'},
                                            {'id': 'b', 'parent_id': 'a', 'usage_scope': 'self'}]}
    assert complete(client, work, fence, circular).status_code == 422
    assert complete(client, work, fence, report).status_code == 200
    assert complete(client, work, fence, report).status_code == 200
    result = client.get(usage_path(work), headers=auth).json()
    assert len(result['runs']) == 1
    assert result['runs'][0]['reported_usage']['delegated_runs'][1]['parent_id'] == 'slice'
    totals = result['totals']
    assert totals['input_tokens'] == {'reported_value': 150, 'complete': True}
    assert totals['output_tokens'] == {'reported_value': 20, 'complete': True}
    assert totals['tool_calls'] == {'reported_value': 7, 'complete': True}
    assert totals['cost_usd'] == {'reported_value': 0, 'complete': False}
    assert totals['active_seconds'] == {'reported_value': 0, 'complete': False}
    assert totals['retries'] == {'reported_value': 1, 'complete': False}


def test_stopped_attempts_keep_reported_measurements(client, auth, configured):
    work = configured
    fence = claim(client, work).json()['fence']
    assert start(client, work, {'fence': fence}).status_code == 200
    body = {'fence': fence, 'model_usage': {'retries': 1, 'input_tokens': 5}}
    for _ in range(2):
        response = client.post(path(work, 'stop'), headers=work['headers'], json=body)
        assert response.status_code == 200, response.text
    result = client.get(usage_path(work), headers=auth).json()
    assert result['runs'][0]['phase'] == 'stopped'
    assert result['runs'][0]['usage_source'] == 'executor stop report'
    assert result['totals']['input_tokens'] == {'reported_value': 5, 'complete': True}


def test_outcomes_are_scoped_by_run_and_require_human_attribution(client, auth, conn, configured):
    work = configured
    item_path = f"/api/v1/items/{work['ref']}"
    fence = claim(client, work).json()['fence']
    assert start(client, work, {'fence': fence}).status_code == 200
    finished = complete(client, work, fence, {'model': 'example-model', 'input_tokens': 10})
    original_run = finished.json()['run']['id']
    assert client.patch(item_path, headers=auth, json={'state': 'done'}).status_code == 200
    assert client.patch(item_path, headers=auth, json={'state': 'todo'}).status_code == 200
    assert client.patch(item_path, headers=auth, json={
        'description_md': 'Clarified the expected output.', 'change_reason': 'Fixed the example.',
    }).status_code == 200

    before = client.get(usage_path(work), headers=auth).json()
    run = before['runs'][0]
    assert [(outcome['kind'], outcome['attribution']) for outcome in run['outcomes']] == [
        ('reopening', 'temporal_association'), ('content_revision', 'temporal_association'),
    ]
    correct = run['outcomes'][1]['event_id']
    outcome_path = usage_path(work) + f'/runs/{original_run}/outcomes/{correct}'
    body = {'kind': 'correction', 'rationale': 'The human corrected the example after checking the result.'}
    assert client.put(outcome_path, headers=work['agent_headers'], json=body).status_code == 403
    assert client.put(outcome_path, headers=auth, json=body).status_code == 200
    assert client.put(outcome_path, headers=auth, json=body).status_code == 200

    next_request = client.get('/api/v1/projects/SOS/executions', headers=auth).json()[0]
    assert next_request['id'] != work['id']
    next_work = {**work, 'id': next_request['id']}
    fence = claim(client, next_work).json()['fence']
    assert start(client, next_work, {'fence': fence}).status_code == 200
    assert complete(client, next_work, fence, {'input_tokens': 5}).status_code == 200
    # A later human observation can explicitly identify the first result.
    note = client.post(item_path + '/comments', headers=auth, json={'body_md': 'Verified regression in the first output.'})
    assert note.status_code == 201, note.text
    item_id = items.get_by_ref(conn, work['ref'])['id']
    regression = conn.execute(
        "SELECT id FROM events WHERE item_id=? AND type='comment.created' ORDER BY id DESC LIMIT 1", (item_id,),
    ).fetchone()['id']
    assert client.put(usage_path(work) + f'/runs/{original_run}/outcomes/{regression}', headers=auth, json={
        'kind': 'regression', 'rationale': 'The original output omitted an accepted case.',
    }).status_code == 200
    result = client.get(usage_path(work), headers=work['agent_headers']).json()
    first, second = result['runs']
    assert [(row['kind'], row['attribution']) for row in first['outcomes']] == [
        ('reopening', 'temporal_association'), ('correction', 'human_attributed'), ('regression', 'human_attributed'),
    ]
    assert second['outcomes'] == []
    assert result['totals']['input_tokens'] == {'reported_value': 15, 'complete': True}
    assert result['current_class'] == before['current_class']
    _, other_key = users.create(conn, handle='another-agent', display_name='Another agent', kind='agent')
    denied = client.get(usage_path(work), headers={'Authorization': f'Bearer {other_key}'}).json()
    assert denied['runs'] == []
    assert denied['totals']['input_tokens'] == {'reported_value': None, 'complete': False}
    work_context = client.get(item_path + '/work-context', headers=work['agent_headers'])
    assert work_context.status_code == 200, work_context.text
    assignment = work_context.json()['context']['assignment']
    assert assignment['model_advice_evidence']['run_id'] == second['run_id']
