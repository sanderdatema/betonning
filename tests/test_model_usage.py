"""Per-run reports distinguish missing values from measured zero."""
from test_execution import configured, claim, start, path, worker


def test_execution_report_and_retry(client, auth, conn, configured):
    work = configured
    fence = claim(client, work).json()['fence']
    assert start(client, work, {'fence': fence}).status_code == 200
    body = {'fence': fence, 'evidence': [{'kind': 'test', 'reference': 'focused test'}],
            'model_usage': {'model': 'example-model', 'effort': 'low',
                            'input_tokens': 0, 'output_tokens': 12, 'cost_usd': 0}}
    assert client.post(path(work, 'complete'), headers=work['headers'], json=body).status_code == 200
    assert client.post(path(work, 'complete'), headers=work['headers'], json=body).status_code == 200
    changed = {**body, 'model_usage': {**body['model_usage'], 'output_tokens': 13}}
    assert client.post(path(work, 'complete'), headers=work['headers'], json=changed).status_code == 409
    response = client.get(f"/api/v1/items/{work['ref']}/model-usage", headers=auth)
    assert response.status_code == 200, response.text
    runs = response.json()['runs']
    assert len(runs) == 1
    assert runs[0]['reported_usage']['input_tokens'] == 0
    assert runs[0]['reported_usage']['cost_usd'] == 0
    assert runs[0]['duration_seconds'] is not None
    assert runs[0]['evidence'][0]['kind'] == 'test'


def test_multiple_runs_and_unknown_values(client, auth, conn, configured):
    work = configured
    fence = claim(client, work).json()['fence']
    assert start(client, work, {'fence': fence}).status_code == 200
    # An additional historical attempt must be counted as its own run.
    conn.execute("INSERT INTO execution_runs(request_id,fence,owner,nonce_hash,phase,claimed_at,lease_until) "
                 "VALUES(?,2,'owner','hash','expired',1,2)", (work['id'],))
    response = client.get(f"/api/v1/items/{work['ref']}/model-usage", headers=auth)
    assert response.status_code == 200, response.text
    runs = response.json()['runs']
    assert len(runs) == 2
    assert all(run['reported_usage'] is None for run in runs)
    assert runs[1]['duration_seconds'] is None
