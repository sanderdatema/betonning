"""Review kan niet via REST of restore worden omzeild."""
import pytest

from betonning.outbound import outbound
from betonning.repo import llm_usage

pytestmark = pytest.mark.usefixtures("memory_bank")


def test_global_agent_proposal_and_human_review(client, auth):
    agent = client.post('/api/v1/users', headers=auth, json={'handle':'writer','display_name':'Writer'}).json()
    headers = {'Authorization':f"Bearer {agent['api_key']}"}
    proposal = client.post('/api/v1/wiki', headers=headers,
                          json={'slug':'policy','title':'Policy','body_md':'Nieuwe regel'}).json()
    assert proposal['status'] == 'pending'
    assert client.get('/api/v1/wiki/policy', headers=auth).status_code == 404
    url = f"/api/v1/wiki-proposals/{proposal['proposal_id']}/review"
    assert client.post(url, headers=headers, json={'approve':True}).status_code == 403
    assert client.post(url, headers=auth, json={'approve':True}).status_code == 200
    page = client.get('/api/v1/wiki/policy', headers=auth).json()
    assert page['protected'] and page['body_md'] == 'Nieuwe regel'
    revisions = client.get('/api/v1/wiki/policy/revisions', headers=auth).json()
    client.patch('/api/v1/wiki/policy', headers=auth, json={'body_md':'Menselijke wijziging'})
    restored = client.post(f"/api/v1/wiki/policy/revisions/{revisions[0]['id']}/restore", headers=headers).json()
    assert restored['status'] == 'pending'
    assert client.get('/api/v1/wiki/policy', headers=auth).json()['body_md'] == 'Menselijke wijziging'
    # Een verouderd voorstel kan niet stilzwijgend nieuwere kennis overschrijven.
    client.patch('/api/v1/wiki/policy', headers=auth, json={'body_md':'Nog nieuwer'})
    assert client.post(f"/api/v1/wiki-proposals/{restored['proposal_id']}/review", headers=auth, json={'approve':True}).status_code == 409


def test_project_agent_edit_requires_review_for_protected_knowledge(client, auth, project):
    agent = client.post('/api/v1/users', headers=auth, json={'handle':'writer','display_name':'Writer'}).json()
    headers = {'Authorization':f"Bearer {agent['api_key']}"}
    path = f'/api/v1/projects/{project}/wiki'
    page = {'slug':'important','title':'Important','body_md':'Oud'}
    assert client.post(path, headers=auth, json=page).status_code == 201
    assert client.put('/api/v1/wiki-protection', headers=auth,
                      json={'project':project,'slug':'important','protected':True}).status_code == 200
    proposal = client.patch(f'{path}/important', headers=headers, json={'body_md':'Nieuw'}).json()
    assert proposal['status'] == 'pending'
    assert client.get(f'{path}/important', headers=auth).json()['body_md'] == 'Oud'
    assert client.get(f'/api/v1/wiki-proposals?project={project}', headers=auth).json()[0]['body_md'] == 'Nieuw'


def test_durable_budget(conn):
    assert llm_usage.claim(conn, 'test', 1)
    assert not llm_usage.claim(conn, 'test', 1)


def test_agent_can_still_edit_unprotected_project_knowledge(client, auth, project):
    agent=client.post('/api/v1/users',headers=auth,json={'handle':'knowledge','display_name':'Knowledge'}).json()
    headers={'Authorization':f"Bearer {agent['api_key']}"}
    result=client.post('/api/v1/projects/SOS/wiki',headers=headers,json={'slug':'lesson','title':'Les','body_md':'Projectles'})
    assert result.status_code == 201
    assert result.json()['source_kind'] == 'agent'
    context=client.get('/api/v1/projects/SOS/wiki/context',headers=headers).text
    assert '<agent-kennis>' in context
    assert outbound("wiki.source_metadata", kind="agent", author=result.json()["source_author_id"],
                    status=outbound("wiki.ordinary_source"), scope=project,
                    updated_at=result.json()["updated_at"]) in context
    assert client.patch('/api/v1/projects/SOS/wiki/lesson',headers=headers,json={'body_md':'Bijgewerkt'}).status_code == 200
