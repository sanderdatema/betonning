from betonning.repo import users


def test_coordination_advises_without_changing_workflow(client, auth, project):
    for title in ("Planning", "Active", "Completed", "Independent"):
        client.post('/api/v1/projects/SOS/items', headers=auth, json={'title': title}).raise_for_status()
    endpoint = '/api/v1/items/{}/coordination'
    for ref, data in [
        ('SOS-2', {'owner': 'worker', 'scope': 'API', 'files': ['src/api.py'], 'interface_version': 'v1', 'integration_status': 'working'}),
        ('SOS-3', {'files': ['src/api.py'], 'integration_status': 'integrated'}),
        ('SOS-4', {'files': ['src/other.py']}),
    ]:
        client.put(endpoint.format(ref), headers=auth, json=data).raise_for_status()
    client.patch('/api/v1/items/SOS-3', headers=auth, json={'state': 'done'}).raise_for_status()
    response = client.get(endpoint.format('SOS-1'), headers=auth,
                          params=[('files', 'src/api.py'), ('interface_version', 'v1')])
    response.raise_for_status()
    data = response.json()
    assert data['coordination'] is None
    assert [(r['ref'], r['closed'], r['files'], r['interface_match']) for r in data['overlaps']] == [
        ('SOS-2', False, ['src/api.py'], True), ('SOS-3', True, ['src/api.py'], False)]
    saved = client.put(endpoint.format('SOS-1'), headers=auth,
                       json={'files': ['src/other.py'], 'interface_version': 'v1'}).json()
    assert [r['ref'] for r in saved['overlaps']] == ['SOS-2', 'SOS-4']
    assert client.get('/api/v1/items/SOS-1', headers=auth).json()['assignee'] is None


def test_coordination_respects_project_scope_and_limits(client, auth, conn, project):
    client.post('/api/v1/projects/SOS/items', headers=auth, json={'title': 'Visible'}).raise_for_status()
    client.post('/api/v1/projects', headers=auth, json={'key': 'HID', 'name': 'Hidden'}).raise_for_status()
    client.post('/api/v1/projects/HID/items', headers=auth, json={'title': 'Hidden'}).raise_for_status()
    client.put('/api/v1/items/HID-1/coordination', headers=auth,
               json={'files': ['same.py']}).raise_for_status()
    actor, key = users.create(conn, handle='scoped', display_name='Scoped')
    users.admin_update(conn, actor['id'], {'api_key_projects': ['SOS'], 'api_key_scopes': ['read']})
    restricted = {'Authorization': f'Bearer {key}'}
    assert client.get('/api/v1/items/HID-1/coordination', headers=restricted).status_code == 403
    assert client.put('/api/v1/items/SOS-1/coordination', headers=restricted, json={}).status_code == 403
    result = client.get('/api/v1/items/SOS-1/coordination', headers=restricted,
                        params={'files': 'same.py'}).json()
    assert result['overlaps'] == []
    assert client.put('/api/v1/items/SOS-1/coordination', headers=auth,
                      json={'files': ['a'] * 101}).status_code == 422


def test_coordination_reports_interface_conflict_and_respects_lock(client, auth, conn, project):
    for title in ('Planning', 'Other'):
        client.post('/api/v1/projects/SOS/items', headers=auth, json={'title': title}).raise_for_status()
    endpoint = '/api/v1/items/{}/coordination'
    client.put(endpoint.format('SOS-2'), headers=auth,
               json={'files': ['api.py'], 'interface_version': 'v2',
                     'owner': 'worker', 'integration_status': 'integrated'}).raise_for_status()
    result = client.get(endpoint.format('SOS-1'), headers=auth,
                        params={'files': 'api.py', 'interface_version': 'v1'}).json()
    overlap = result['overlaps'][0]
    assert (overlap['interface_mismatch'], overlap['interface_version'], overlap['owner'],
            overlap['integration_status']) == (True, 'v2', 'worker', 'integrated')
    assert result['overlaps_truncated'] is False
    actor, key = users.create(conn, handle='worker', display_name='Worker', kind='agent')
    client.post('/api/v1/items/SOS-1/lock', headers=auth).raise_for_status()
    denied = client.put(endpoint.format('SOS-1'), headers={'Authorization': f'Bearer {key}'},
                        json={'files': ['api.py']})
    assert denied.status_code == 409
    assert client.get(endpoint.format('SOS-1'), headers=auth).json()['coordination'] is None
