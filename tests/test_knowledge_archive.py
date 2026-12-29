"""Private archive verification through the supported, synthetic source interfaces."""

import hashlib
import json
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from archive_knowledge import encoded, run_export, verify_archive  # noqa: E402
from knowledge_archive_sources import SourceError  # noqa: E402


def remote(row, bank, source_id):
    body = row["body_md"]
    prefix = body[:len(body) - len(body.lstrip())]
    rest = body[len(prefix):]
    suffix = rest[len(rest.rstrip()):]
    original = {k: v for k, v in row.items() if k != "body_md"}
    original.update(_edge=[prefix, suffix], _sha256=hashlib.sha256(body.encode()).hexdigest())
    return {"id": source_id, "bank_id": bank, "original_text": body.strip() or "[empty source]",
            "document_metadata": {"hegemone": json.dumps(original)}, "updated_at": row["created_at"]}


class Fixture:
    def __init__(self, base):
        self.base = base
        self.policy_path = base / "policy.json"
        self.evidence = base / "evidence.json"
        self.bank = "hegemone-project-10"
        self.history = self.bank + "-history"
        self.knowledge = "fixture-files"
        self.calls = []
        self.failure = None
        self.attachment = b"fictional binary\x00\xff"
        self.file = b"hello from the fictional original file\r\n"
        self.pages = []
        for pid, title, body in [(1, "Anchor", "  \nSynthetic source café.\r\n\t"),
                                 (2, "Text", "  \r\n")]:
            row = {"id": pid, "title": title, "slug": title.lower(), "body_md": body, "project_id": 10,
                   "revision": hashlib.sha256((title + "\0" + body).encode()).hexdigest(),
                   "protected": True, "source_kind": "human", "source_author_id": 3,
                   "created_at": "2025-01-01", "updated_at": "2025-01-01"}
            self.pages.append(row)
        self.revision = {"id": 7, "page_id": 2, "title": "Earlier text", "body_md": "\nPrevious version.  ",
                         "author": "person", "created_at": "2025-01-01"}
        self.docs = {self.bank: {f"page-{row['id']}": remote(row, self.bank, f"page-{row['id']}")
                                 for row in self.pages},
                     self.history: {"revision-7": remote(self.revision, self.history, "revision-7")}}
        self.docs[self.bank]["page-1"]["attachments"] = [
            {"id": "art", "hash": hashlib.sha256(self.attachment).hexdigest(),
             "byte_size": len(self.attachment), "url": "https://example.invalid/signed?secret=SENSITIVE"}]
        self.evidence.write_bytes(encoded({"installation": "demo", "sources_quiesced": True,
                                           "provider_absent": False, "evidence_id": "fixture",
                                           "counts": {"wiki_outbox": 0, "ticket_deliveries": 0,
                                                      "pending_proposals": 0}}))
        self.config = {
            "installation": "demo", "tenant": "fixture",
            "banks": [{"family": "memory_bank", "id": self.bank, "scope": "project",
                       "project_id": 10, "anchor": "page-1"},
                      {"family": "memory_bank", "id": self.history, "scope": "project_history",
                       "project_id": 10},
                      {"family": "knowledge_bank", "id": self.knowledge, "scope": "project", "project_id": 10}],
            "approve": [["knowledge_bank", self.knowledge, "knowledge_document", "file"]],
            "exclude": [],
        }
        self.fact = {"id": "fact-a", "text": "A generated fact.", "document_id": "page-1",
                     "fact_type": "world", "state": "valid", "updated_at": "2025-02-01"}
        self.observation = {"id": "note-a", "text": "A unique observation.", "source_memory_ids": ["fact-a"],
                            "fact_type": "observation", "state": "valid", "mentioned_at": "2025-02-02"}
        self.invalidated = {"id": "gone-a", "text": "ERASED OBSERVATION EVIDENCE",
                            "fact_type": "world", "state": "invalidated"}
        self.extra_banks = []
        self.queued = []
        self.unlinked = []
        self.duplicates = False
        self.skip_page = False

    def dispatch(self, req):
        assert req.method == "GET"
        path = req.url.path
        self.calls.append(path)
        if self.failure:
            reply = self.failure(path)
            if reply is not None:
                return reply
        params = req.url.params

        def page(field, items):
            offset, limit = int(params["offset"]), int(params["limit"])
            result = items[offset:offset + limit]
            if self.skip_page and path.endswith("/documents") and offset == 1:
                result = []
            return httpx.Response(200, json={field: result, "total": len(items), "offset": offset, "limit": limit})

        if path == "/api/v1/me":
            return httpx.Response(200, json={"credential_policy": {"projects": None, "scopes": ["read"]}})
        if path == "/api/v1/projects":
            assert params["archived"] == "true"
            return httpx.Response(200, json=[{"key": "DEMO", "id": 10, "archived_at": "2025-07-07"}])
        if path == "/api/v1/wiki/index":
            return httpx.Response(200, json=[{"scope": "DEMO", "slug": row["slug"], "title": row["title"]}
                                             for row in self.pages])
        if path == "/api/v1/wiki-migration/export":
            history = params["history"] == "true"
            rows = [self.revision] if history else self.pages
            ids = [row for row in rows if row["id"] > int(params["after"])][:int(params["limit"])]
            return httpx.Response(200, json=[{"scope": "DEMO", "project_id": 10, "history": history, "row": row}
                                             for row in ids])
        if path == "/version":
            return httpx.Response(200, json={"api_version": "1.3.0", "features": {}})
        if path in {"/v1/default/banks", "/v1/default/knowledge-banks"}:
            ids = [*self.docs, *self.extra_banks] if path.endswith("/banks") else [self.knowledge]
            return page("banks", [{"bank_id": bank} for bank in ids])
        _, _, family, bank, *rest = path.removeprefix("/").split("/")
        assert bank not in self.extra_banks, "Unmapped bank contents must never be fetched"
        if rest == ["operations"]:
            return page("operations", self.queued if bank == self.bank else [])
        if family == "knowledge-banks":
            entry = {"document_id": "file", "status": "ready", "passage_count": 1,
                     "updated_at": "2025-02-01", "size_bytes": len(self.file),
                     "document_url": "https://example.invalid/signed?secret=SENSITIVE"}
            if rest == ["documents"]:
                return page("documents", [entry])
            if rest == ["documents", "file"]:
                return httpx.Response(200, json={**entry, "passages": [{"index": 0, "media_type": "text"}]})
            assert rest == ["documents", "file", "file"]
            return httpx.Response(200, content=self.file)
        if rest == ["documents"]:
            docs = [{"id": document["id"]} for document in self.docs[bank].values()]
            return page("items", docs + docs[:1] if self.duplicates and bank == self.bank else docs)
        if rest[:1] == ["documents"]:
            document = self.docs[bank][rest[1]]
            if len(rest) == 2:
                return httpx.Response(200, json=document)
            if rest[-1] == "chunks":
                return page("items", [{"chunk_id": "chunk-" + rest[1], "bank_id": bank, "document_id": rest[1]}])
            assert rest[-1] == "history"
            return httpx.Response(200, json={"document_id": rest[1], "total": 0,
                                             "offset": int(params["offset"]), "items": []})
        if rest == ["attachments", "art"]:
            return httpx.Response(200, content=self.attachment)
        if rest == ["memories", "list"]:
            rows = [self.fact, self.observation, *self.unlinked] if params["state"] == "valid" else [self.invalidated]
            return page("items", rows if bank == self.bank else [])
        if rest == ["memories", "note-a", "history"]:
            return httpx.Response(200, json=[{"changed_at": "2025-02-02", "new_source_memory_ids": ["fact-a"],
                                             "previous_text": "ERASED OBSERVATION EVIDENCE"}])
        if rest[:1] == ["memories"]:
            row = next(r for r in [self.fact, self.observation, *self.unlinked] if r["id"] == rest[1])
            return httpx.Response(200, json=row)
        if rest == ["pages", "tree"]:
            return httpx.Response(200, json={"roots": []})
        if rest in (["mental-models"], ["directives"]):
            return page("items", [])
        pytest.fail(f"unexpected synthetic route {path}")

    def export(self, folder="archive", *, evidence=True, limit=1, has_provider=True):
        self.policy_path.write_bytes(encoded(self.config))
        with httpx.Client(base_url="https://app.example.invalid/api/v1/",
                          transport=httpx.MockTransport(self.dispatch)) as app, httpx.Client(
            base_url="https://provider.example.invalid", transport=httpx.MockTransport(self.dispatch)
        ) as provider:
            return run_export(self.base / folder, app, provider if has_provider else None, self.policy_path,
                              self.evidence if evidence else None, limit)


