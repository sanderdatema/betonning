"""Acceptance checks for compact, current, local recall."""

from contextlib import closing
import socket

import pytest

from betonning import db
from betonning.repo import knowledge_search, wiki

GLOBAL = "/api/v1/wiki"
PROJECT = "/api/v1/projects/SOS/wiki"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected_request(*args, **kwargs):
        pytest.fail("Local recall contacted an external service")

    monkeypatch.setattr(socket.socket, "connect", unexpected_request)
    monkeypatch.setattr(socket.socket, "connect_ex", unexpected_request)


def recall(client, auth, *, path=PROJECT, **params):
    response = client.get(f"{path}/context", headers=auth, params=params)
    assert response.status_code == 200
    return response.text


def page(client, auth, path, slug, title, body):
    response = client.post(path, headers=auth, json={"slug": slug, "title": title, "body_md": body})
    assert response.status_code == 201
    return response.json()


def test_passages_prefer_exact_and_source_text_is_current(client, auth, project):
    background = "### Achtergrond\n\n" + "Schaduwtekst. " * 85
    original = "## Storingsherstel\n\nGebruik de caféserver voor validation."
    manual = page(client, auth, PROJECT, "manual", "Handbook", f"{background}\n\n{original}")
    page(client, auth, PROJECT, "checks", "Validation validation", "Run validation.")

    result = recall(client, auth, query="validation [[manual|guide]]")
    assert result.index("[project/manual]") < result.index("[project/checks]")
    assert f"page-{manual['id']}" in result and manual["updated_at"] in result
    assert "Storingsherstel" in result and "Gebruik de caféserver voor validation." in result
    assert "Schaduwtekst" not in result and len(result) < 900
    assert "caféserver" in recall(client, auth, query="cafeserver")
    assert "Achtergrond" in recall(client, auth, query="manual")

    revision, = client.get(f"{PROJECT}/manual/revisions", headers=auth).json()
    assert client.patch(f"{PROJECT}/manual", headers=auth, json={"body_md": "Nieuwe tekst"}).status_code == 200
    assert recall(client, auth, query="cafeserver") == ""
    assert client.post(f"{PROJECT}/manual/revisions/{revision['id']}/restore", headers=auth).status_code == 200
    assert "caféserver" in recall(client, auth, query="cafeserver")
    assert client.delete(f"{PROJECT}/manual", headers=auth).status_code == 204
    assert recall(client, auth, query="cafeserver") == ""
    assert recall(client, auth, query="[[manual]]") == ""


def test_scope_and_slug_resolution(client, auth, project):
    assert client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).status_code == 201
    other = "/api/v1/projects/OTHER/wiki"
    page(client, auth, other, "shared", "Foreign title", "Foreign marker")
    page(client, auth, GLOBAL, "shared", "Global title", "Global marker")
    page(client, auth, PROJECT, "shared", "Project title", "Project marker")
    credential = client.post("/api/v1/users", headers=auth, json={"handle": "reader", "display_name": "Reader"}).json()
    scoped = {"Authorization": f"Bearer {credential['api_key']}"}
    assert client.patch("/api/v1/users/reader", headers=auth,
                        json={"api_key_scopes": ["read"], "api_key_projects": [project]}).status_code == 200
    for locator in ("shared", "[[shared|guide]]", "SOS:shared"):
        result = recall(client, scoped, query=locator)
        assert "Project marker" in result
        assert "Global" not in result and "Foreign" not in result
    result = recall(client, scoped, query="[[global:shared]]")
    assert "Global marker" in result and "Project" not in result
    assert recall(client, scoped, query="[[OTHER:shared]]") == ""
    assert recall(client, scoped, query="foreign") == ""
    assert client.get(f"{other}/context", headers=scoped, params={"query": "foreign"}).status_code == 403
    assert client.delete("/api/v1/projects/SOS", headers=auth).status_code == 204
    assert recall(client, scoped, query="[[SOS:shared]]") == ""
    assert "Global marker" in recall(client, scoped, query="shared")


