"""Browser-CSRF en expliciete agentrechten (BETON-505)."""
import asyncio

import httpx
import pytest

from betonning import mcp_server


def test_browser_session_csrf_logout(client, auth):
    result = client.post('/api/v1/session', headers=auth)
    assert result.status_code == 200
    assert 'HttpOnly' in result.headers['set-cookie']
    assert 'api_key' not in result.json()
    csrf = result.json()['csrf_token']
    assert client.get('/api/v1/me').status_code == 200
    assert client.post('/api/v1/projects', json={'key':'NO','name':'No'}).status_code == 403
    headers = {'X-CSRF-Token':csrf, 'Origin':'https://evil.example'}
    assert client.post('/api/v1/projects', headers=headers, json={'key':'NO','name':'No'}).status_code == 403
    headers = {'X-CSRF-Token':csrf, 'Origin':'http://testserver'}
    assert client.post('/api/v1/projects', headers=headers, json={'key':'YES','name':'Yes'}).status_code == 201
    assert client.post('/api/v1/logout', headers=headers).status_code == 200
    assert client.get('/api/v1/me').status_code == 401


def test_browser_session_revocation(client, auth):
    assert client.post('/api/v1/session', headers=auth).status_code == 200
    assert client.post('/api/v1/users/person/api-key/rotate', headers=auth).status_code == 200
    assert client.get('/api/v1/me').status_code == 401


def test_scoped_key_and_expiry(client, auth, project):
    client.post('/api/v1/projects', headers=auth, json={'key':'OTHER','name':'Other'})
    own = client.post('/api/v1/projects/SOS/items', headers=auth, json={'title':'Allowed'}).json()['ref']
    other = client.post('/api/v1/projects/OTHER/items', headers=auth, json={'title':'Secret'}).json()['ref']
    agent = client.post('/api/v1/users', headers=auth, json={'handle':'limited','display_name':'Limited'}).json()
    headers = {'Authorization':f"Bearer {agent['api_key']}"}
    policy = {'api_key_scopes':['read'], 'api_key_projects':['SOS']}
    assert client.patch('/api/v1/users/limited', headers=auth, json=policy).status_code == 200
    assert client.get('/api/v1/items/'+own, headers=headers).status_code == 200
    assert client.get('/api/v1/items/'+other, headers=headers).status_code == 403
    assert [p['key'] for p in client.get('/api/v1/projects', headers=headers).json()] == ['SOS']
    assert client.get('/api/v1/search?q=Secret', headers=headers).status_code == 403
    assert client.post('/api/v1/projects/SOS/items', headers=headers, json={'title':'No'}).status_code == 403
    assert client.patch('/api/v1/users/limited', headers=headers, json={'api_key_scopes':None}).status_code == 403
    assert client.patch('/api/v1/users/limited', headers=auth,
                        json={'api_key_expires_at':'2000-01-01T00:00:00Z'}).status_code == 200
    assert client.get('/api/v1/me', headers=headers).status_code == 401


def test_browser_ttl_and_no_agent_login(client, auth, monkeypatch):
    result = client.post('/api/v1/session', headers=auth)
    from betonning.repo import browser_sessions
    monkeypatch.setattr(browser_sessions.time, 'time', lambda: result.json()['expires_at'] + 1)
    assert client.get('/api/v1/me').status_code == 401
    agent = client.post('/api/v1/users', headers=auth, json={'handle':'agent','display_name':'Agent'}).json()
    assert client.post('/api/v1/session', headers={'Authorization':f"Bearer {agent['api_key']}"}).status_code == 403


def test_media_respects_project_scope_and_invalid_tokens(client, auth, project):
    client.post('/api/v1/projects/SOS/items',headers=auth,json={'title':'Own'}).json()
    client.post('/api/v1/projects',headers=auth,json={'key':'OTHER','name':'Other'})
    other = client.post('/api/v1/projects/OTHER/items',headers=auth,json={'title':'Other'}).json()
    attachment = client.post(f"/api/v1/items/{other['ref']}/attachments",headers=auth,
                             files={'file':('test.txt',b'other secret','text/plain')}).json()
    agent = client.post('/api/v1/users',headers=auth,json={'handle':'media-agent','display_name':'Media'}).json()
    client.patch('/api/v1/users/media-agent',headers=auth,json={'api_key_scopes':['read'],'api_key_projects':['SOS']})
    headers={'Authorization':f"Bearer {agent['api_key']}"}
    assert client.get(attachment['url'],headers=headers).status_code == 403
    from betonning.security import verify_media_token
    assert verify_media_token('é.fake') is None


