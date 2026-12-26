from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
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


def test_duplicate_feedback_saves_new_evidence_once_and_respects_closed_items(client, feedback, auth):
    _, headers = feedback
    submit(client, headers, report()).raise_for_status()
    note = "The same filter is missing when viewing the queue on a narrow screen."
    assert submit(client, headers, report(additional_evidence=note)).status_code == 422
    body = report(existing_ref="SOS-1", additional_evidence=note)
    assert submit(client, headers, body).json()["evidence_saved"] is True
    assert submit(client, headers, body).json()["evidence_saved"] is False
    assert submit(client, headers, {**body, "session_id": str(uuid4())}).json()["evidence_saved"] is False
    client.patch("/api/v1/items/SOS-1", headers=auth, json={"state": "done"}).raise_for_status()
    closed = submit(client, headers, report(
        existing_ref="SOS-1", additional_evidence="The same filter is also missing on a tablet.",
    )).json()
    assert closed["status"] == "matched" and closed["evidence_saved"] is False
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["state"] == "done"
    assert item["feedback"]["reports"] == 4
    assert [comment["body_md"] for comment in item["comments"]] == [note]


def test_source_refs_require_consent_and_current_read_access(client, feedback, conn, auth):
    actor, headers = feedback
    title = "Synthetic source ticket"
    client.post("/api/v1/projects", headers=auth,
                json={"key": "DEMO", "name": "Fixture"}).raise_for_status()
    client.post("/api/v1/projects/DEMO/items", headers=auth,
                json={"title": title}).raise_for_status()
    body = report(source_refs=["demo-1", "DEMO-1"])
    assert submit(client, headers, body).status_code == 422
    approved = {**body, "source_refs_consent": True}
    invalid = {**approved, "source_refs": ["DEMO-1", "DEMO-99"]}
    assert submit(client, headers, invalid).status_code == 403
    assert client.get("/api/v1/feedback", headers=auth).json()["items"] == []

    assert submit(client, headers, approved).json()["status"] == "created"
    assert submit(client, headers, approved).json()["status"] == "already_reported"
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["feedback"]["source_refs"] == ["DEMO-1"]
    assert item["feedback"]["reports"] == 1
    assert "DEMO-1" not in item["description_md"] and title not in item["description_md"]
    assert not item["relations"]["relates_to"]

    users.admin_update(conn, actor["id"], {"api_key_projects": ["SOS"]})
    restricted = client.get("/api/v1/items/SOS-1", headers=headers).json()
    assert "source_refs" not in restricted["feedback"]
    assert submit(client, headers, approved).status_code == 403


def test_triage_requires_decision_and_rechecks_candidates(client, feedback, auth):
    _, headers = feedback
    assert submit(client, headers, report()).json()["status"] == "created"
    near = report(title="Missing label filter in task queue")
    response = submit(client, headers, near).json()
    assert response["status"] == "possible_duplicate"
    assert [row["ref"] for row in response["candidates"]] == ["SOS-1"]
    assert submit(client, headers, {**near, "existing_ref": "SOS-99"}).status_code == 409
    confirmed = {**near, "existing_ref": "SOS-1"}
    assert submit(client, headers, confirmed).json()["reports"] == 2
    assert submit(client, headers, near).json()["status"] == "already_reported"
    other = report(title="Missing status filter in task queue", distinct_reason="This concerns states instead of labels.")
    assert submit(client, headers, other).json()["ref"] == "SOS-2"
    assert submit(client, headers, other).json()["reports"] == 1
    assert len(client.get("/api/v1/projects/SOS/items", headers=auth).json()) == 2


