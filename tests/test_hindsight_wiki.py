"""Scoped memory selection and the original source contract used by the API."""
import hashlib

import pytest

from betonning import hindsight
from betonning.repo import projects, wiki


@pytest.mark.parametrize("body", ["", "  \r\n", "\n\r\nhello\t ", "[empty source]"])
def test_document_roundtrip_preserves_source(monkeypatch, body):
    document = {}
    def request(method, bank, path, *, payload=None, missing=False):
        if method == "POST":
            item = payload["items"][0]
            document.update(original_text=item["content"], document_metadata=item["metadata"])
            return {}
        return document
    monkeypatch.setattr(hindsight, "_request", request)
    source = {"id": 1, "title": "Example", "body_md": body}
    hindsight.write_document("scope", "page-1", source)
    assert hindsight.read_document("scope", "page-1") == source


def test_authorized_recall_uses_current_original_not_stale_text(conn, monkeypatch):
    p = projects.create(conn, key="ONE", name="First")
    other = projects.create(conn, key="TWO", name="Second")
    for scope, slug, text in [(None, "policy", "Always ask."), (p["id"], "manual", "current source"),
                              (other["id"], "secret", "unrelated source")]:
        wiki.create(conn, project_id=scope, slug=slug, title=slug, body_md=text)
    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost")
    page = wiki.get_by_slug(conn, p["id"], "manual")
    def recall(bank, query, budget):
        if bank == hindsight.bank_id(None):
            return {}
        assert bank == hindsight.bank_id(p["id"]) and query == "irrelevant title"
        return {hindsight.document_id(page): "removed source", "page-9999": "other source"}
    monkeypatch.setattr(hindsight, "recalled_pages", recall)
    md = wiki.context_markdown(conn, p["id"], query="irrelevant title", budget=360)
    assert "current source" in md and "Always ask." in md
    assert "removed source" not in md and "unrelated source" not in md and "other source" not in md


def test_remote_source_hash_required_before_restore(conn, monkeypatch):
    p = projects.create(conn, key="ONE", name="First")
    page = wiki.create(conn, project_id=p["id"], slug="manual", title="Manual", body_md="source")
    revision_id = wiki.list_revisions(conn, page["id"])[0]["id"]
    conn.execute("UPDATE wiki_revisions SET hindsight_digest=?,body_md='' WHERE id=?",
                 (hashlib.sha256(b"source").hexdigest(), revision_id))
    monkeypatch.setattr(hindsight, "read_document", lambda *_: {"body_md": "wrong"})
    with pytest.raises(hindsight.HindsightUnavailable):
        wiki.get_revision(conn, revision_id)

def test_protected_catalogue_budget_hydrates_only_selected_original(conn, monkeypatch):
    calls = []
    for i in range(8):
        row = wiki.create(conn, project_id=None, slug=f"policy-{i}", title=f"Policy {i}",
                          body_md="oversize" * 1000)
        conn.execute("UPDATE wiki_pages SET hindsight_digest=?,body_md='' WHERE id=?",
                     (hashlib.sha256(("oversize" * 1000).encode()).hexdigest(), row["id"]))
    content = "Approved rule. Keep this whole."
    selected = wiki.create(conn, project_id=None, slug="selected", title="Selected", body_md=content)
    conn.execute("UPDATE wiki_pages SET hindsight_digest=?,body_md='' WHERE id=?",
                 (hashlib.sha256(content.encode()).hexdigest(), selected["id"]))
    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost")
    monkeypatch.setattr(hindsight, "recalled_pages", lambda *a: {hindsight.document_id(selected): "Keep"})
    def read(bank, doc):
        calls.append(doc)
        return {"body_md": content}
    monkeypatch.setattr(hindsight, "read_document", read)
    md = wiki.context_markdown(conn, None, query="policy", budget=520)
    assert len(md) <= 520 and content in md and "global/policy-0" in md
    assert calls == [hindsight.document_id(selected)]


def test_protected_review_reads_finalized_original(client, auth, conn, monkeypatch):
    url = "/api/v1/wiki/guide"
    source = "Original approved text."
    client.post("/api/v1/wiki", headers=auth, json={"slug": "guide", "title": "Guide", "body_md": source})
    conn.execute("UPDATE wiki_pages SET hindsight_digest=?,body_md='' WHERE slug='guide'",
                 (hashlib.sha256(source.encode()).hexdigest(),))
    monkeypatch.setenv("HEGEMONE_HINDSIGHT_URL", "http://localhost")
    monkeypatch.setattr(hindsight, "read_document", lambda *a: {"body_md": source})
    agent = client.post("/api/v1/users", headers=auth, json={"handle": "editor", "display_name": "Editor"}).json()
    agent_headers = {"Authorization": f"Bearer {agent['api_key']}"}
    proposal = client.patch(url, headers=agent_headers, json={"body_md": "Replacement."}).json()
    assert client.get("/api/v1/wiki-proposals", headers=auth).json()[0]["current_body"] == source
    response = client.post(f"/api/v1/wiki-proposals/{proposal['proposal_id']}/review",
                           headers=auth, json={"approve": True})
    assert response.status_code == 200
    assert client.get(url, headers=auth).json()["body_md"] == "Replacement."