def test_scoped_agent_cannot_move_or_link_to_another_project(client, auth, project):
    client.post('/api/v1/projects',headers=auth,json={'key':'OTHER','name':'Other'})
    own = client.post('/api/v1/projects/SOS/items',headers=auth,json={'title':'Own'}).json()['ref']
    other = client.post('/api/v1/projects/OTHER/items',headers=auth,json={'title':'Secret'}).json()['ref']
    agent = client.post('/api/v1/users',headers=auth,json={'handle':'writer','display_name':'Writer'}).json()
    client.patch('/api/v1/users/writer',headers=auth,json={'api_key_projects':['SOS']})
    headers={'Authorization':f"Bearer {agent['api_key']}"}
    assert client.post('/api/v1/items/'+own+'/move',headers=headers,json={'project':'OTHER'}).status_code == 403
    assert client.post('/api/v1/items/'+own+'/relations',headers=headers,json={'type':'relates_to','target':other}).status_code == 403
    client.post('/api/v1/items/'+own+'/relations',headers=auth,json={'type':'relates_to','target':other})
    data=client.get('/api/v1/items/'+own,headers=headers).json()
    assert not any(data['relations_detail'].values())
    advice = {'type': 'prefer_after', 'target': other, 'reason': 'Shared component'}
    url = '/api/v1/items/' + own
    assert client.post(url + '/relations', headers=headers, json=advice).status_code == 403
    assert client.post(url + '/relations', headers=auth, json=advice).status_code == 201
    assert not any(client.get(url, headers=headers).json()['relations_detail'].values())


def test_scoped_ticket_reads_hide_cross_project_refs(client, auth, project, monkeypatch):
    assert client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).status_code == 201
    person = client.post("/api/v1/users", headers=auth, json={"handle": "worker", "display_name": "Worker"})
    assert person.status_code == 201
    scoped = {"Authorization": f"Bearer {person.json()['api_key']}"}
    policy = {"api_key_projects": [project], "api_key_scopes": ["read", "write"]}
    assert client.patch("/api/v1/users/worker", headers=auth, json=policy).status_code == 200

    def create(key, title, **fields):
        response = client.post(f"/api/v1/projects/{key}/items", headers=auth, json={"title": title, **fields})
        assert response.status_code == 201
        return response.json()["ref"]

    parent = create(project, "Restricted parent")
    visible = create(project, "Visible task", parent=parent, assignee="worker")
    move = client.post(f"/api/v1/items/{parent}/move", headers=auth, json={"project": "OTHER"})
    hidden_parent = move.json()["ref"]
    child = create(project, "Restricted child", parent=visible, assignee="worker")
    move = client.post(f"/api/v1/items/{child}/move", headers=auth, json={"project": "OTHER"})
    hidden_child = move.json()["ref"]
    assert client.post(f"/api/v1/items/{visible}/relations", headers=auth,
                       json={"type": "blocked_by", "target": hidden_parent}).status_code == 201

    for route in (f"/api/v1/projects/{project}/items", f"/api/v1/items/{visible}", "/api/v1/me/issues"):
        result = client.get(route, headers=scoped)
        assert result.status_code == 200, result.text
        assert hidden_parent not in result.text and hidden_child not in result.text
        assert "Restricted parent" not in result.text and "Restricted child" not in result.text
        row = result.json()[0] if isinstance(result.json(), list) else result.json()
        assert row["ref"] == visible and row["parent"] is None
        assert row["work_signals"]["restricted_blocker"]
    restored = client.post(f"/api/v1/items/{visible}/restore", headers=scoped)
    assert restored.status_code == 200 and restored.json()["parent"] is None
    assert hidden_parent not in restored.text
    assert client.get("/api/v1/ref-candidates?q=OTHER", headers=scoped).status_code == 403
    for route in (f"/api/v1/projects/{project}/activity", f"/api/v1/items/{visible}/activity"):
        activity = client.get(route, headers=scoped)
        assert activity.status_code == 200 and hidden_parent not in activity.text
    local = create(project, "Local connection")
    relation = client.post(f"/api/v1/items/{visible}/relations", headers=scoped,
                           json={"type": "relates_to", "target": local})
    assert relation.status_code == 201 and relation.json()["relates_to"] == [local]
    assert hidden_parent not in relation.text
    detail = client.get(f"/api/v1/items/{visible}", headers=auth).json()
    assert detail["parent"] == hidden_parent and detail["children"] == [hidden_child]

    monkeypatch.setattr(mcp_server, "_resolve_key", lambda ctx: None)
    monkeypatch.setattr(mcp_server, "_client", lambda key: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app), base_url="http://test", headers=scoped,
    ))

    async def verify_mcp():
        assert [row["key"] for row in await mcp_server.list_projects()] == [project]
        assert {row["ref"] for row in await mcp_server.list_items(project)} == {visible, local}
        assert [row["ref"] for row in await mcp_server.get_my_issues()] == [visible]
        assert (await mcp_server.get_item(visible))["work_signals"]["restricted_blocker"]
        with pytest.raises(RuntimeError, match="403"):
            await mcp_server.get_item(hidden_parent)

    asyncio.run(verify_mcp())


def test_browser_session_blijft_dertig_dagen_geldig(client, auth, monkeypatch):
    from betonning.repo import browser_sessions
    now = browser_sessions.time.time()
    result = client.post('/api/v1/session', headers=auth)
    assert result.status_code == 200
    assert result.json()['expires_at'] == pytest.approx(now + 30 * 86400, abs=5)
    assert 'Max-Age=2592000' in result.headers['set-cookie']
    for elapsed in (3601, 7 * 86400, 29 * 86400):
        monkeypatch.setattr(browser_sessions.time, 'time', lambda: now + elapsed)
        assert client.get('/api/v1/session').status_code == 200
        assert client.get('/api/v1/me').status_code == 200
    monkeypatch.setattr(browser_sessions.time, 'time', lambda: now + 30 * 86400 + 5)
    assert client.get('/api/v1/me').status_code == 401
