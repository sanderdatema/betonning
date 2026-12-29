"""Delivery of binding project and label-scoped rules before work."""

from __future__ import annotations

import json
import sqlite3

import pytest

from betonning import hindsight, webhooks
from betonning.repo import access, events, guardrails as guardrails_repo, users
from betonning.repo import items as items_repo
from betonning.repo import wiki as wiki_repo

pytestmark = pytest.mark.usefixtures("memory_bank")


@pytest.fixture
def seeded(client, auth, conn: sqlite3.Connection):
    client.post("/api/v1/projects", json={"key": "SOS", "name": "SOS"}, headers=auth)
    for name in ("prompts", "ui"):
        client.post("/api/v1/projects/SOS/labels", json={"name": name}, headers=auth)
    for title in ("een", "twee", "drie"):
        client.post("/api/v1/projects/SOS/items", json={"title": title}, headers=auth)
    client.post(
        "/api/v1/wiki",
        json={"slug": "globaal", "title": "Globaal", "body_md": "globale kennis"},
        headers=auth,
    )
    client.post(
        "/api/v1/projects/SOS/wiki",
        json={"slug": "lokaal", "title": "Lokaal", "body_md": "projectkennis"},
        headers=auth,
    )
    return conn


def _project_id(conn, key="SOS"):
    return conn.execute("SELECT id FROM projects WHERE key = ?", (key,)).fetchone()["id"]


def _set(conn, ref, text="Houd prompts kort.", review_by="2099-01-01", scope=()):
    item = items_repo.get_by_ref(conn, ref)
    guardrails_repo.set_guardrail(
        conn, item["id"], text=text, review_by=review_by, set_by=None
    )
    if scope:
        ids = [
            conn.execute(
                "SELECT l.id FROM labels l JOIN projects p ON p.id = l.project_id "
                "WHERE p.key = ? AND l.name = ?",
                (ref.split("-")[0], name),
            ).fetchone()["id"]
            for name in scope
        ]
        guardrails_repo.set_scope(conn, item["id"], ids)
    return item


# --- Stap 2.1: guardrail-blok in de wiki-context ---------------------------


def test_blok_staat_bovenaan_de_projectcontext(seeded):
    conn = seeded
    _set(conn, "SOS-1", text="Houd prompts kort.")
    md = wiki_repo.context_markdown(conn, _project_id(conn))
    assert md.startswith(wiki_repo.GUARDRAIL_HEADING)
    assert "SOS-1" in md
    assert "Houd prompts kort." in md
    assert "2099-01-01" in md
    # De wiki-body staat er onverkort onder.
    assert md.index(wiki_repo.GUARDRAIL_HEADING) < md.index("[global/globaal]")
    assert "globale kennis" in md and "projectkennis" in md


def test_globale_context_krijgt_geen_blok(seeded):
    conn = seeded
    _set(conn, "SOS-1")
    md = wiki_repo.context_markdown(conn, None)
    assert wiki_repo.GUARDRAIL_HEADING not in md


def test_gescopede_opgeheven_en_gearchiveerde_staan_er_niet_in(seeded):
    conn = seeded
    _set(conn, "SOS-1", text="gescoped", scope=("prompts",))
    _set(conn, "SOS-2", text="opgeheven")
    guardrails_repo.lift(conn, items_repo.get_by_ref(conn, "SOS-2")["id"])
    _set(conn, "SOS-3", text="gearchiveerd")
    conn.execute(
        "UPDATE items SET archived_at = '2020-01-01' WHERE id = ?",
        (items_repo.get_by_ref(conn, "SOS-3")["id"],),
    )
    md = wiki_repo.context_markdown(conn, _project_id(conn))
    assert wiki_repo.GUARDRAIL_HEADING not in md
    for text in ("gescoped", "opgeheven", "gearchiveerd"):
        assert text not in md