def record(manifest, kind, source_id):
    return next(row for row in manifest["records"] if row["record_type"] == kind and row["source_key"][-1] == source_id)


def content(root, row, ext):
    path = next(name for name in row["files"] if name.endswith(ext))
    return (root / "payloads" / path).read_bytes()


def test_stable_and_readable_offline(tmp_path):
    source = Fixture(tmp_path)
    manifest = source.export()
    archive = tmp_path / "archive"
    assert manifest["status"] == "verified"
    assert verify_archive(archive) == manifest
    duplicate = tmp_path / "again"
    assert source.export("again") == manifest
    assert (archive / "manifest.sha256").read_bytes() == (duplicate / "manifest.sha256").read_bytes()
    assert manifest["records_sha256"] == source.export("wider-batches", limit=3)["records_sha256"]
    for row in source.pages:
        entry = record(manifest, "page", str(row["id"]))
        assert entry["disposition"] == "original"
        assert content(archive, entry, ".md") == row["body_md"].encode()
        assert json.loads(content(archive, entry, ".json"))["protected"] is True
    assert content(archive, record(manifest, "revision", "7"), ".md") == b"\nPrevious version.  "
    note = record(manifest, "observation", "note-a")
    assert note["disposition"] == "evidence"
    assert content(archive, note, ".md") == b"A unique observation."
    assert b"fact-a" in content(archive, note, ".json")
    assert b"ERASED" not in content(archive, note, ".json")
    assert record(manifest, "memory", "gone-a")["disposition"] == "excluded"
    assert record(manifest, "world", "fact-a")["disposition"] == "rebuild"
    assert record(manifest, "passage", "file:0")["disposition"] == "rebuild"
    assert content(archive, record(manifest, "knowledge_document", "file"), ".bin") == source.file
    assert content(archive, record(manifest, "attachment", "page-1:art"), ".bin") == source.attachment
    assert all(b"SENSITIVE" not in path.read_bytes() for path in archive.rglob("*") if path.is_file())
    changed = next(archive.glob("payloads/evidence/*.md"))
    changed.write_bytes(b"changed")
    with pytest.raises(SourceError, match="archive_digest_mismatch"):
        verify_archive(archive)