@pytest.mark.parametrize("query", [None, "", "   ", "what can I do", "wat moet ik doen",
                                   "x" * 3999, "unrelatednovelty", '" OR ( * NEAR() )'])
def test_empty_long_or_unrelated_search_has_no_ordinary_sources(client, auth, query):
    page(client, auth, GLOBAL, "manual", "What can I do?", "Open the window.")
    params = {} if query is None else {"query": query}
    assert recall(client, auth, path=GLOBAL, **params) == ""


def test_open_discussion_edits_and_retires_on_next_read(client, auth, project):
    ticket = client.post("/api/v1/projects/SOS/items", headers=auth, json={"title": "Sample procedure"}).json()
    ref = ticket["ref"]
    thread = f"/api/v1/items/{ref}/comments"
    posted = client.post(thread, headers=auth, json={"body_md": "Use the lavender port."}).json()
    url = f"{thread}/{posted['id']}"
    assert recall(client, auth, query="lavender") == ""
    assert "lavender" in recall(client, auth, ticket_ref=ref)
    edited = client.patch(url, headers=auth, json={"body_md": "Agreement corrected to indigo."})
    assert edited.status_code == 200
    result = recall(client, auth, ticket_ref=ref)
    assert "indigo" in result and "lavender" not in result
    assert f"{ref}#comment-{posted['id']}" in result and edited.json()["updated_at"] in result
    assert "indigo" in recall(client, auth, ticket_ref=ref, query="indigo")
    assert recall(client, auth, ticket_ref=ref, query="lavender") == ""
    assert client.delete(url, headers=auth).status_code == 204
    assert recall(client, auth, ticket_ref=ref, query="indigo") == ""
    question = client.post(thread, headers=auth, json={"body_md": "Which anemone?", "kind": "question"}).json()
    assert "anemone" in recall(client, auth, ticket_ref=ref, query="anemone")
    assert client.post(f"/api/v1/comments/{question['id']}/withdraw", headers=auth,
                       json={"reason": "Superseded"}).status_code == 200
    assert recall(client, auth, ticket_ref=ref, query="anemone") == ""


def test_ticket_reuse_follows_installation_project_state_and_move(client, auth, project, monkeypatch):
    monkeypatch.setenv("HEGEMONE_KNOWLEDGE_TICKET_REUSE", "0")
    assert client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"}).status_code == 201
    page(client, auth, PROJECT, "runbook", "Rotate", "Rotate the sample seal.")
    ticket = client.post("/api/v1/projects/SOS/items", headers=auth,
                         json={"title": "Finished example", "description_md": "Rotate the sapphire seal."}).json()
    ref = ticket["ref"]
    root = f"/api/v1/items/{ref}"
    assert client.put("/api/v1/projects/SOS/wiki-compile", headers=auth, json={"enabled": True}).status_code == 200
    assert client.patch(root, headers=auth, json={"state": "done"}).status_code == 200
    assert recall(client, auth, query="sapphire") == ""
    monkeypatch.setenv("HEGEMONE_KNOWLEDGE_TICKET_REUSE", "1")
    assert "sapphire" in recall(client, auth, query="sapphire")
    ordered = recall(client, auth, query=f"rotate [[{ref}]]")
    assert ordered.index(f"[{ref}]") < ordered.index("[project/runbook]")
    assert client.put("/api/v1/projects/SOS/wiki-compile", headers=auth, json={"enabled": False}).status_code == 200
    assert recall(client, auth, query=ref) == ""
    assert ref in recall(client, auth, query=ref, ticket_ref=ref)
    assert client.put("/api/v1/projects/SOS/wiki-compile", headers=auth, json={"enabled": True}).status_code == 200
    assert client.patch(root, headers=auth, json={"state": "todo"}).status_code == 200
    reopened = recall(client, auth, query=ref)
    assert f"[{ref}]" in reopened and "Reopened" in reopened
    assert client.patch(root, headers=auth, json={"state": "done"}).status_code == 200
    response = client.post(f"{root}/move", headers=auth, json={"project": "OTHER"})
    assert response.status_code == 200
    moved = response.json()["ref"]
    assert recall(client, auth, query=ref) == ""
    assert recall(client, auth, query="sapphire") == ""
    assert recall(client, auth, path="/api/v1/projects/OTHER/wiki", query=moved) == ""
    assert "sapphire" in recall(client, auth, path="/api/v1/projects/OTHER/wiki", query=moved, ticket_ref=moved)