def test_blok_verdringt_geen_wiki_paginas(seeded):
    """Het blok staat buiten de budgetverdeling: de wiki-body die zonder blok
    geladen zou worden, blijft exact hetzelfde mét blok."""
    conn = seeded
    pid = _project_id(conn)
    zonder = wiki_repo.context_markdown(conn, pid, budget=200)
    _set(conn, "SOS-1", text="x" * 400)
    met = wiki_repo.context_markdown(conn, pid, budget=200)
    assert met.endswith(zonder)
    assert met.startswith(wiki_repo.GUARDRAIL_HEADING)


def test_context_endpoint_levert_het_blok(seeded, client, auth):
    conn = seeded
    _set(conn, "SOS-1", text="Houd prompts kort.")
    r = client.get("/api/v1/projects/SOS/wiki/context", headers=auth)
    assert r.status_code == 200
    assert r.text.startswith(wiki_repo.GUARDRAIL_HEADING)
# --- Stap 2.2: get_item draagt de toepasselijke guardrails -----------------


def test_get_item_draagt_gescopede_guardrail_van_ander_ticket(seeded, client, auth):
    conn = seeded
    _set(conn, "SOS-1", text="prompt-regel", scope=("prompts",))
    client.post("/api/v1/items/SOS-2/labels/prompts", headers=auth)

    data = client.get("/api/v1/items/SOS-2", headers=auth).json()
    assert [g["ref"] for g in data["applicable_guardrails"]] == ["SOS-1"]
    assert data["applicable_guardrails"][0]["guardrail_md"] == "prompt-regel"


def test_get_item_zonder_het_label_krijgt_niets(seeded, client, auth):
    conn = seeded
    _set(conn, "SOS-1", text="prompt-regel", scope=("prompts",))
    data = client.get("/api/v1/items/SOS-3", headers=auth).json()
    assert data["applicable_guardrails"] == []


def test_project_wide_rule_is_delivered_with_item(seeded, client, auth):
    conn = seeded
    _set(conn, "SOS-1", text="projectbreed")
    client.post("/api/v1/items/SOS-2/labels/prompts", headers=auth)
    data = client.get("/api/v1/items/SOS-2", headers=auth).json()
    assert [g["ref"] for g in data["applicable_guardrails"]] == ["SOS-1"]


def test_active_legacy_rule_applies_to_its_matching_source_task(seeded, client, auth):
    conn = seeded
    client.post("/api/v1/items/SOS-1/labels/prompts", headers=auth)
    _set(conn, "SOS-1", text="eigen", scope=("prompts",))
    data = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert [g["ref"] for g in data["applicable_guardrails"]] == ["SOS-1"]
    assert data["applicable_guardrails"][0]["guardrail_md"] == "eigen"


def _standalone(conn, title, text, *, scope=(), active=True):
    row = guardrails_repo.create_rule(
        conn, project_id=_project_id(conn), title=title, actor_id=None,
    )
    ref = f"SOS-{row['seq']}"
    if active:
        _set(conn, ref, text=text, scope=scope)
    return ref