def test_resume_verifies_fresh_records_and_reuses_files(tmp_path):
    source = Fixture(tmp_path)

    def interrupt(path):
        if path.endswith("/documents/page-2"):
            raise KeyboardInterrupt

    source.failure = interrupt
    with pytest.raises(KeyboardInterrupt):
        source.export()
    archive = tmp_path / "archive"
    assert not (archive / "manifest.json").exists()
    original = next(archive.glob("payloads/original/*.md"))
    inode = original.stat().st_ino
    source.failure = None
    assert source.export() == source.export("fresh")
    assert original.stat().st_ino == inode
    assert source.calls.count("/v1/default/banks/hegemone-project-10/documents/page-1") > 3


def test_revocation_removes_prior_partial_payload_and_dependents(tmp_path):
    source = Fixture(tmp_path)

    def interrupt(path):
        if path.endswith("/memories/note-a/history"):
            raise KeyboardInterrupt

    source.failure = interrupt
    with pytest.raises(KeyboardInterrupt):
        source.export()
    source.failure = None
    source.config["exclude"].append(["betonning", "", "page", "2", "deleted"])
    source.config["exclude"].append(["memory_bank", source.bank, "memory", "fact-a", "access_revoked"])
    source.calls.clear()
    manifest = source.export()
    archive = tmp_path / "archive"
    assert record(manifest, "page", "2")["disposition"] == "excluded"
    assert record(manifest, "revision", "7")["disposition"] == "excluded"
    assert record(manifest, "memory", "note-a")["disposition"] == "excluded"
    assert not any(path.endswith(("/documents/page-2", "/documents/revision-7", "/memories/note-a"))
                   for path in source.calls)
    assert all(b"Previous version." not in path.read_bytes() for path in archive.rglob("*") if path.is_file())


@pytest.mark.parametrize("body", ["Edited in the fictional dashboard.", ""])
def test_dashboard_change_is_reviewable_and_blocks_transfer(tmp_path, body):
    source = Fixture(tmp_path)
    source.docs[source.bank]["page-2"].update(original_text=body,
                                               document_metadata=None)
    manifest = source.export()
    archive = tmp_path / "archive"
    assert verify_archive(archive)["status"] == "blocked"
    assert record(manifest, "page", "2")["disposition"] == "review"
    entry = record(manifest, "document", "page-2")
    assert entry["disposition"] == "review"
    assert content(archive, entry, ".md") == body.encode()
    assert {e["code"] for e in manifest["errors"]} == {"metadata_conflict"}


@pytest.mark.parametrize("failure,expected", [("missing_page", "pagination_incomplete"),
                                             ("duplicate", "duplicate_or_invalid_key"),
                                             ("missing_source", "not_found_ambiguous")])
def test_unreadable_or_unaccounted_source_blocks_seal(tmp_path, failure, expected):
    source = Fixture(tmp_path)
    source.skip_page = failure == "missing_page"
    source.duplicates = failure == "duplicate"
    if failure == "missing_source":
        source.failure = lambda p: httpx.Response(404, text="PRIVATE URL AND TEXT") if p.endswith("/documents/page-2") else None
    with pytest.raises(SourceError, match="incomplete_source"):
        source.export()
    archive = tmp_path / "archive"
    assert not (archive / "manifest.json").exists()
    errors = (archive / "errors.json").read_bytes()
    assert expected.encode() in errors
    assert b"PRIVATE URL AND TEXT" not in errors


