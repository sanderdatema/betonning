from conftest import _create
from betonning.repo import users


def _preview(client, auth, project, *drafts, **options):
    response = client.post(
        f"/api/v1/projects/{project}/items/impact-preview", headers=auth,
        json={"items": drafts, **options},
    )
    response.raise_for_status()
    return response.json()["items"]


def test_previous_fix_matches_completion_without_draft_files(client, auth, project):
    fix = _create(client, auth, project, title="Repair export output").json()["ref"]
    coincidence = _create(client, auth, project, title="Refresh export icons").json()["ref"]
    for ref, result, check in (
        (fix, "Preserved escaped separators in CSV export.", "CSV separator round trip"),
        (coincidence, "Aligned icons in the export toolbar.", "Icon alignment"),
    ):
        client.post(f"/api/v1/items/{ref}/complete-work", headers=auth, json={
            "result_md": result, "files": ["src/export.py"],
            "checks": [{"name": check, "outcome": "passed"}],
        }).raise_for_status()

    draft = {"title": "CSV export escaping", "plan_md": "Preserve escaped separators"}
    result, = _preview(client, auth, project, draft)
    recommendation, = result["recommendations"]
    assert recommendation["ref"] == fix
    assert recommendation["closed"]
    assert recommendation["kind"] == "relates_to"
    assert recommendation["regression_risk"] == "review_prior_evidence"
    completion, = [e for e in recommendation["evidence"] if e["type"] == "completion"]
    assert completion["checks"]["passed"] == 1
    assert "Preserved escaped separators" in completion["result_excerpt"]
    assert _preview(client, auth, project, draft, exclude_refs=[fix])[0]["recommendations"] == []

    result, = _preview(client, auth, project, {**draft, "files": ["src/export.py"]})
    unrelated = next(rec for rec in result["recommendations"] if rec["ref"] == coincidence)
    assert unrelated["kind"] == "warning"
    assert [e["type"] for e in unrelated["evidence"]] == ["shared_completion_files"]


def test_batch_names_peers_and_distinguishes_overlap_from_order(client, auth, project):
    existing = _create(client, auth, project, title="Maintain parser", state="in-progress").json()["ref"]
    client.put(f"/api/v1/items/{existing}/coordination", headers=auth, json={
        "scope": "CSV escaped separators", "files": ["src/parser.py"], "interface_version": "v1",
    }).raise_for_status()

    first, second, third = _preview(
        client, auth, project,
        {"key": "parser", "title": "CSV parser escaping", "files": ["src/parser.py"],
         "interface_version": "v2", "blocked_by": ["serializer"]},
        {"key": "serializer", "title": "Serialize CSV escaped separators", "scope": "CSV parser escaping"},
        {"key": "verify", "title": "Verify round trip", "files": ["src/parser.py"],
         "interface_version": "v1", "prefer_after": [{"target": "parser", "reason": "Exercise the combined behavior"}]},
    )
    prerequisite = first["recommendations"][0]
    conflict = next(rec for rec in first["recommendations"] if rec.get("ref") == existing)
    assert (prerequisite["kind"], prerequisite["key"]) == ("blocked_by", "serializer")
    assert (conflict["kind"], conflict["ref"]) == ("warning", existing)
    assert any(e["type"] == "interface_mismatch" and e["target_version"] == "v1" for e in conflict["evidence"])
    assert all(r.get("key") != "parser" for r in first["recommendations"])
    assert any(r.get("key") == "parser" and r["kind"] == "relates_to" for r in second["recommendations"])
    ordered, suggested = third["recommendations"][:2]
    assert (ordered["kind"], ordered["key"], ordered["reason"]) == (
        "prefer_after", "parser", "Exercise the combined behavior",
    )
    assert (suggested["kind"], suggested["ref"]) == ("prefer_after", existing)
    assert suggested["reason"]
    saved = client.get(f"/api/v1/items/{existing}", headers=auth).json()
    assert not any(saved["relations"].values())
    assert client.get(f"/api/v1/items/{project}-2", headers=auth).status_code == 404