def test_complete_sets_reach_item_queue_executor_and_ticket_memory(seeded, client, auth, monkeypatch):
    conn = seeded
    project_ref = _standalone(conn, "Project rule", "Read the entire project rule.")
    scoped_refs = [
        _standalone(conn, f"Scoped rule {index}", f"Read scoped rule {index} in full.",
                    scope=("prompts", "ui"))
        for index in range(5)
    ]
    lifted_ref = _standalone(conn, "Lifted rule", "Lifted text.", scope=("prompts",))
    guardrails_repo.lift(conn, items_repo.get_by_ref(conn, lifted_ref)["id"])
    concept_ref = _standalone(conn, "Unconfirmed rule", "", active=False)
    guardrails_repo.propose(
        conn, items_repo.get_by_ref(conn, concept_ref)["id"], kind="set",
        text="Unconfirmed text.", review_by="2099-01-01", proposed_by=None,
    )
    for label in ("prompts", "ui"):
        client.post(f"/api/v1/items/SOS-3/labels/{label}", headers=auth).raise_for_status()
    client.patch("/api/v1/items/SOS-3", headers=auth, json={
        "state": "todo", "priority": "urgent",
    }).raise_for_status()

    item = client.get("/api/v1/items/SOS-3", headers=auth).json()
    rules = item["applicable_guardrails"]
    assert [rule["ref"] for rule in rules] == [project_ref, *scoped_refs]
    assert "6" in item["guardrails_warning"]
    assert rules[1] == {
        "ref": scoped_refs[0], "title": "Scoped rule 0", "scope": ["prompts", "ui"],
        "scope_kind": "labels", "guardrail_md": "Read scoped rule 0 in full.",
        "review_by": "2099-01-01",
    }

    next_item = client.get("/api/v1/projects/SOS/work-queue", headers=auth,
                           params={"next_only": True}).json()["item"]
    assert next_item["ref"] == "SOS-3"
    assert next_item["applicable_guardrails"] == rules
    assert next_item["guardrails_warning"] == item["guardrails_warning"]

    users.create(conn, handle="fixture-runner", display_name="Fixture Runner")
    client.post("/api/v1/users/fixture-runner/execution", headers=auth, json={
        "enabled": True, "profile": "fixture",
    }).raise_for_status()
    client.patch("/api/v1/items/SOS-3", headers=auth,
                 json={"assignee": "fixture-runner"}).raise_for_status()
    request = client.get("/api/v1/projects/SOS/executions", headers=auth).json()[0]
    url = f"/api/v1/items/SOS-3/executions/{request['id']}"
    context = client.get(url, headers=auth).json()
    assert context["applicable_guardrails"] == rules
    assert context["guardrails_warning"] == item["guardrails_warning"]

    def unavailable(*args):
        raise hindsight.HindsightUnavailable()

    monkeypatch.setattr(hindsight, "recalled_pages", unavailable)
    memory_url = "/api/v1/projects/SOS/wiki/context"
    project_memory = client.get(memory_url, headers=auth)
    assert project_memory.status_code == 200 and project_ref in project_memory.text
    assert all(ref not in project_memory.text for ref in scoped_refs)
    ticket_memory = client.get(memory_url, headers=auth, params={"ticket_ref": "SOS-3"})
    assert ticket_memory.status_code == 200
    for rule in rules:
        assert ticket_memory.text.count(f"## {rule['ref']} —") == 1
        assert rule["guardrail_md"] in ticket_memory.text
    assert lifted_ref not in ticket_memory.text and concept_ref not in ticket_memory.text
    assert item["guardrails_warning"] in ticket_memory.text

    guardrails_repo.lift(conn, items_repo.get_by_ref(conn, scoped_refs[0])["id"])
    fresh_context = client.get(url, headers=auth).json()
    assert fresh_context["context_digest"] != context["context_digest"]
    assert fresh_context["guardrails_warning"] is None


def test_guardrail_delivery_respects_project_scope(seeded, client, auth):
    conn = seeded
    _standalone(conn, "Rule", "Scoped credentials must not see this.")
    client.post("/api/v1/projects", json={"key": "OTHER", "name": "Other"},
                headers=auth).raise_for_status()
    user, key = users.create(conn, handle="restricted", display_name="Restricted")
    users.admin_update(conn, user["id"], {"api_key_projects": ["OTHER"]})
    restricted = {"Authorization": f"Bearer {key}"}
    for path in ("/api/v1/items/SOS-3", "/api/v1/projects/SOS/wiki/context",
                 "/api/v1/projects/SOS/work-queue?next_only=true"):
        assert client.get(path, headers=restricted).status_code == 403


