"""Build or verify a private, independently readable knowledge archive."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import httpx

if __package__:
    from .knowledge_archive_sources import Source, SourceError, ident, key, require
    from .migrate_wiki import source_client
else:
    from knowledge_archive_sources import Source, SourceError, ident, key, require
    from migrate_wiki import source_client


VERSION = 1
DISPOSITIONS = {"original", "linked", "rebuild", "evidence", "review", "excluded", "status", "error"}
FAMILIES = {"betonning", "memory_bank", "knowledge_bank"}
LOCAL_QUEUES = ("wiki_outbox", "ticket_deliveries", "pending_proposals")


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    def no_duplicates(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate_json_key")
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_duplicates)


def policy_file(path):
    data = read_json(path)
    require(set(data) == {"installation", "tenant", "banks", "approve", "exclude"}, "invalid_policy")
    for field in ("installation", "tenant"):
        require(isinstance(data[field], str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", data[field]),
                "invalid_installation_label")
    banks = set()
    for row in data["banks"]:
        family, bank = row["family"], row["id"]
        require(set(row) <= {"family", "id", "scope", "project_id", "anchor"}
                and family in {"memory_bank", "knowledge_bank"} and isinstance(bank, str) and bank
                and (family, bank) not in banks, "invalid_bank_policy")
        require(row["project_id"] is None or type(row["project_id"]) is int and row["project_id"] > 0,
                "invalid_bank_policy")
        if "anchor" in row:
            require(family == "memory_bank" and isinstance(row["anchor"], str)
                    and re.fullmatch(r"page-[0-9]+", row["anchor"]), "invalid_bank_anchor")
        banks.add((family, bank))
    decisions = set()
    for action, size in (("exclude", 5), ("approve", 4)):
        for row in data[action]:
            require(isinstance(row, list) and len(row) == size and all(isinstance(v, str) for v in row)
                    and row[0] in FAMILIES and row[2] and row[3]
                    and (row[0] == "betonning") == (row[1] == "") and tuple(row[:4]) not in decisions,
                    "invalid_record_policy")
            if action == "exclude":
                require(row[4] in {"deleted", "access_revoked"}, "invalid_exclusion_reason")
            else:
                require(tuple(row[:2]) in banks and row[2] in {"document", "knowledge_document",
                                                              "mental_model", "provider_page", "directive"},
                        "invalid_record_approval")
            decisions.add(tuple(row[:4]))
    return data


def local_delivery(path, policy, sink, *, has_provider):
    """The older app has no complete read API for the three local queues."""
    identity = ident("betonning")
    if path is None:
        sink.problem(identity, "local_delivery", SourceError("local_delivery_unverified"))
        return
    try:
        evidence = read_json(path)
        require(set(evidence) == {"installation", "sources_quiesced", "provider_absent", "evidence_id", "counts"}
                and evidence["installation"] == policy["installation"]
                and evidence["sources_quiesced"] is True
                and evidence["provider_absent"] is (not has_provider)
                and isinstance(evidence["evidence_id"], str)
                and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", evidence["evidence_id"])
                and set(evidence["counts"]) == set(LOCAL_QUEUES), "invalid_local_delivery_evidence")
        for queue in LOCAL_QUEUES:
            count = evidence["counts"][queue]
            require(type(count) is int and count >= 0, "invalid_local_delivery_evidence")
            sink.coverage(identity, queue, count)
            if count:
                sink.problem(identity, queue, SourceError("pending_write"))
        sink.delivery = evidence["evidence_id"]
        return evidence["counts"]["pending_proposals"]
    except (OSError, ValueError, TypeError, KeyError, SourceError):
        sink.problem(identity, "local_delivery", SourceError("invalid_local_delivery_evidence"))


def secure_directory(root, *, create=False):
    require(not root.is_symlink(), "unsafe_archive_entry")
    root = root.resolve()
    require(not any((p / ".git").exists() for p in (root, *root.parents)),
            "archive_must_be_outside_git")
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    file_stat = root.stat()
    require(stat.S_ISDIR(file_stat.st_mode) and file_stat.st_uid == os.getuid()
            and not file_stat.st_mode & 0o077, "archive_directory_must_be_private")
    return root


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data):
    temporary = path.with_name("." + path.name + ".part")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def safe_stat(path):
    entry = path.lstat()
    require(stat.S_ISREG(entry.st_mode) and entry.st_uid == os.getuid()
            and not entry.st_mode & 0o077 and entry.st_nlink == 1, "unsafe_archive_entry")
    return entry


def inventory_key(row):
    return (row["bank_kind"], row["bank_id"], row["scope"], str(row["project_id"]))


class Manifest:
    def __init__(self, policy, staging=None):
        self.installation = policy["installation"]
        self.tenant = policy["tenant"]
        self.staging = staging
        self.records = {}
        self.collections = {}
        self.errors = []
        self.scope_map = {}
        self.provider_version = None
        self.delivery = None
        self.exclusions = sorted(policy["exclude"])
        self.policy_digest = digest(encoded(policy))

    def coverage(self, identity, collection, count, pages=None):
        index = inventory_key(identity), collection
        require(index not in self.collections, "duplicate_collection")
        self.collections[index] = {**identity, "collection": collection, "count": count, "pages": pages}

    def problem(self, identity, collection, exc, record=None):
        self.errors.append({**identity, "collection": collection, "record": record,
                            "code": exc.code, "http_status": exc.status})

    def record(self, identity, kind, source_id, disposition, *, row=None, text=None, blob=None,
               reason=None, version=None, references=(), source_kind=None):
        require(disposition in DISPOSITIONS)
        record_key = key(identity, source_kind or kind, source_id)
        require(record_key not in self.records, "duplicate_or_invalid_key")
        version = version or (row or {}).get("updated_at") or (row or {}).get("created_at")
        entry = {**identity, "record_type": kind, "source_key": list(record_key),
                 "source_version": version, "disposition": disposition, "reason": reason,
                 "references": [list(ref) for ref in sorted(references)], "files": {}}
        self.records[record_key] = entry
        basename = digest(encoded([self.installation, self.tenant, *record_key]))
        directory = "review" if disposition == "review" else disposition
        if row is not None:
            # Text stored as a separate exact UTF-8 byte stream.
            self.file(entry, directory, basename + ".json", encoded(
                {k: v for k, v in row.items() if k != "body_md"}
            ))
        if text is not None:
            self.file(entry, directory, basename + ".md", text.encode("utf-8"))
        if blob is not None:
            self.file(entry, directory, basename + ".bin", blob)

    def file(self, entry, category, name, data):
        path = f"{category}/{name}"
        checksum = digest(data)
        entry["files"][path] = {"sha256": checksum, "bytes": len(data)}
        if self.staging is None:
            return
        dest = self.staging / path
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        require(dest.parent.is_dir() and not dest.parent.is_symlink() and
                dest.parent.stat().st_uid == os.getuid() and not dest.parent.stat().st_mode & 0o077,
                "unsafe_archive_entry")
        if dest.exists() or dest.is_symlink():
            safe_stat(dest)
            if file_digest(dest) == checksum:
                return
        atomic_write(dest, data)
        sync_directory(dest.parent)

    def result(self):
        records = [self.records[k] for k in sorted(self.records)]
        counts = Counter((r["scope"], str(r["project_id"]), r["record_type"], r["disposition"]) for r in records)
        return {
            "version": VERSION,
            "installation": self.installation,
            "tenant": self.tenant,
            "provider_version": self.provider_version,
            "project_scopes": self.scope_map,
            "local_delivery_evidence": self.delivery,
            "exclusions": self.exclusions,
            "policy_sha256": self.policy_digest,
            "records_sha256": digest(encoded(records)),
            "status": "blocked" if self.errors or any(r["disposition"] == "review" for r in records) else "verified",
            "collections": [self.collections[k] for k in sorted(self.collections)],
            "records": records,
            "counts": [{"scope": scope, "project_id": project, "type": kind, "disposition": disposition,
                        "count": n} for (scope, project, kind, disposition), n in sorted(counts.items())],
            "errors": sorted(self.errors, key=encoded),
        }


def source_pass(app, provider, policy, evidence_path, limit, staging=None):
    sink = Manifest(policy, staging)
    proposals = local_delivery(evidence_path, policy, sink, has_provider=provider is not None)
    try:
        source = Source(app, provider, policy, limit, sink)
        source.run()
        if proposals:
            source.proposals(proposals)
    except SourceError as exc:
        sink.problem(ident("betonning"), "source_scan", exc)
    except (KeyError, TypeError, ValueError, AttributeError):
        sink.problem(ident("betonning"), "source_scan", SourceError("invalid_source_response"))
    return sink


def file_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def payloads(root):
    if not root.exists():
        return
    require(root.is_dir() and not root.is_symlink() and root.stat().st_uid == os.getuid()
            and not root.stat().st_mode & 0o077, "unsafe_archive_entry")
    for directory in root.iterdir():
        require(directory.name in DISPOSITIONS and directory.is_dir() and not directory.is_symlink()
                and directory.stat().st_uid == os.getuid() and not directory.stat().st_mode & 0o077,
                "unsafe_archive_entry")
        for path in directory.iterdir():
            safe_stat(path)
            yield path


def expected_files(manifest):
    for record in manifest["records"]:
        directory = record["disposition"]
        require(directory in DISPOSITIONS, "invalid_manifest")
        for path, info in record["files"].items():
            require(re.fullmatch(rf"{directory}/[0-9a-f]{{64}}\.(?:json|md|bin)", path), "invalid_manifest")
            yield path, info


def verify_files(root, manifest, *, prune=False):
    entries = list(expected_files(manifest))
    expected = dict(entries)
    require(len(entries) == len(expected), "duplicate_manifest_file")
    found = set()
    for path in payloads(root):
        relative = path.relative_to(root).as_posix()
        if relative not in expected and prune:
            path.unlink()
            sync_directory(path.parent)
            continue
        require(relative in expected, "unlisted_archive_file")
        info = expected[relative]
        require(path.stat().st_size == info["bytes"] and file_digest(path) == info["sha256"],
                "archive_digest_mismatch")
        found.add(relative)
    require(found == set(expected), "archive_payload_missing")
    if prune:
        for directory in root.iterdir():
            if not any(directory.iterdir()):
                directory.rmdir()
        sync_directory(root)


def verify_archive(root):
    root = secure_directory(root)
    for name in ("manifest.json", "manifest.sha256", "errors.json"):
        safe_stat(root / name)
    manifest_path = root / "manifest.json"
    manifest_hash = file_digest(manifest_path)
    require((root / "manifest.sha256").read_text(encoding="ascii") == manifest_hash + "\n",
            "manifest_digest_mismatch")
    manifest = read_json(manifest_path)
    require(manifest["version"] == VERSION and manifest["status"] in {"verified", "blocked"},
            "unsupported_manifest")
    require((root / "errors.json").read_bytes() == encoded(manifest["errors"]), "error_list_mismatch")
    require(digest(encoded(manifest["records"])) == manifest["records_sha256"], "record_digest_mismatch")
    verify_files(root / "payloads", manifest)
    return manifest


def run_export(root, app, provider, policy_path, evidence_path, limit):
    root = secure_directory(root, create=True)
    lock = root / ".lock"
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as handle:
        safe_stat(lock)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SourceError("archive_in_use") from None
        return export_locked(root, app, provider, policy_path, evidence_path, limit)


def export_locked(root, app, provider, policy_path, evidence_path, limit):
    require(not (root / "manifest.json").exists(), "sealed_archive_use_a_new_directory")
    policy = policy_file(policy_path)
    staging = root / "payloads"
    checkpoint = root / ".checkpoint"
    stamp = {"version": VERSION, "installation": policy["installation"], "tenant": policy["tenant"],
             "policy_sha256": digest(encoded(policy))}
    if checkpoint.exists():
        safe_stat(checkpoint)
        prior = read_json(checkpoint)
        require(all(prior[k] == stamp[k] for k in ("version", "installation", "tenant")),
                "checkpoint_installation_mismatch")
        if prior != stamp and staging.exists():
            shutil.rmtree(staging)
            sync_directory(root)
    else:
        require(not staging.exists() and not staging.is_symlink(), "unknown_archive_contents")
    atomic_write(checkpoint, encoded(stamp))
    staging.mkdir(mode=0o700, exist_ok=True)
    list(payloads(staging))
    first = source_pass(app, provider, policy, evidence_path, limit, staging)
    first_result = first.result()
    verify_files(staging, first_result, prune=True)
    second = source_pass(app, provider, policy, evidence_path, limit)
    try:
        same_policy = policy_file(policy_path) == policy
    except (OSError, ValueError, TypeError, KeyError, SourceError):
        same_policy = False
    if first_result != second.result() or not same_policy:
        # The first snapshot may contain material deleted during the verification pass.
        shutil.rmtree(staging)
        sync_directory(root)
        second.problem(ident("betonning"), "verification", SourceError("source_changed"))
        (root / "progress.json").unlink(missing_ok=True)
        atomic_write(root / "errors.json", encoded(second.result()["errors"]))
        sync_directory(root)
        raise SourceError("source_changed")
    atomic_write(root / "errors.json", encoded(first_result["errors"]))
    # Retain successful payloads after a read failure. They are never presented as a
    # sealed archive and will be validated or pruned on the next run.
    if first.errors and any(e["code"] not in {"metadata_conflict", "pending_write", "failed_operation",
                                             "local_delivery_unverified", "invalid_local_delivery_evidence"}
                            for e in first.errors):
        atomic_write(root / "progress.json", encoded(first_result))
        sync_directory(root)
        raise SourceError("incomplete_source")
    (root / "progress.json").unlink(missing_ok=True)
    data = encoded(first_result)
    atomic_write(root / "manifest.sha256", (digest(data) + "\n").encode())
    atomic_write(root / "manifest.json", data)
    sync_directory(root)
    return first_result


def provider_client(base):
    url = urlsplit(base)
    require((url.scheme == "https" and url.hostname or
             url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"})
            and not (url.username or url.password or url.query or url.fragment or url.path not in ("", "/")),
            "invalid_provider_origin")
    token = os.environ.get("HEGEMONE_HINDSIGHT_API_KEY")
    return httpx.Client(base_url=base, trust_env=False, timeout=60, follow_redirects=False,
                        headers={"Authorization": "Bearer " + token} if token else {})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="action", required=True)
    export = subcommands.add_parser("export", help="Read source APIs and create or resume an archive")
    export.add_argument("archive", type=Path)
    export.add_argument("--source", required=True, help="Betonning origin")
    export.add_argument("--provider", help="Hindsight origin for the approved installation")
    export.add_argument("--policy", required=True, type=Path)
    export.add_argument("--local-evidence", type=Path)
    export.add_argument("--batch-size", type=int, default=20, choices=range(1, 41), metavar="1..40")
    verify = subcommands.add_parser("verify", help="Verify a sealed archive without connecting to sources")
    verify.add_argument("archive", type=Path)
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        if args.action == "verify":
            result = verify_archive(args.archive)
        else:
            from contextlib import ExitStack

            with ExitStack() as stack:
                app = stack.enter_context(source_client(args.source))
                provider = stack.enter_context(provider_client(args.provider)) if args.provider else None
                result = run_export(args.archive, app, provider, args.policy, args.local_evidence, args.batch_size)
    except KeyboardInterrupt:
        print("Interrupted. Verify the archive or resume the unsealed run.")
        return 130
    except SourceError as exc:
        print(f"Archive operation failed ({exc.code}).")
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        print("Archive operation failed (invalid input or inaccessible private archive).")
        return 1
    print(f"Archive status {result['status']}. {len(result['records'])} records, {len(result['errors'])} errors.")
    return 0 if result["status"] == "verified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