def test_preview_cites_reviewed_findings(client, auth, project):
    source = _create(client, auth, project, title="Exercise the behavior").json()["ref"]
    target = _create(client, auth, project, title="Follow-up work").json()["ref"]
    drafts = {"title": "Handle Unicode separators"}
    endpoint = f"/api/v1/items/{source}/evaluations"
    response = client.post(endpoint, headers=auth, json={
        "category": "bug", "title": "Unicode separators disappear", "evidence_md": "Separator lost on import",
    })
    response.raise_for_status()
    finding = response.json()
    assert _preview(client, auth, project, drafts)[0]["recommendations"] == []
    client.post(f"{endpoint}/{finding['id']}/decision", headers=auth, json={
        "decision": "linked", "reason": "Track the observed behavior", "followup_ref": target,
    }).raise_for_status()

    recommendation, = _preview(client, auth, project, drafts)[0]["recommendations"]
    evidence, = recommendation["evidence"]
    assert (recommendation["ref"], evidence["type"], evidence["finding_ref"], evidence["followup_ref"]) == (
        source, "reviewed_finding", finding["ref"], target,
    )


def test_preview_only_reads_allowed_project_and_scoped_guardrails(client, auth, conn, project):
    hidden = "HID"
    client.post("/api/v1/projects", headers=auth, json={
        "key": hidden, "name": "Hidden",
    }).raise_for_status()
    hidden_ref = _create(client, auth, hidden, title="CSV escaping").json()["ref"]
    client.put(f"/api/v1/items/{hidden_ref}/coordination", headers=auth, json={
        "files": ["src/parser.py"],
    }).raise_for_status()
    for name in ("parser", "ui"):
        client.post(f"/api/v1/projects/{project}/labels", headers=auth, json={
            "name": name,
        }).raise_for_status()
    guardrails = {}
    for name, labels in (("Always", []), ("Parser", ["parser"]), ("Interface", ["ui"])):
        response = client.post(f"/api/v1/projects/{project}/guardrails", headers=auth, json={
            "title": name, "guardrail_md": "Verify the scoped behavior", "scope_labels": labels,
        })
        response.raise_for_status()
        guardrails[name] = response.json()["ref"]
    actor, key = users.create(conn, handle="reader", display_name="Reader")
    users.admin_update(conn, actor["id"], {"api_key_projects": [project], "api_key_scopes": ["read"]})
    restricted = {"Authorization": f"Bearer {key}"}
    draft = {
        "title": "CSV escaping", "files": ["src/parser.py"], "blocked_by": [hidden_ref],
    }
    broad, labeled = _preview(client, restricted, project, draft, {**draft, "labels": ["PARSER"]})
    assert all(r.get("ref") != hidden_ref for r in broad["recommendations"])
    assert {rule["ref"] for rule in broad["applicable_guardrails"]} == {guardrails["Always"]}
    assert {rule["ref"] for rule in labeled["applicable_guardrails"]} == {
        guardrails["Always"], guardrails["Parser"],
    }
    forbidden = client.post(
        f"/api/v1/projects/{hidden}/items/impact-preview", headers=restricted, json={"items": [draft]},
    )
    assert forbidden.status_code == 403
    assert _create(client, restricted, project, title="Write attempt").status_code == 403


def test_preview_prefers_specific_behavior_over_generic_language(client, auth, project):
    tour = _create(client, auth, project, title="Rondleiding voor bordnavigatie",
                   description_md="Toon navigatie op het bord tijdens de rondleiding.").json()["ref"]
    install = _create(client, auth, project, title="Docker installatie",
                      description_md="Zorg dat de applicatie beschikbaar is voor gebruikers.").json()["ref"]
    rule = client.post(f"/api/v1/projects/{project}/guardrails", headers=auth, json={
        "title": "Check navigation", "guardrail_md": "Verify keyboard navigation", "scope_labels": [],
    }).json()["ref"]
    draft = {"title": "Bordnavigatie verbeteren", "description_md":
             "Toon navigatie op het bord. Zorg dat de applicatie beschikbaar is voor gebruikers."}
    result, = _preview(client, auth, project, draft)
    recommendations = result["recommendations"]
    assert recommendations[0]["ref"] == tour
    assert "navigatie" in recommendations[0]["reason"]
    assert all(rec.get("ref") != install for rec in recommendations)
    assert rule in {guardrail["ref"] for guardrail in result["applicable_guardrails"]}

    install_draft = {"title": "Docker installatie controleren",
                     "description_md": "Controleer de Docker installatie."}
    installation, = _preview(client, auth, project, install_draft)
    assert installation["recommendations"][0]["ref"] == install
    assert "docker" in installation["recommendations"][0]["reason"]
    installation, = _preview(client, auth, project, {**install_draft, "blocked_by": [install]})
    assert installation["recommendations"][0]["ref"] == install
    assert installation["recommendations"][0]["kind"] == "blocked_by"
    assert installation["recommendations"][0]["reason"]
    assert not any(client.get(f"/api/v1/items/{install}", headers=auth).json()["relations"].values())