def test_webhook_delivers_complete_rules_or_requires_authenticated_fetch(seeded, client, auth, monkeypatch):
    conn = seeded
    _standalone(conn, "Project rule", "Read this full rule.")
    worker, _ = users.create(conn, handle="fixture-worker", display_name="Fixture Worker")
    client.patch("/api/v1/items/SOS-3", headers=auth, json={
        "assignee": "fixture-worker", "state": "todo",
    }).raise_for_status()
    item = client.get("/api/v1/items/SOS-3", headers=auth).json()
    event = conn.execute(
        "SELECT * FROM events WHERE item_id = ? AND type = 'item.updated' ORDER BY id DESC LIMIT 1",
        (item["id"],),
    ).fetchone()
    payload = webhooks.build_delivery_payload(conn, event, worker)
    assert payload["expected_action"] == "pick_up"
    assert payload["applicable_guardrails"] == item["applicable_guardrails"]
    assert "Read this full rule." in json.dumps(payload, indent=2)[:webhooks.WEBHOOK_PROMPT_BUDGET]

    monkeypatch.setattr(webhooks, "WEBHOOK_PROMPT_BUDGET", 700)
    payload = webhooks.build_delivery_payload(conn, event, worker)
    assert "applicable_guardrails" not in payload
    assert payload["guardrails_fetch"]["required"] is True
    assert payload["guardrails_fetch"]["item_api_url"].endswith("/api/v1/items/SOS-3")
    assert payload["guardrails_fetch"]["work_context_url"].endswith("/api/v1/items/SOS-3/work-context")
    gateway = json.dumps(payload, indent=2)[:webhooks.WEBHOOK_PROMPT_BUDGET]
    assert "authenticated" in gateway and "Stop if you cannot retrieve" in gateway

    stand_down = events.record(conn, type="item.locked", item_id=item["id"])
    stopped = webhooks.build_delivery_payload(conn, stand_down, worker)
    assert stopped["expected_action"] == "stand_down" and not stopped["read"]
    assert "guardrails_fetch" not in stopped and "applicable_guardrails" not in stopped
    watcher, _ = users.create(conn, handle="fixture-watcher", display_name="Fixture Watcher")
    notice = webhooks.build_delivery_payload(conn, event, watcher)
    assert notice["expected_action"] == "none" and not notice["read"]
    assert "guardrails_fetch" not in notice and "applicable_guardrails" not in notice

    access.set_agent_access(conn, _project_id(conn), worker["id"], "none")
    denied = webhooks.build_delivery_payload(conn, event, worker)
    assert denied["expected_action"] == "none" and not denied["read"]
    assert "guardrails_fetch" not in denied and "applicable_guardrails" not in denied


def test_reverse_lookup_matches_current_tasks_only(seeded, client, auth):
    conn = seeded
    scoped = _standalone(conn, "Scoped", "Review the labels", scope=("prompts", "ui"))
    global_ref = _standalone(conn, "Everyone", "Check the output")
    for label in ("prompts", "ui"):
        client.post(f"/api/v1/items/SOS-1/labels/{label}", headers=auth).raise_for_status()
    for i in range(5):
        items_repo.create(conn, project_id=_project_id(conn), title=f"Extra {i}")
    items_repo.archive(conn, items_repo.get_by_ref(conn, "SOS-2")["id"])
    listing = client.get("/api/v1/projects/SOS/guardrails", headers=auth).json()
    matches = {r["ref"]: r["matching_tasks"] for r in listing}
    assert matches[scoped] == {"count": 1, "tasks": [{"ref": "SOS-1", "title": "een"}]}
    assert matches[global_ref]["count"] == 7 and len(matches[global_ref]["tasks"]) == 5
    detail = client.get(f"/api/v1/items/{global_ref}", headers=auth).json()
    assert len(detail["matching_tasks"]["tasks"]) == 7
    guardrails_repo.lift(conn, items_repo.get_by_ref(conn, scoped)["id"])
    assert client.get(f"/api/v1/items/{scoped}", headers=auth).json()["matching_tasks"]["count"] == 0