def test_triage_ignores_feedback_until_release(client, feedback, conn, auth):
    from betonning import triage_worker
    from betonning.repo import items, projects
    actor, headers = feedback
    submit(client, headers, report()).raise_for_status()
    item = items.get_by_ref(conn, "SOS-1")
    projects.set_triage_enabled(conn, item["project_id"], True)
    conn.execute("UPDATE items SET updated_at='2001-01-01' WHERE id=?", (item["id"],))
    assert item["id"] not in triage_worker.find_untriaged(conn, debounce_seconds=0, limit=10)
    triage_worker.triage_once(conn, item["id"], None, None, triage_user_id=actor["id"])
    client.patch("/api/v1/items/SOS-1", headers=auth, json={"state": "todo"}).raise_for_status()
    conn.execute("UPDATE items SET updated_at='2001-01-01' WHERE id=?", (item["id"],))
    assert item["id"] in triage_worker.find_untriaged(conn, debounce_seconds=0, limit=10)


@pytest.fixture
def backlog_feedback(client, feedback, conn):
    from betonning.repo import items, projects

    _, headers = feedback
    assert submit(client, headers, report()).status_code == 200
    item = items.get_by_ref(conn, "SOS-1")
    projects.set_triage_enabled(conn, item["project_id"], True)
    triage, _ = users.create(conn, handle="triage", display_name="Triage")
    conn.execute("UPDATE items SET updated_at='2001-01-01' WHERE id=?", (item["id"],))
    return item, triage["id"]


def _feedback_comment(client, conn, auth, body):
    response = client.post("/api/v1/items/SOS-1/comments", headers=auth, json={"body_md": body})
    response.raise_for_status()
    comment_id = response.json()["id"]
    conn.execute("UPDATE comments SET created_at='2001-01-01' WHERE id=?", (comment_id,))
    return comment_id


def test_backlog_feedback_answers_human_request_once(client, feedback, backlog_feedback, conn, db_path, auth):
    from betonning import triage_worker

    _, triage_id = backlog_feedback
    _, reporter_headers = feedback
    _feedback_comment(client, conn, auth, "I also saw this issue.")
    _feedback_comment(client, conn, auth, "Should we ask @triage-bot?")
    _feedback_comment(client, conn, reporter_headers, "@triage Can we filter by label?")
    request_id = _feedback_comment(client, conn, auth, "@TRIAGE Can we filter by label?")
    calls = []

    class Model:
        def complete(self, messages):
            calls.append(messages)
            return json.dumps({"action": "answer", "comment": "The report says that filter is missing."})

    for _ in range(2):
        triage_worker._run_batch(db_path, Model(), None, triage_id, 0, 10)

    assert len(calls) == 1
    assert "productfeedback" in calls[0][0]["content"]
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["state"] == "backlog" and not item["assignee"]
    assert set(item["labels"]) == {"agent-feedback", "usability"}
    replies = [row for row in item["comments"] if row["author"] == "triage"]
    assert [(row["kind"], row["body_md"]) for row in replies] == [
        ("comment", "The report says that filter is missing.")
    ]
    assert conn.execute("SELECT evaluated_at FROM comments WHERE id=?", (request_id,)).fetchone()[0]
    assert conn.execute("SELECT count(*) FROM execution_requests").fetchone()[0] == 0


def test_backlog_feedback_concurrent_evaluations_publish_once(
    client, backlog_feedback, conn, db_path, auth,
):
    from contextlib import closing

    from betonning import db, triage_worker
    from betonning.repo import comments

    item, triage_id = backlog_feedback
    request_id = _feedback_comment(client, conn, auth, "@triage What is missing?")
    concurrent_calls = Barrier(2, timeout=5)

    class Model:
        def complete(self, messages):
            concurrent_calls.wait()
            return json.dumps({"action": "answer", "comment": "The label filter."})

    def evaluate(_):
        with closing(db.connect(db_path)) as worker_conn:
            triage_worker.evaluate_comment_once(worker_conn, request_id, Model(), triage_user_id=triage_id)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(evaluate, range(2)))
    replies = [row for row in comments.list_for_item(conn, item["id"]) if row["author_id"] == triage_id]
    assert len(replies) == 1


