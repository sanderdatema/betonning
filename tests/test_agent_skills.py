from betonning import agent_skills
from betonning.repo import users


def test_catalogue_and_scope(client, conn, auth):
    url = "/api/v1/skills"
    assert client.get(url).status_code == 401
    actor = users.get_by_handle(conn, "person")
    users.admin_update(conn, actor["id"], {"api_key_projects": ["DEMO"], "api_key_scopes": ["read"]})
    catalogue = client.get(url, headers=auth).json()
    assert len(catalogue) == 8
    for entry in catalogue:
        assert entry["when_to_use"] and "body_md" not in entry
        doc = client.get(f"{url}/{entry['name']}", headers=auth).json()
        assert doc.pop("body_md").startswith("# ") and doc == entry
    for name in ("missing", "..%2Fconfig.py"):
        assert client.get(f"{url}/{name}", headers=auth).status_code == 404
    users.admin_update(conn, actor["id"], {"api_key_scopes": ["write"]})
    assert client.get(url, headers=auth).status_code == 403


def test_localized_version(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_skills, "ROOT", tmp_path)
    monkeypatch.setenv("HEGEMONE_LANGUAGE", "nl")
    for lang in ("en", "nl"):
        (tmp_path / lang).mkdir()
    source = tmp_path / "en/delivery.md"
    source.write_text("# Delivery\n\nUse: Finish\n\nRecord.")
    fallback = agent_skills.guide("delivery")
    assert fallback["language"] == "en"
    local = tmp_path / "nl/delivery.md"
    local.write_text(source.read_text())
    localized = agent_skills.guide("delivery")
    assert localized["language"] == "nl" and localized["version"] != fallback["version"]
    local.write_text(local.read_text().replace("Finish", "Afronden"))
    assert agent_skills.guide("delivery")["version"] != localized["version"]
