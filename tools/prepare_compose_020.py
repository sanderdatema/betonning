"""Prepare the stopped stock Compose 0.2.0 app copy for its one-time upgrade."""

import argparse
from contextlib import closing, contextmanager
import importlib
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

import httpx


def sqlite_copy(source, destination):
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original,
        closing(sqlite3.connect(destination)) as copy,
    ):
        original.backup(copy)


@contextmanager
def archive_reader(transfer, directory, app_copy, provider, port):
    log = directory.parent / "reader.log"
    env = {
        **os.environ,
        "HEGEMONE_HINDSIGHT_URL": provider,
        "HEGEMONE_ATTACHMENTS_DIR": str(app_copy / "attachments"),
    }
    origin = f"http://127.0.0.1:{port}"
    with log.open("w") as output, subprocess.Popen(
        [sys.executable, str(transfer / "tools/serve_knowledge_archive.py"),
         str(directory), "--port", str(port)],
        cwd=transfer, env=env, stdout=output, stderr=subprocess.STDOUT,
    ) as reader, httpx.Client(base_url=origin, trust_env=False, timeout=1.0) as health:
        try:
            for _ in range(80):
                if reader.poll() is not None:
                    break
                try:
                    if health.get("/health").status_code == 200 and reader.poll() is None:
                        # Bind failure can race with a response from an unrelated listener.
                        # Wait for the child to confirm that its own listener has started.
                        if "Uvicorn running on" in log.read_text():
                            break
                except httpx.HTTPError:
                    pass
                time.sleep(0.25)
            else:
                raise ValueError("archive reader unavailable")
            if reader.poll() is not None:
                raise ValueError("archive reader stopped")
            yield origin
        finally:
            reader.terminate()
            try:
                reader.wait(timeout=10)
            except subprocess.TimeoutExpired:
                reader.kill()
                reader.wait()


def delivery_counts(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("""
            SELECT (SELECT count(*) FROM hindsight_outbox),
                   (SELECT count(*) FROM hindsight_ticket_feed) +
                       (SELECT count(*) FROM hindsight_ticket_sources
                        WHERE generation != delivered OR attempts != 0),
                   (SELECT count(*) FROM wiki_proposals WHERE status = 'pending')
        """).fetchone()


def stock_policy(archive, sources, app, provider):
    policy = {"installation": str(uuid4()), "tenant": "stock-compose",
              "banks": [], "approve": [], "exclude": []}
    inventory = sources.Source(app, provider, policy, 20, archive.Manifest(policy))
    inventory.app_inventory()
    candidates = {}
    for project in (None, *inventory.projects):
        scope = "global" if project is None else "project"
        for history in (False, True):
            bank = sources.managed_bank(project, history)
            candidates[bank] = {"family": "memory_bank", "id": bank, "project_id": project,
                                "scope": scope + ("_history" if history else "")}
    for (bank, document), (_, kind, _) in inventory.managed.items():
        if kind == "page":
            candidates[bank].setdefault("anchor", document)

    for entry in inventory.pages("/v1/default/banks", "banks", "bank_id"):
        bank = entry["bank_id"]
        archive.require(bank in candidates, "unrecognized_stock_bank")
        policy["banks"].append(candidates[bank])
    return policy


def replacement_copy(app_copy, trial, job):
    database_files = {"hegemone.db", "hegemone.db-wal", "hegemone.db-shm"}
    staging = job / "replacement-staging"
    shutil.copytree(
        app_copy, staging,
        ignore=lambda path, names: database_files.intersection(names) if Path(path) == app_copy else (),
    )
    sqlite_copy(trial / "trial.sqlite3", staging / "hegemone.db")
    staging.rename(job / "replacement")


def prepare(args, archive, recovery, sources):
    app_copy = args.app_copy.resolve()
    job = args.output.resolve()
    if job.is_relative_to(app_copy):
        raise ValueError("use an output directory separate from the app copy")
    if any((path / ".git").exists() for root in (app_copy, job) for path in (root, *root.parents)):
        raise ValueError("use private directories outside Git")
    job.mkdir(mode=0o700)
    database = app_copy / "hegemone.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        archive.require(db.execute("PRAGMA user_version").fetchone()[0] == 83, "stock_schema_83_required")
    source = job / "source"
    trial = job / "trial"
    source.mkdir(mode=0o700)
    trial.mkdir(mode=0o700)
    sqlite_copy(database, source / "source.sqlite3")
    provider_url = recovery.loopback_origin(args.provider)
    with archive_reader(args.transfer, source, app_copy, provider_url, args.port) as origin:
        sqlite_copy(source / "source.sqlite3", trial / "trial.sqlite3")
        counts = dict(zip(archive.LOCAL_QUEUES, delivery_counts(trial / "trial.sqlite3"), strict=True))
        archive.require(not any(counts.values()), "pending_delivery_or_proposal")
        with archive.source_client(origin) as app, archive.provider_client(provider_url) as provider:
            policy = stock_policy(archive, sources, app, provider)
            identity = {key: policy[key] for key in ("installation", "tenant")}
            policy_path = job / "policy.json"
            evidence = job / "evidence.json"
            archive.atomic_write(policy_path, archive.encoded(policy))
            archive.atomic_write(evidence, archive.encoded({
                "installation": policy["installation"], "sources_quiesced": True,
                "provider_absent": False, "evidence_id": policy["installation"], "counts": counts,
            }))
            root = job / "transfer"
            manifest = archive.run_export(root, app, provider, policy_path, evidence, 20)
            archive.require(manifest["status"] == "verified", "transfer_requires_owner_review")
            archive.atomic_write(trial / "review.json", archive.encoded({
                **identity, "manifest_sha256": archive.digest(archive.encoded(manifest)),
                "writers_paused": True, "reviews": [],
            }))
            options = {"root": root, "app": app, "provider": provider,
                       "policy": policy_path, "evidence": evidence}
            recovery.recover(trial, "rehearse", **options)
            result = recovery.recover(trial, "activate", **options)
            archive.atomic_write(trial / "recovery-report.json", archive.encoded(result))
    replacement_copy(app_copy, trial, job)
    print(f"Verified stopped replacement. Pages: {result['pages']}. Revisions: {result['revisions']}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transfer", required=True, type=Path, help="Verified pinned release asset directory")
    parser.add_argument("--app-copy", required=True, type=Path, help="Extracted cold app backup")
    parser.add_argument("--provider", required=True, help="Verified cold Hindsight API on loopback")
    parser.add_argument("--output", required=True, type=Path, help="New private directory outside Git")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--stock-sources-confirmed", action="store_true", required=True,
                        help="Owner confirmed the quiet window and stock Compose source scope")
    args = parser.parse_args()
    args.transfer = args.transfer.resolve()
    if not os.environ.get("BETONNING_API_KEY"):
        parser.exit(1, "Supply the old installation's unrestricted read key privately.\n")
    os.umask(0o077)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sys.path.insert(0, str(args.transfer / "tools"))
    archive = importlib.import_module("archive_knowledge")
    recovery = importlib.import_module("recover_knowledge")
    sources = importlib.import_module("knowledge_archive_sources")
    try:
        prepare(args, archive, recovery, sources)
    except sources.SourceError as exc:
        parser.exit(1, f"Transfer stopped ({exc.code}). Keep the original stack and backups.\n")
    except (OSError, sqlite3.Error, httpx.HTTPError, ValueError, TypeError, KeyError, recovery.repo.RecoveryError):
        parser.exit(1, "Transfer stopped. Keep the original stack and backups and use the full guide.\n")


if __name__ == "__main__":
    main()
