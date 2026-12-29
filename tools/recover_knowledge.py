"""Rehearse knowledge transfer in a stopped, disposable installation copy."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3

import httpx

from betonning import credential_policy, db, hindsight, hindsight_tickets
from betonning.repo import users
from betonning.repo import wiki_migration as repo

if __package__:
    from . import archive_knowledge as archive
    from .knowledge_archive_sources import SourceError, read, require
else:
    import archive_knowledge as archive
    from knowledge_archive_sources import SourceError, read, require


def read_pin(workspace):
    path = workspace / "review.json"
    archive.safe_stat(path)
    review = archive.read_json(path)
    require(set(review) == {"installation", "tenant", "manifest_sha256", "reviews", "writers_paused"}
            and review["writers_paused"] is True, "trial_writers_must_be_paused")
    fields = ("installation", "tenant", "manifest_sha256")
    pin = tuple(review[field] for field in fields)
    require(all(isinstance(value, str) and value for value in pin)
            and re.fullmatch(r"[a-f0-9]{64}", pin[2]), "invalid_recovery_pin")
    return pin, review["reviews"]


def reviewed_records(root, manifest, decisions):
    allowed = {"archive", "keep_local", "accept_dashboard"}
    by_key = {}
    for entry in decisions:
        key = tuple(entry["source_key"])
        require(len(key) == 4 and key not in by_key and entry["action"] in allowed
                and isinstance(entry["reason"], str) and entry["reason"].strip(), "invalid_review")
        by_key[key] = entry
    rows = {False: {}, True: {}}
    report = []
    replaced = {}
    revisions = set()
    slugs = set()
    seen = set()
    for rec in manifest["records"]:
        key = tuple(rec["source_key"])
        require(len(key) == 4 and key not in seen, "duplicate_recovery_record")
        seen.add(key)
        kind, disposition = rec["record_type"], rec["disposition"]
        managed = key[0] == "betonning" and kind in {"page", "revision"}
        decision = by_key.pop(key, None)
        target = disposition
        if disposition == "review":
            require(decision is not None, "unreviewed_archive_record")
            target = decision["action"]
            if managed:
                require(target in {"keep_local", "accept_dashboard"} and rec["reason"] == "metadata_conflict",
                        "unresolved_managed_conflict")
            else:
                require(target == "archive", "review_source_must_stay_private")
        else:
            require(decision is None and disposition != "error", "invalid_archive_disposition")
        if managed and target in {"original", "keep_local", "accept_dashboard"}:
            history = kind == "revision"
            identifier = int(key[3])
            files = {Path(path).suffix: (path, info) for path, info in rec["files"].items()}
            require(set(files) == {".json", ".md"}, "missing_managed_payload")
            material = {}
            for suffix, (path, info) in files.items():
                filename = root / "payloads" / path
                archive.safe_stat(filename)
                material[suffix] = filename.read_bytes()
                require(archive.digest(material[suffix]) == info["sha256"], "archive_digest_mismatch")
            payload = json.loads(material[".json"])
            payload["body_md"] = material[".md"].decode()
            require(payload["id"] == identifier and key[1:3] == ("", kind)
                    and identifier > 0 and identifier not in rows[history], "invalid_managed_identity")
            old_digest = None
            if target == "accept_dashboard":
                old_digest = decision["previous_body_sha256"]
                require(not history and re.fullmatch(r"[a-f0-9]{64}", old_digest),
                        "invalid_dashboard_decision")
                replaced[identifier] = old_digest
            if history:
                revisions.add((payload["page_id"], archive.digest(material[".md"])))
            else:
                slug = rec["project_id"], payload["slug"]
                require(slug not in slugs, "conflicting_managed_slug")
                slugs.add(slug)
            rows[history][identifier] = rec["scope"], rec["project_id"], payload, old_digest
            target = "local"
        elif not managed and (target in {"original", "evidence", "linked", "archive"}):
            target = "private_archive"
        report.append({"source_key": list(key), "target": target,
                       "reason": decision["reason"] if decision else rec["reason"]})
    require(not by_key, "review_does_not_match_archive")
    require(all((page_id, checksum) in revisions for page_id, checksum in replaced.items()),
            "previous_dashboard_body_unavailable")
    for scope, project, revision, _ in rows[True].values():
        parent = rows[False].get(revision["page_id"])
        require(parent is not None and parent[:2] == (scope, project), "revision_parent_mismatch")
    for error in manifest["errors"]:
        key = (error["bank_kind"], error["bank_id"], "document", error["record"])
        knowledge_key = (key[0], key[1], "knowledge_document", key[3])
        require(error["code"] == "metadata_conflict" and (key in seen or knowledge_key in seen),
                "archive_has_unresolved_errors")
    return rows, report


def comparable(manifest):
    # Transport batch size does not change collection coverage.
    return {**manifest, "collections": [
        {key: value for key, value in collection.items() if key != "pages"}
        for collection in manifest["collections"]
    ]}


def fresh_sources(conn, manifest, app, provider, policy_path, evidence_path):
    policy = archive.policy_file(policy_path)
    projects = repo.recovery_projects(conn)
    scheme, _, key = app.headers.get("Authorization", "").partition(" ")
    actor = users.get_by_api_key(conn, key) if scheme.lower() == "bearer" and key else None
    require(actor is not None and credential_policy.projects(actor) is None
            and "read" in credential_policy.scopes(actor)
            and read(app, "me")["id"] == actor["id"], "source_credential_not_bound_to_copy")

    def app_projects():
        return {str(row["id"]): (row["key"], row["archived_at"])
                for row in read(app, "projects", archived="true")}

    require({project: row[0] for project, row in projects.items()} == manifest["project_scopes"]
            and app_projects() == projects, "installation_project_mismatch")
    fresh = archive.source_pass(app, provider, policy, evidence_path, 20).result()
    require(comparable(fresh) == comparable(manifest) and app_projects() == projects
            and archive.policy_file(policy_path) == policy, "source_changed_or_access_lost")


def recover(workspace, action, *, root=None, app=None, provider=None, policy=None, evidence=None):
    workspace = archive.secure_directory(workspace)
    database = workspace / "trial.sqlite3"
    archive.safe_stat(database)
    pin, decisions = read_pin(workspace)
    with ExitStack() as stack:
        # The stopped copy normally has no delivery workers. Acquire their locks
        # so a stray process cannot already be applying a queued remote write.
        lock = stack.enter_context((workspace / "trial.sqlite3.hindsight.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stack.enter_context(hindsight_tickets.delivery_lock(database))
        conn = stack.enter_context(closing(db.connect(database)))
        if action in {"return-offline", "resume-local"}:
            require(not hindsight.enabled(), "return_requires_provider_disabled")
            return {"phase": repo.recovery_return(conn, pin, to_local=action == "resume-local")}
        manifest = archive.verify_archive(root)
        require((manifest["installation"], manifest["tenant"], archive.digest(archive.encoded(manifest))) == pin,
                "archive_installation_or_digest_mismatch")
        rows, records = reviewed_records(root, manifest, decisions)

        def verify():
            fresh_sources(conn, manifest, app, provider, policy, evidence)
            for record, entry in zip(records, manifest["records"], strict=True):
                if entry["record_type"] == "ticket_copy" and entry["disposition"] == "rebuild":
                    item_id = int(entry["source_key"][3].removeprefix("ticket-"))
                    ref = repo.recovery_ticket_ref(conn, entry["project_id"], item_id)
                    record.update(target="current_ticket" if ref else "ticket_not_eligible", ticket_ref=ref)
            return records

        phase, records = repo.recover_local(conn, rows, pin=pin, dry_run=action == "rehearse", verify=verify)
        return {"phase": phase, "manifest_sha256": pin[2], "pages": len(rows[False]),
                "revisions": len(rows[True]), "records": records}


def loopback_origin(value):
    from urllib.parse import urlsplit

    origin = urlsplit(value)
    require(origin.scheme in {"http", "https"} and origin.hostname in {"localhost", "127.0.0.1", "::1"}
            and not (origin.username or origin.password or origin.query or origin.fragment
                     or origin.path not in ("", "/")), "recovery_requires_loopback_origin")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    subcommands = parser.add_subparsers(dest="action", required=True)
    for action in ("rehearse", "activate"):
        command = subcommands.add_parser(action)
        command.add_argument("archive", type=Path)
        command.add_argument("--source", required=True)
        command.add_argument("--provider")
        command.add_argument("--policy", type=Path, required=True)
        command.add_argument("--local-evidence", type=Path, required=True)
    subcommands.add_parser("return-offline")
    subcommands.add_parser("resume-local")
    args = parser.parse_args()
    try:
        with ExitStack() as stack:
            options = {}
            if args.action in {"rehearse", "activate"}:
                source = loopback_origin(args.source)
                provider = loopback_origin(args.provider) if args.provider else None
                key = os.environ.get("HEGEMONE_TRIAL_API_KEY")
                require(bool(key), "trial_credential_required")
                app = stack.enter_context(httpx.Client(
                    base_url=source.rstrip("/") + "/api/v1/", trust_env=False, timeout=60,
                    headers={"Authorization": f"Bearer {key}"},
                ))
                remote = None
                if provider:
                    token = os.environ.get("HEGEMONE_TRIAL_PROVIDER_KEY")
                    remote = stack.enter_context(httpx.Client(
                        base_url=provider, trust_env=False, timeout=60,
                        headers={"Authorization": f"Bearer {token}"} if token else {},
                    ))
                options.update(root=args.archive, app=app, provider=remote,
                               policy=args.policy, evidence=args.local_evidence)
            result = recover(args.workspace, args.action, **options)
        # The report can contain private source IDs and review reasoning.
        # Write it only in the private workspace. A retry can reissue the saved report.
        if "records" in result:
            workspace = archive.secure_directory(args.workspace)
            archive.atomic_write(workspace / "recovery-report.json", archive.encoded(result))
            archive.sync_directory(workspace)
        print(json.dumps({key: value for key, value in result.items() if key != "records"}))
        return 0
    except SourceError as exc:
        print(json.dumps({"error": exc.code}))
    except repo.RecoveryError as exc:
        print(json.dumps({"error": str(exc)}))
    except KeyboardInterrupt:
        return 130
    except (OSError, sqlite3.Error, httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"error": type(exc).__name__}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