def test_backlog_feedback_retries_a_rolled_back_reply(
    client, backlog_feedback, conn, db_path, auth, monkeypatch,
):
    from betonning import triage_worker, webhooks
    from betonning.repo import comments

    item, triage_id = backlog_feedback
    request_id = _feedback_comment(client, conn, auth, "@triage What is missing?")

    class Model:
        def complete(self, messages):
            return json.dumps({"action": "answer", "comment": "The label filter."})

    def fail_fanout(*args, **kwargs):
        raise RuntimeError("Simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(webhooks, "fanout", fail_fanout)
        triage_worker._run_batch(db_path, Model(), None, triage_id, 0, 10)
    assert comments.get(conn, request_id)["evaluated_at"] is None
    assert comments.get(conn, request_id)["eval_attempts"] == 1
    assert len(comments.list_for_item(conn, item["id"])) == 1

    triage_worker._run_batch(db_path, Model(), None, triage_id, 0, 10)
    assert comments.get(conn, request_id)["evaluated_at"] is not None
    replies = [row for row in comments.list_for_item(conn, item["id"]) if row["author_id"] == triage_id]
    assert len(replies) == 1


@pytest.mark.parametrize("action", ["assign_claude", "clarify"])
def test_backlog_feedback_discards_other_actions(client, backlog_feedback, conn, db_path, auth, action):
    from betonning import triage_worker

    _, triage_id = backlog_feedback
    _feedback_comment(client, conn, auth, "@triage What is missing?")

    class Model:
        def complete(self, messages):
            return json.dumps({"action": action, "comment": "Fixture response."})

    triage_worker._run_batch(db_path, Model(), None, triage_id, 0, 10)
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["state"] == "backlog" and not item["assignee"]
    assert [row["author"] for row in item["comments"]] == ["person"]


@pytest.mark.parametrize("guard", [
    "lock", "open_question", "opt_out", "project_archive", "permission", "state",
])
def test_backlog_feedback_rechecks_before_posting(
    client, backlog_feedback, conn, db_path, auth, guard,
):
    from betonning import triage_worker
    from betonning.repo import comments, items, projects, states

    item, triage_id = backlog_feedback
    comment_id = _feedback_comment(client, conn, auth, "@triage Can we filter by label?")
    person = users.get_by_handle(conn, "person")
    calls = []

    class Model:
        def complete(self, messages):
            calls.append(messages)
            if guard == "lock":
                items.lock(conn, item["id"])
            elif guard == "open_question":
                comments.create(conn, item_id=item["id"], author_id=person["id"],
                                kind="question", body_md="What worked before?")
            elif guard == "opt_out":
                projects.set_triage_enabled(conn, item["project_id"], False)
            elif guard == "project_archive":
                projects.archive(conn, item["project_id"])
            elif guard == "state":
                todo = states.get_by_name(conn, item["project_id"], "todo")
                items.update(conn, item["id"], {"state_id": todo["id"]})
            else:
                users.admin_update(conn, person["id"], {"api_key_projects": ["DEMO"]})
            return json.dumps({"action": "answer", "comment": "Fixture response."})

    triage_worker._run_batch(db_path, Model(), None, triage_id, 0, 10)
    assert len(calls) == 1
    assert not any(row["author_id"] == triage_id for row in comments.list_for_item(conn, item["id"]))
    if guard != "open_question":
        assert comments.get(conn, comment_id)["evaluated_at"] is None


def test_reports_count_unique_agents_and_projects_without_names(client, feedback, conn, auth):
    _, headers = feedback
    _, key = users.create(conn, handle="second", display_name="Second")
    client.post("/api/v1/projects", headers=auth, json={"key": "DEMO", "name": "Fixture"}).raise_for_status()
    submit(client, headers, report(source_project="SOS")).raise_for_status()
    submit(client, {"Authorization": f"Bearer {key}"}, report(source_project="DEMO")).raise_for_status()
    data = client.get("/api/v1/items/SOS-1", headers=auth).json()["feedback"]
    assert data["reports"] == data["agents"] == data["projects"] == 2
    assert data["first_at"] <= data["last_at"]
    assert set(data) == {"reports", "agents", "projects", "first_at", "last_at"}


def test_ambiguous_title_or_identical_description_needs_review(client, feedback, auth):
    _, headers = feedback
    client.post("/api/v1/projects/SOS/items", headers=auth,
                json={"title": report()["title"], "description_md": "A different observation."}).raise_for_status()
    assert submit(client, headers, report()).json()["status"] == "possible_duplicate"
    assert submit(client, headers, report(distinct_reason="Missing label filter, not project filter.")).json()["status"] == "created"
    assert submit(client, headers, report(title="Selection controls absent")).json()["status"] == "possible_duplicate"


def test_feedback_list_and_explicit_paraphrase(client, feedback, auth, conn, project):
    _, headers = feedback
    submit(client, headers, report()).raise_for_status()
    url = "/api/v1/feedback"
    for title, labels in [("Another task", []), ("Unreadable status text", ["agent-feedback"])]:
        client.post(f"/api/v1/projects/{project}/items", headers=auth, json={
            "title": title, "labels": labels, "state": "done",
        }).raise_for_status()
    first = client.get(url, params={"limit": 1}, headers=headers).json()
    assert first["next_offset"] == 1
    assert first["items"] == [{"ref": "SOS-3", "title": "Unreadable status text", "state": "done", "reports": 0}]
    second = client.get(url, params={"offset": first["next_offset"]}, headers=headers).json()
    assert second["next_offset"] is None and [i["ref"] for i in second["items"]] == ["SOS-1"]
    paraphrase = report(title="Insufficient contrast", description="The state caption is pale on white.",
                        existing_ref="SOS-3")
    for invalid in ("SOS-2", "OTHER-3"):
        assert submit(client, headers, {**paraphrase, "existing_ref": invalid}).status_code == 409
    assert submit(client, headers, paraphrase).json() == {"status": "matched", "ref": "SOS-3", "reports": 1}
    assert submit(client, headers, paraphrase).json()["status"] == "already_reported"
    assert submit(client, headers, {**paraphrase, "existing_ref": "SOS-1"}).status_code == 409
    updated = client.get(url, headers=headers).json()["items"][0]
    assert updated["reports"] == 1 and updated["state"] == "done"
    client.delete("/api/v1/items/SOS-3", headers=auth).raise_for_status()
    assert submit(client, headers, paraphrase).status_code == 409
    assert len(client.get(url, headers=headers).json()["items"]) == 1


def test_feedback_list_scoped_access(client, feedback, conn, monkeypatch):
    agent, headers = feedback
    submit(client, headers, report()).raise_for_status()
    url = "/api/v1/feedback"
    assert client.get(url).status_code == 401
    users.admin_update(conn, agent["id"], {"api_key_projects": ["DEMO"]})
    assert client.get(url, headers=headers).status_code == 403
    assert submit(client, headers, report(existing_ref="SOS-1")).status_code == 409
    assert submit(client, headers, report()).json() == {"status": "received"}
    users.admin_update(conn, agent["id"], {"api_key_projects": ["SOS"], "api_key_scopes": ["read"]})
    assert client.get(url, headers=headers).json()["items"][0]["reports"] == 2
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", "")
    assert client.get(url, headers=headers).json() == {"status": "disabled", "items": []}


def test_findings_group_explicit_causes_and_count_impact(client, feedback, conn, auth):
    _, headers = feedback
    _, second_key = users.create(conn, handle="second", display_name="Second")
    client.post("/api/v1/projects", headers=auth, json={"key": "DEMO", "name": "Fixture"}).raise_for_status()
    initial = report(source_project="SOS")
    assert submit(client, headers, initial).json()["status"] == "created"
    assert submit(client, headers, initial).json()["status"] == "already_reported"
    submit(client, headers, report(
        title="The task picker omits archived labels",
        description="Archived labels disappear before the filter is populated.",
        source_project="SOS",
    )).raise_for_status()
    submit(client, {"Authorization": f"Bearer {second_key}"}, report(
        title="Facet data missing after refresh",
        description="The picker has an empty list after refreshing a filtered view.",
        source_project="DEMO",
    )).raise_for_status()
    submit(client, headers, report(
        title="Status events arrive late",
        description="The last update becomes visible after reopening the activity feed.",
    )).raise_for_status()
    for ref, target, kind in (("SOS-2", "SOS-1", "duplicate_of"), ("SOS-3", "SOS-2", "duplicate_of"),
                              ("SOS-4", "SOS-1", "relates_to")):
        client.post(f"/api/v1/items/{ref}/relations", headers=auth,
                    json={"target": target, "type": kind}).raise_for_status()

    url = "/api/v1/feedback/findings"
    first = client.get(url, headers=headers, params={"limit": 1}).json()
    assert first["next_offset"] == 1
    assert [group["cause_ref"] for group in first["groups"]] == ["SOS-4"]
    result = client.get(url, headers=headers, params={"offset": 1}).json()
    assert result["status"] == "ok" and result["next_offset"] is None
    group, = result["groups"]
    assert group["cause_ref"] == "SOS-1"
    assert [(row["ref"], row["reports"], row["review"]) for row in group["findings"]] == [
        ("SOS-1", 1, None), ("SOS-2", 1, None), ("SOS-3", 1, None),
    ]
    assert {key: group["impact"][key] for key in ("reports", "agents", "projects")} == {
        "reports": 3, "agents": 2, "projects": 2,
    }
    assert group["impact"]["first_at"] <= group["impact"]["last_at"]
    assert all(row["state"] == "backlog" for row in group["findings"])
    original = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert original["description_md"] == initial["description"]
    assert original["feedback"]["reports"] == 1


def test_findings_human_review_and_followup_visibility(client, feedback, conn, auth):
    agent, headers = feedback
    submit(client, headers, report()).raise_for_status()
    client.post("/api/v1/projects", headers=auth, json={"key": "DEMO", "name": "Fixture"}).raise_for_status()
    client.post("/api/v1/projects/DEMO/items", headers=auth,
                json={"title": "Work on the filter"}).raise_for_status()
    url = "/api/v1/feedback/findings"
    review_url = "/api/v1/feedback/SOS-1/review"
    keep_open = {"decision": "open", "rationale": "A narrower case needs confirmation."}
    reject = {"decision": "rejected", "rationale": "The behavior follows the current queue design."}
    link = {"decision": "linked", "rationale": "DEMO-1 already covers this filter.", "followup_ref": "demo-1"}
    assert client.post(review_url, headers=headers, json=keep_open).status_code == 403
    assert client.post(review_url, headers=auth, json={**reject, "rationale": " "}).status_code == 422
    assert client.post(review_url, headers=auth, json={**link, "followup_ref": "SOS-1"}).status_code == 422

    for review in (keep_open, reject, link):
        response = client.post(review_url, headers=auth, json=review)
        response.raise_for_status()
        saved = response.json()
        assert saved["decision"] == review["decision"] and saved["rationale"] == review["rationale"]
        row = client.get(url, headers=auth).json()["groups"][0]["findings"][0]
        assert row["review"] == saved and row["state"] == "backlog"
        assert saved["reviewed_by"] == "person" and saved["reviewed_at"]
    assert saved["followup_ref"] == "DEMO-1"

    reviewer, reviewer_key = users.create(conn, handle="reviewer", display_name="Reviewer", kind="human")
    users.admin_update(conn, reviewer["id"], {"api_key_projects": ["SOS"]})
    restricted = {"Authorization": f"Bearer {reviewer_key}"}
    assert client.post(review_url, headers=restricted, json=link).status_code == 403
    data = client.get(url, headers=restricted)
    assert data.status_code == 200 and "DEMO-1" not in data.text
    assert data.json()["groups"][0]["findings"][0]["review"] == {
        key: saved[key] for key in ("decision", "reviewed_by", "reviewed_at")
    }
    users.admin_update(conn, agent["id"], {"api_key_projects": ["DEMO"]})
    assert client.get(url, headers=headers).status_code == 403
