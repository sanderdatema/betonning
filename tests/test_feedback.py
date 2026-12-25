from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from betonning.repo import users


@pytest.fixture
def feedback(client, auth, conn, project, monkeypatch):
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", project)
    actor, key = users.create(conn, handle="reporter", display_name="Reporter")
    return actor, {"Authorization": f"Bearer {key}"}


def report(**changes):
    return {"category": "usability", "title": "Missing filter in task queue",
            "description": "There is no way to narrow the queue to one label.",
            "session_id": str(uuid4()), **changes}


def submit(client, headers, body):
    return client.post("/api/v1/feedback", headers=headers, json=body)


def test_atomic_reports_and_quiet_retries(client, feedback, auth):
    _, headers = feedback
    body = report()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: submit(client, headers, body).json(), range(2)))
    assert {r["status"] for r in results} == {"created", "already_reported"}
    assert submit(client, headers, report(title="Missing FILTER in task queue!")).json() == {
        "ref": "SOS-1", "reports": 2, "status": "matched",
    }
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["state"] == "backlog" and not item["assignee"] and not item["comments"]
    assert set(item["labels"]) == {"agent-feedback", "usability"}
    assert not item["has_plan"]
    assert len(client.get("/api/v1/projects/SOS/items", headers=auth).json()) == 1


def test_feedback_scope_and_validation(client, feedback, conn, auth):
    actor, headers = feedback
    users.admin_update(conn, actor["id"], {"api_key_projects": ["DEMO"], "api_key_scopes": ["write"]})
    assert submit(client, headers, report()).json() == {"status": "received"}
    assert submit(client, headers, report()).json() == {"status": "received"}
    assert client.get("/api/v1/items/SOS-1", headers=headers).status_code == 403
    assert submit(client, headers, report(source_project="SOS")).status_code == 403
    for private in ["token=example-private", "private@example.org", "https://example.org/private"]:
        r = submit(client, headers, report(description=private))
        assert r.status_code == 422 and private not in r.text
    assert submit(client, headers, report(project="DEMO")).status_code == 422
    users.admin_update(conn, actor["id"], {"api_key_scopes": ["read"]})
    assert submit(client, headers, report()).status_code == 403
    assert submit(client, auth, report()).status_code == 403


def test_feedback_existing_ticket_and_disabled_destination(client, feedback, auth, monkeypatch):
    _, headers = feedback
    client.post("/api/v1/projects/SOS/items", headers=auth,
                json={"title": report()["title"], "state": "done"}).raise_for_status()
    assert submit(client, headers, report()).json()["status"] == "matched"
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["state"] == "done" and not item["labels"]
    for target in ["", "UNKNOWN"]:
        monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", target)
        assert submit(client, headers, report()).json() == {"status": "disabled"}
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", "SOS")
    client.delete("/api/v1/projects/SOS", headers=auth).raise_for_status()
    assert submit(client, headers, report()).json() == {"status": "disabled"}