def test_detects_movement_between_passes_and_discards_old_bytes(tmp_path):
    source = Fixture(tmp_path)
    passes = 0

    def change(path):
        nonlocal passes
        if path == "/version":
            passes += 1
            if passes == 2:
                source.docs[source.bank]["page-2"]["original_text"] = "Source moved during verification."

    source.failure = change
    with pytest.raises(SourceError, match="source_changed"):
        source.export()
    assert not (tmp_path / "archive" / "payloads").exists()
    assert b"source_changed" in (tmp_path / "archive" / "errors.json").read_bytes()
    assert source.export()["status"] == "blocked"


def test_unmapped_unknown_and_pending_have_explicit_dispositions(tmp_path):
    source = Fixture(tmp_path)
    source.extra_banks = ["other-tenant"]
    source.unlinked = [{"id": "unknown", "fact_type": "unknown", "text": "Review me."}]
    source.queued = [{"id": "job", "task_type": "retain", "status": "pending", "error_message": "PRIVATE PAYLOAD"}]
    manifest = source.export(evidence=False)
    assert manifest["status"] == "blocked"
    assert record(manifest, "bank", "other-tenant")["reason"] == "ownership_unknown"
    assert record(manifest, "memory", "unknown")["disposition"] == "review"
    assert record(manifest, "operation", "job")["disposition"] == "status"
    assert {e["code"] for e in manifest["errors"]} == {"local_delivery_unverified", "pending_write"}
    assert b"PRIVATE PAYLOAD" not in (tmp_path / "archive" / "errors.json").read_bytes()


def test_dashboard_only_source_model_directive_and_page(tmp_path):
    source = Fixture(tmp_path)
    source.docs[source.bank]["outside-wiki"] = {
        "id": "outside-wiki", "bank_id": source.bank, "original_text": "Dashboard-only note.",
        "updated_at": "2025-02-01", "document_metadata": {"author": "person"},
    }
    source.config["approve"] += [["memory_bank", source.bank, kind, source_id] for kind, source_id in [
        ("document", "outside-wiki"), ("mental_model", "model"), ("provider_page", "provider-page"),
        ("directive", "directive")]]
    root = "/v1/default/banks/" + source.bank
    model = {"id": "model", "bank_id": source.bank, "content": "Model output", "source_query": "What changed?"}
    directive = {"id": "directive", "bank_id": source.bank, "content": "Fictional provider directive",
                 "is_active": False}

    def supplement(req, field, row):
        offset, limit = int(req.url.params["offset"]), int(req.url.params["limit"])
        return httpx.Response(200, json={field: [row] if offset == 0 else [], "total": 1,
                                         "offset": offset, "limit": limit})

    # Extend the fixture at the transport boundary so the request parameters
    # remain visible when asserting that inactive directives are included.
    class SupplementalFixture(Fixture):
        def dispatch(self, req):
            path = req.url.path
            if path == root + "/mental-models":
                return supplement(req, "items", model)
            if path == root + "/mental-models/model":
                return httpx.Response(200, json=model)
            if path == root + "/mental-models/model/history":
                return httpx.Response(200, json=[{"changed_at": "2025-02-01", "previous_content": "ERASED"}])
            if path == root + "/directives":
                assert req.url.params["active_only"] == "false"
                return supplement(req, "items", directive)
            if path == root + "/pages/tree":
                return httpx.Response(200, json={"roots": [{"id": "provider-page", "kind": "page",
                                                            "parent_id": None, "mental_model_id": "model"}]})
            if path == root + "/pages/provider-page":
                return httpx.Response(200, json={"id": "provider-page", "markdown": "Rendered provider page"})
            return super().dispatch(req)

    fixture = SupplementalFixture(tmp_path)
    fixture.config = source.config
    fixture.docs = source.docs
    result = fixture.export()
    archive = tmp_path / "archive"
    assert result["status"] == "verified"
    assert content(archive, record(result, "document", "outside-wiki"), ".md") == b"Dashboard-only note."
    assert b"ERASED" not in content(archive, record(result, "mental_model", "model"), ".json")
    assert b"model" in content(archive, record(result, "provider_page", "provider-page"), ".json")
    assert content(archive, record(result, "directive", "directive"), ".md") == b"Fictional provider directive"


def test_provider_free_legacy_sources(tmp_path):
    source = Fixture(tmp_path)
    source.config.update(banks=[], approve=[])
    delivery = json.loads(source.evidence.read_bytes())
    delivery["provider_absent"] = True
    source.evidence.write_bytes(encoded(delivery))
    result = source.export(has_provider=False)
    assert result["status"] == "verified"
    assert record(result, "revision", "7")["disposition"] == "original"
    assert not any(path.startswith("/v1/") or path == "/version" for path in source.calls)
