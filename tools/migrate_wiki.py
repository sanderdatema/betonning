"""Export a complete legacy wiki or import a verified snapshot into Hindsight.

Keep the export outside the checkout. The tool uses only application APIs.
Re-export and compare the digest after suspending legacy writes for cutover.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx


def fingerprint(value) -> str:
    content = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def source_client(base: str) -> httpx.Client:
    url = urlsplit(base)
    if url.scheme != "https" and not (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}):
        raise ValueError("Use HTTPS or a loopback tunnel for the source.")
    if url.username or url.password or url.query or url.fragment:
        raise ValueError("Unexpected source URL components.")
    key = os.getenv("BETONNING_API_KEY") or os.getenv("HEGEMONE_API_KEY")
    if not key:
        cfg = Path(os.getenv("BETONNING_CONFIG", "~/.config/betonning/config.json")).expanduser()
        key = json.loads(cfg.read_text())["api_key"]
    return httpx.Client(base_url=base.rstrip("/") + "/api/v1/", trust_env=False, timeout=60,
                        headers={"Authorization": "Bearer " + key})


def request(client, method, path, **kwargs):
    for attempt in range(6):
        response = client.request(method, path, **kwargs)
        if response.status_code != 429 or attempt == 5:
            break
        delay = int(response.headers.get("Retry-After", "5"))
        if delay > 3600:
            response.raise_for_status()
        time.sleep(max(1, delay))
    response.raise_for_status()
    return response


def bulk_documents(get):
    docs = []
    for history in (False, True):
        after = 0
        while True:
            part = get(f"wiki-migration/export?history={str(history).lower()}&after={after}")
            if not part:
                break
            for entry in part:
                identifier = entry["row"]["id"]
                if entry["history"] is not history or identifier <= after:
                    raise ValueError("Invalid export cursor.")
                docs.append(entry)
                after = identifier
    return docs


def export_wiki(client) -> list:
    def get(path):
        return request(client, "GET", path).json()

    policy = get("me")["credential_policy"]
    if policy["projects"] is not None or "read" not in policy["scopes"]:
        raise ValueError("A read credential covering all projects is required.")
    scopes = {"global": None}
    for p in get("projects?archived=true"):
        if p["key"] in scopes:
            raise ValueError("Ambiguous project scope.")
        scopes[p["key"]] = p["id"]
    entries = get("wiki/index")
    if any(e["scope"] not in scopes for e in entries):
        raise ValueError("Wiki index contains an unknown project.")
    try:
        documents = bulk_documents(get)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404 or not exc.request.url.path.endswith("/wiki-migration/export"):
            raise
    else:
        expected = {(e["scope"], e["slug"], e["title"]) for e in entries}
        actual = {(e["scope"], e["row"]["slug"], e["row"]["title"]) for e in documents if not e["history"]}
        if expected != actual or entries != get("wiki/index"):
            raise ValueError("Source index changed; repeat export.")
        if any(scopes[e["scope"]] != e["project_id"] for e in documents):
            raise ValueError("Source scope mismatch.")
        return documents
    documents = []
    for scope, project_id in sorted(scopes.items()):
        path = "wiki" if project_id is None else f"projects/{quote(scope, safe='')}/wiki"
        indexed = {e["slug"]: e["title"] for e in entries if e["scope"] == scope}
        listed = {p["slug"]: p for p in get(path)}
        for slug, title in sorted(indexed.items()):
            page_path = f"{path}/{quote(slug, safe='')}"
            page = listed.get(slug) or get(page_path)
            if page["project_id"] != project_id or page["slug"] != slug or page["title"] != title:
                raise ValueError("Source index changed or page scope mismatched; repeat export.")
            digest = hashlib.sha256((page["title"] + "\0" + page["body_md"]).encode()).hexdigest()
            if page["revision"] != digest:
                raise ValueError("Page revision verification failed.")
            documents.append({"scope": scope, "project_id": project_id, "history": False, "row": page})
            revisions = get(page_path + "/revisions")
            for meta in sorted(revisions, key=lambda r: r["id"]):
                rev = get(page_path + f"/revisions/{meta['id']}")["revision"]
                if rev["page_id"] != page["id"] or any(rev[k] != v for k, v in meta.items()):
                    raise ValueError("Source revision identity mismatch.")
                documents.append({"scope": scope, "project_id": project_id, "history": True, "row": rev})
        if set(listed).difference(indexed):
            raise ValueError("Source page inventory changed; repeat export.")
    if entries != get("wiki/index"):
        raise ValueError("Wiki index changed during export; repeat export.")
    return documents


def save_snapshot(path, docs):
    if path.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Store private snapshots outside the source checkout.")
    docs = sorted(docs, key=lambda d: (d["history"], d["row"]["id"]))
    summary = summarize(docs)
    payload = {"version": 1, "manifest": summary, "documents": docs}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        try:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, path)  # Keep existing snapshots intact.
        finally:
            Path(f.name).unlink(missing_ok=True)
    return summary


def summarize(docs):
    summaries = {}
    for entry in docs:
        scope = summaries.setdefault(entry["scope"], {"pages": 0, "revisions": 0, "hashes": {}})
        row = entry["row"]
        kind = "revisions" if entry["history"] else "pages"
        key = f"{kind}/{row['id']}"
        if key in scope["hashes"]:
            raise ValueError("Duplicate source document.")
        scope["hashes"][key] = hashlib.sha256(row["body_md"].encode()).hexdigest()
        scope[kind] += 1
    return {"sha256": fingerprint(docs), "scopes": summaries}


def load_snapshot(path):
    payload = json.loads(path.read_text(encoding="utf-8"))
    docs = payload["documents"]
    if payload["version"] != 1 or summarize(docs) != payload["manifest"]:
        raise ValueError("Snapshot manifest mismatch.")
    pages = {d["row"]["id"]: (d["scope"], d["row"]["project_id"]) for d in docs if not d["history"]}
    for d in docs:
        row = d["row"]
        scope = (d["scope"], d["project_id"])
        parent = row["page_id"] if d["history"] else row["id"]
        if pages[parent] != scope or (scope[0] == "global") != (scope[1] is None):
            raise ValueError("Snapshot scope mismatch.")
    return docs


def transfer(docs, *, verify_only, previous=()):
    from betonning import hindsight

    def identity(entry):
        return (entry["project_id"], entry["history"], entry["row"]["id"])

    old = {identity(e): e["row"] for e in previous}
    active = {identity(e) for e in docs}
    # Reconcile only documents this installation demonstrably exported before.
    # Remove old visibility before publishing a document in another scope.
    for project_id, history, identifier in old.keys() - active:
        prior = old[(project_id, history, identifier)]
        bank = hindsight.bank_id(project_id, history=history)
        document = hindsight.document_id(prior, history=history)
        remote = hindsight.read_document(bank, document)
        if remote is None:
            continue
        if remote != prior or verify_only:
            raise ValueError(f"Former document still present or changed: {bank}/{document}.")
        hindsight.delete_document(bank, document)
        if hindsight.read_document(bank, document) is not None:
            raise ValueError(f"Former document still present: {bank}/{document}.")
    banks = set()
    for index, entry in enumerate(docs, start=1):
        row = entry["row"]
        history = entry["history"]
        bank = hindsight.bank_id(entry["project_id"], history=history)
        identifier = hindsight.document_id(row, history=history)
        if not verify_only and bank not in banks:
            hindsight.ensure_bank(bank)
            banks.add(bank)
        original = hindsight.read_document(bank, identifier)
        if original != row and not verify_only and (
            original is None or original == old.get(identity(entry))
        ):
            hindsight.write_document(bank, identifier, row)
            original = hindsight.read_document(bank, identifier)
        if original != row:
            raise ValueError(f"Remote document differs: {bank}/{identifier}.")
        if index % 100 == 0:
            print(f"Verified {index}/{len(docs)} documents", flush=True)
    print(f"Verified all {len(docs)} documents.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("--source", required=True, help="Source origin, through HTTPS or a local tunnel")
    export.add_argument("snapshot", type=Path)
    for action in ("import", "verify"):
        command = commands.add_parser(action)
        command.add_argument("snapshot", type=Path)
        command.add_argument("--previous", type=Path, help="Prior verified snapshot of this installation for an incremental transfer")
    for action in ("finalize", "rehydrate"):
        command = commands.add_parser(action, help="Run during a write pause with unrestricted admin and memory:write access")
        command.add_argument("--source", required=True)
        command.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    if args.command in {"finalize", "rehydrate"}:
        docs = load_snapshot(args.snapshot)
        with source_client(args.source) as client:
            current = sorted(export_wiki(client), key=lambda d: (d["history"], d["row"]["id"]))
            if fingerprint(current) != fingerprint(docs):
                raise ValueError("Installation differs from the snapshot. Export the current state first.")
            for i in range(0, len(docs), 20):
                rows = [{"history": d["history"], "id": d["row"]["id"],
                         "sha256": hashlib.sha256(d["row"]["body_md"].encode()).hexdigest()}
                        for d in docs[i:i + 20]]
                reply = request(client, "POST", f"wiki-migration/{args.command}", json=rows)
                if reply.json()["verified"] != len(rows):
                    raise ValueError("Incomplete batch.")
            print(f"{args.command}: verified {len(docs)} rows.")
        return
    if args.command != "export":
        previous = load_snapshot(args.previous) if args.previous else ()
        transfer(load_snapshot(args.snapshot), verify_only=args.command == "verify", previous=previous)
        return
    with source_client(args.source) as client:
        docs = export_wiki(client)
    summary = save_snapshot(args.snapshot, docs)
    print(f"Exported {len(docs)} documents across {len(summary['scopes'])} scopes; sha256={summary['sha256']}")


if __name__ == "__main__":
    main()