def test_wrong_postings_do_not_reveal_title_or_snippet_and_can_be_rebuilt_after_restore(
    client, auth, conn, tmp_path, caplog,
):
    source = page(client, auth, GLOBAL, "manual", "Current title", "Canonical orchard")
    hit = conn.execute("SELECT id, title, slug, heading, body_md FROM wiki_passages WHERE page_id=?", (source["id"],)).fetchone()
    conn.execute(
        "INSERT INTO wiki_passages_fts(wiki_passages_fts,rowid,title,slug,heading,body_md) VALUES('delete',?,?,?,?,?)",
        tuple(hit),
    )
    conn.execute("INSERT INTO wiki_passages_fts(rowid,title,slug,heading,body_md) VALUES(?,?,?,?,?)",
                 (hit["id"], hit["title"], hit["slug"], "", "obsolete"))
    assert recall(client, auth, path=GLOBAL, query="obsolete") == ""
    assert recall(client, auth, path=GLOBAL, query="orchard") == ""
    assert "Current title" in recall(client, auth, path=GLOBAL, query="current")
    assert "Canonical orchard" in recall(client, auth, path=GLOBAL, query="[[manual]]")

    path = tmp_path / "restored.db"
    with closing(db.connect(path)) as restored:
        conn.backup(restored)
        # Remove posting pages while keeping the FTS5 structure record so the
        # virtual table can open and its rebuild command can repair the index.
        restored.execute("DELETE FROM wiki_passages_fts_data WHERE id > 10")
    with closing(db.connect(path)) as restored:
        assert wiki.context_markdown(restored, None, query="current") == ""
        assert "Local knowledge index is corrupt" in caplog.text
        assert wiki.context_markdown(restored, None, query="orchard") == ""
        assert "Canonical orchard" in wiki.context_markdown(restored, None, query="[[manual]]")
        knowledge_search.rebuild_indexes(restored)
        assert "Canonical orchard" in wiki.context_markdown(restored, None, query="orchard")
        assert wiki.context_markdown(restored, None, query="obsolete") == ""
        assert restored.execute("SELECT COUNT(*) FROM wiki_passages").fetchone()[0] == 1


def test_global_qualifier_is_distinct_from_project_named_global(client, auth):
    assert client.post("/api/v1/projects", headers=auth,
                       json={"key": "GLOBAL", "name": "Sample project"}).status_code == 201
    path = "/api/v1/projects/GLOBAL/wiki"
    page(client, auth, GLOBAL, "manual", "Wiki", "Shared configuration")
    page(client, auth, path, "manual", "Project", "Project configuration")
    result = recall(client, auth, path=path, query="[[global:manual]]")
    assert "Shared configuration" in result and "Project configuration" not in result
    result = recall(client, auth, path=path, query="[[GLOBAL:manual]]")
    assert "Project configuration" in result and "Shared configuration" not in result


def test_exact_ref_accepts_numeric_project_keys_and_bounds_sequence(client, auth):
    assert client.post("/api/v1/projects", headers=auth, json={"key": "123", "name": "Sample"}).status_code == 201
    ticket = client.post("/api/v1/projects/123/items", headers=auth,
                         json={"title": "Sample ticket", "description_md": "Sample geranium"}).json()
    path = "/api/v1/projects/123/wiki"
    result = recall(client, auth, path=path, ticket_ref=ticket["ref"], query=f"#{ticket['ref']}")
    assert "Sample geranium" in result
    assert recall(client, auth, path=path, ticket_ref=ticket["ref"], query="123-9999999999999999999") == ""
