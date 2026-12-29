"""Read-only source adapters for the private knowledge archive."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from urllib.parse import quote

import httpx

if __package__:
    from .migrate_wiki import request
else:
    from migrate_wiki import request


class SourceError(Exception):
    """A fixed error code, with no upstream response or source text."""

    def __init__(self, code, status=None):
        super().__init__(code)
        self.code = code
        self.status = status


def require(condition, code="invalid_source_response"):
    if not condition:
        raise SourceError(code)


def segment(value):
    require(isinstance(value, str) and value and value not in {".", ".."}
            and "/" not in value and "\\" not in value, "unsupported_source_id")
    return quote(value, safe="")


def decoded_document(doc):
    """Reverse the managed retain encoding, including the empty-source marker."""
    try:
        row = json.loads(doc["document_metadata"]["hegemone"])
        prefix, suffix = row.pop("_edge")
        expected = row.pop("_sha256")
        text = doc["original_text"]
        if not isinstance(text, str) or any(
            not isinstance(edge, str) or edge.strip() for edge in (prefix, suffix)
        ):
            return None
        body = prefix + text + suffix
        if text == "[empty source]" and hashlib.sha256(body.encode()).hexdigest() != expected:
            body = prefix + suffix
        if hashlib.sha256(body.encode()).hexdigest() == expected:
            return {**row, "body_md": body}
    except (KeyError, AttributeError, ValueError, TypeError):
        pass
    return None


def read(client, path, *, binary=False, **params):
    try:
        response = request(client, "GET", path, params=params)
        return response.content if binary else response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found_ambiguous",
                409: "source_conflict"}.get(status, "upstream_unavailable")
        raise SourceError(code, status) from None
    except (httpx.RequestError, ValueError):
        raise SourceError("upstream_unavailable") from None


def ident(family, bank="", scope="tenant", project=None):
    return {"bank_kind": family, "bank_id": bank, "scope": scope, "project_id": project}


def key(identity, kind, source_id):
    return identity["bank_kind"], identity["bank_id"], kind, str(source_id)


def document_id(history, row):
    return f"{'revision' if history else 'page'}-{row['id']}"


def managed_bank(project, history):
    base = "hegemone-global" if project is None else f"hegemone-project-{project}"
    return base + ("-history" if history else "")


class Source:
    def __init__(self, app, provider, policy, limit, sink):
        self.app = app
        self.provider = provider
        self.policy = policy
        self.limit = limit
        self.sink = sink
        self.projects = {}
        self.managed = {}
        self.matched = set()
        self.denied = {tuple(row[:4]): row[4] for row in policy["exclude"]}
        self.approved = {tuple(row) for row in policy["approve"]}
        self.allowed_documents = defaultdict(set)
        self.denied_documents = defaultdict(set)
        self.unsafe = bool(self.denied)
        for family, bank, kind, source_id in self.denied:
            if kind in {"document", "knowledge_document"}:
                self.denied_documents[bank].add(source_id)

    def off(self, identity, kind, source_id, *, parent=False):
        reason = self.denied.get(key(identity, kind, source_id))
        if reason or parent:
            self.sink.record(identity, kind, source_id, "excluded",
                             reason=reason or "excluded_source")
            return True
        return False

    def review(self, identity, kind, source_id, row=None, text=None, *, reason="provenance_unknown"):
        self.sink.record(identity, kind, source_id, "review", row=row, text=text, reason=reason)

    def pages(self, path, field, id_field, **params):
        offset, calls, seen = 0, 0, set()
        reported = None
        while True:
            result = read(self.provider, path, limit=self.limit, offset=offset, **params)
            items = result[field]
            total = result["total"]
            require(type(total) is int and total >= 0 and
                    result.get("offset", offset) == offset and isinstance(items, list) and
                    len(items) <= self.limit, "pagination_incomplete")
            if not result.get("total_is_estimate", False):
                require(reported is None or total == reported, "pagination_incomplete")
                reported = total
            calls += 1
            if not items:
                require(reported is None or offset == reported, "pagination_incomplete")
                return calls
            for item in items:
                source_id = item[id_field]
                require(isinstance(source_id, str) and source_id and source_id not in seen,
                        "duplicate_or_invalid_key")
                seen.add(source_id)
            yield from items
            offset += len(items)
            require(reported is None or offset <= reported, "pagination_incomplete")

    def collection(self, identity, name, path, field, id_field, consume, **params):
        count = 0
        pages = self.pages(path, field, id_field, **params)
        try:
            while True:
                item = next(pages)
                count += 1
                consume(item)
        except StopIteration as end:
            self.sink.coverage(identity, name, count, end.value)
            return True
        except SourceError as exc:
            self.sink.problem(identity, name, exc)
        except (KeyError, TypeError, ValueError, AttributeError):
            self.sink.problem(identity, name, SourceError("invalid_source_response"))
        return False

    def app_inventory(self):
        installation = ident("betonning")
        policy = read(self.app, "me")["credential_policy"]
        require(policy["projects"] is None and "read" in policy["scopes"], "unrestricted_read_required")
        for row in read(self.app, "projects", archived="true"):
            scope, project = row["key"], row["id"]
            require(scope != "global" and project not in self.projects and scope not in self.projects.values(),
                    "duplicate_or_invalid_key")
            self.projects[project] = scope
        self.sink.scope_map = {str(project): scope for project, scope in self.projects.items()}
        projects = {None: "global", **self.projects}
        index = read(self.app, "wiki/index")
        expected = {(row["scope"], row["slug"], row["title"]) for row in index}
        require(len(expected) == len(index), "duplicate_or_invalid_key")
        current = {}
        counts = defaultdict(int)
        for history in (False, True):
            kind = "revision" if history else "page"
            after, calls = 0, 0
            while True:
                batch = read(self.app, "wiki-migration/export", history=str(history).lower(),
                             after=after, limit=self.limit)
                calls += 1
                require(isinstance(batch, list) and len(batch) <= self.limit, "pagination_incomplete")
                if not batch:
                    break
                for item in batch:
                    row, scope, project = item["row"], item["scope"], item["project_id"]
                    source_id = row["id"]
                    require(type(source_id) is int and source_id > after and item["history"] is history,
                            "pagination_incomplete")
                    after = source_id
                    require(projects.get(project) == scope and scope is not None, "scope_mismatch")
                    identity = ident("betonning", scope=scope, project=project)
                    if history:
                        require(current.get(row["page_id"], (False, None))[1] == scope, "missing_parent")
                    bank, remote_id = managed_bank(project, history), document_id(history, row)
                    provider_id = ident("memory_bank", bank)
                    denied_provider = (key(provider_id, "bank", bank) in self.denied
                                       or remote_id in self.denied_documents[bank])
                    excluded = self.off(identity, kind, source_id,
                                        parent=denied_provider or history and current[row["page_id"]][0])
                    counts[scope, project, kind] += 1
                    if not history:
                        current[source_id] = excluded, scope
                        match = scope, row["slug"], row["title"]
                        require(match in expected, "source_index_mismatch")
                        expected.remove(match)
                    if excluded:
                        self.denied_documents[bank].add(remote_id)
                        continue
                    require(isinstance(row["body_md"], str), "missing_original")
                    if not history:
                        digest = hashlib.sha256((row["title"] + "\0" + row["body_md"]).encode()).hexdigest()
                        require(row["project_id"] == project and row["revision"] == digest, "metadata_conflict")
                    self.managed[bank, remote_id] = identity, kind, row
            self.sink.coverage(installation, kind + "_scan",
                               sum(n for (_, _, k), n in counts.items() if k == kind), calls)
            for project, scope in projects.items():
                self.sink.coverage(ident("betonning", scope=scope, project=project),
                                   kind, counts[scope, project, kind])
        require(not expected, "source_index_mismatch")

    def proposals(self, expected):
        scopes = read(self.app, "wiki-proposals/scopes")
        require(sum(scope["count"] for scope in scopes) == expected, "proposal_coverage_incomplete")
        seen = set()
        projects = {scope: project for project, scope in self.projects.items()}
        for entry in scopes:
            scope = entry["project"]
            project = projects[scope] if scope is not None else None
            params = {"project": scope} if scope is not None else {}
            rows = read(self.app, "wiki-proposals", **params)
            require(len(rows) == entry["count"], "proposal_coverage_incomplete")
            scope_id = ident("betonning", scope=scope or "global", project=project)
            for row in rows:
                pid = row["id"]
                require(pid not in seen and row["project_id"] == project and row["status"] == "pending",
                        "scope_mismatch")
                seen.add(pid)
                if self.off(scope_id, "proposal", pid):
                    continue
                if self.unsafe:
                    self.review(scope_id, "proposal", pid, reason="pending_human_review")
                else:
                    self.review(scope_id, "proposal", pid,
                                {k: row[k] for k in ("slug", "title", "author", "created_at", "base_digest")
                                 if k in row}, row["body_md"], reason="pending_human_review")
            self.sink.coverage(scope_id, "proposals", len(rows), 1)

    def operations(self, identity, path):
        def consume(item):
            status = item["status"]
            row = {k: item[k] for k in ("status", "task_type", "created_at", "updated_at",
                                       "retry_count", "next_retry_at") if k in item}
            self.sink.record(identity, "operation", item["id"], "status", row=row)
            if status not in {"completed", "cancelled"}:
                self.sink.problem(identity, "operations",
                                  SourceError("failed_operation" if status == "failed" else "pending_write"),
                                  item["id"])
        self.collection(identity, "operations", path + "/operations", "operations", "id", consume)

    def original(self, identity, path, listed, *, knowledge=False):
        source_id = listed["document_id" if knowledge else "id"]
        bank = identity["bank_id"]
        kind = "knowledge_document" if knowledge else "document"
        keys = key(identity, kind, source_id)
        if self.off(identity, kind, source_id, parent=source_id in self.denied_documents[bank]):
            return
        matched = self.managed.get((bank, source_id)) if not knowledge else None
        reserved = bank == managed_bank(identity["project_id"], identity["scope"].endswith("_history"))
        if matched is None and not knowledge and reserved and re.fullmatch(r"(?:page|revision|ticket)-[0-9]+", source_id):
            if source_id.startswith("ticket-") and identity["project_id"] is not None:
                self.sink.record(identity, "ticket_copy", source_id, "rebuild", source_kind="document",
                                 reason="current_authorized_ticket_only")
            else:
                self.review(identity, kind, source_id, reason="unmatched_managed_source")
            self.denied_documents[bank].add(source_id)
            return
        approved = matched is not None or keys in self.approved
        if self.unsafe and not approved:
            self.review(identity, kind, source_id)
            return
        doc_path = path + "/documents/" + segment(source_id)
        doc = read(self.provider, doc_path)
        require(doc["document_id" if knowledge else "id"] == source_id
                and (knowledge or doc["bank_id"] == bank), "scope_mismatch")
        checks = ["updated_at", "content_hash", "document_metadata"] if not knowledge else ["updated_at", "size_bytes"]
        require(all(k not in listed or listed[k] == doc.get(k) for k in checks), "source_changed")
        if knowledge:
            self.knowledge_document(identity, doc_path, doc, approved)
            return
        original = doc.get("original_text")
        require(isinstance(original, str), "missing_original")
        # Provider details can contain signed attachment URLs. Use only the scoped attachment API.
        meta = {k: doc[k] for k in ("document_metadata", "retain_params", "tags", "created_at", "updated_at",
                                    "content_hash", "observation_scopes") if k in doc}
        if matched:
            self.matched.add((bank, source_id))
            app_id, app_kind, row = matched
            if decoded_document(doc) == row:
                self.sink.record(app_id, app_kind, row["id"], "original", row=row, text=row["body_md"],
                                 references=[keys], version=row.get("revision") or row["created_at"])
                self.sink.record(identity, kind, source_id, "linked", row=meta,
                                 references=[key(app_id, app_kind, row["id"])])
                self.allowed_documents[bank].add(source_id)
            else:
                self.review(app_id, app_kind, row["id"], row, row["body_md"], reason="metadata_conflict")
                self.review(identity, kind, source_id, meta, original, reason="metadata_conflict")
                self.sink.problem(identity, "documents", SourceError("metadata_conflict"), source_id)
        elif approved:
            if isinstance(doc.get("updated_at"), str) and doc.get("document_metadata"):
                self.sink.record(identity, kind, source_id, "original", row=meta, text=original)
                self.allowed_documents[bank].add(source_id)
            else:
                self.review(identity, kind, source_id, meta, original, reason="missing_metadata")
                self.sink.problem(identity, "documents", SourceError("metadata_conflict"), source_id)
        else:
            self.review(identity, kind, source_id, meta, original)
        safe_parent = source_id in self.allowed_documents[bank]
        attachments = doc.get("attachments") or []
        excluded_attachments = self.chunks_and_history(identity, doc_path, source_id, attachments, safe_parent)
        for item in sorted(attachments, key=lambda a: a["id"]):
            aid = item["id"]
            attachment_key = source_id + ":" + aid
            if self.off(identity, "attachment", attachment_key, parent=aid in excluded_attachments):
                continue
            if not safe_parent:
                self.review(identity, "attachment", attachment_key)
                continue
            data = read(self.provider, path + "/attachments/" + segment(aid), binary=True)
            require(len(data) == item["byte_size"] and hashlib.sha256(data).hexdigest() == item["hash"],
                    "attachment_digest_mismatch")
            meta = {k: item[k] for k in ("filename", "media_type", "kind", "byte_size") if k in item}
            self.sink.record(identity, "attachment", attachment_key, "original", row=meta, blob=data,
                             references=[keys])

    def chunks_and_history(self, identity, path, source_id, attachments, safe_parent):
        attachment_ids = {row["id"] for row in attachments}
        excluded_attachments = set()

        def chunk(row):
            require(row["document_id"] == source_id and row["bank_id"] == identity["bank_id"], "scope_mismatch")
            for item in row.get("attachments") or []:
                if item["id"] not in attachment_ids:
                    attachments.append(item)
                    attachment_ids.add(item["id"])
            cid = row["chunk_id"]
            if self.off(identity, "chunk", cid):
                excluded_attachments.update(item["id"] for item in row.get("attachments") or [])
            else:
                self.sink.record(identity, "chunk", cid, "rebuild" if safe_parent else "review",
                                 references=[key(identity, "document", source_id)],
                                 reason=None if safe_parent else "unresolved_reference")

        require(self.collection(identity, "chunks:" + source_id, path + "/chunks", "items", "chunk_id", chunk),
                "chunk_coverage_incomplete")
        # A document event has no event ID. Preserve the documented metadata as one
        # ordered history record, checking the same terminal page and totals as other lists.
        events = []
        offset = 0
        total = None
        while True:
            reply = read(self.provider, path + "/history", limit=self.limit, offset=offset)
            require(reply["document_id"] == source_id and reply["offset"] == offset,
                    "pagination_incomplete")
            require(total is None or total == reply["total"], "source_changed")
            total = reply["total"]
            items = reply["items"]
            require(isinstance(items, list) and offset + len(items) <= total and len(items) <= self.limit,
                    "pagination_incomplete")
            if not items:
                break
            for event in items:
                require(event["document_id"] == source_id, "scope_mismatch")
                events.append({k: event[k] for k in ("kind", "created_at", "operation_id", "fact_id",
                                                     "facts_added", "facts_removed", "observations_created",
                                                     "observations_updated", "observations_removed") if k in event})
            offset += len(items)
        require(offset == total, "pagination_incomplete")
        if not self.off(identity, "document_history", source_id):
            self.sink.record(identity, "document_history", source_id, "evidence", row={"events": events},
                             references=[key(identity, "document", source_id)])
        return excluded_attachments

    def knowledge_document(self, identity, path, doc, approved):
        source_id = doc["document_id"]
        status = doc["status"]
        if status != "ready":
            self.sink.problem(identity, "documents", SourceError("failed_operation" if status == "failed"
                                                                  else "pending_write"), source_id)
        passages = doc["passages"]
        require(isinstance(passages, list) and len(passages) == doc["passage_count"], "pagination_incomplete")
        meta = {k: doc[k] for k in ("filename", "content_type", "media_type", "size_bytes", "created_at",
                                    "updated_at", "status", "tags", "source_document_id") if k in doc}
        if approved and status == "ready":
            source = doc.get("source_document_id")
            if source and any(source in denied for denied in self.denied_documents.values()):
                self.off(identity, "knowledge_document", source_id, parent=True)
                approved = False
            elif source and sum(source in allowed for allowed in self.allowed_documents.values()) != 1:
                self.review(identity, "knowledge_document", source_id, meta, reason="unresolved_reference")
                approved = False
            else:
                data = read(self.provider, path + "/file", binary=True)
                require(len(data) == doc["size_bytes"], "missing_original")
                self.sink.record(identity, "knowledge_document", source_id, "original", row=meta, blob=data)
        else:
            data = None
            if status == "ready" and not self.unsafe and not doc.get("source_document_id"):
                data = read(self.provider, path + "/file", binary=True)
                require(len(data) == doc["size_bytes"], "missing_original")
            self.sink.record(identity, "knowledge_document", source_id, "review",
                             row=meta, blob=data, reason="provenance_unknown")
        for passage in passages:
            pid = source_id + ":" + str(passage["index"])
            if not self.off(identity, "passage", pid):
                references = [key(identity, "knowledge_document", source_id)]
                self.sink.record(identity, "passage", pid, "rebuild" if approved and status == "ready" else "review",
                                 references=references,
                                 row={k: passage[k] for k in ("page", "media_type", "start_ms", "end_ms")
                                      if k in passage})

    def memories(self, identity, path):
        rows = {}
        def collect(row, state):
            require(row["id"] not in rows, "duplicate_or_invalid_key")
            rows[row["id"]] = {k: row[k] for k in ("id", "document_id", "chunk_id", "fact_type", "source_memory_ids",
                                                   "updated_at", "edited_at") if k in row}
            rows[row["id"]]["state"] = state
        for state in ("valid", "invalidated"):
            if not self.collection(identity, "memories_" + state, path + "/memories/list", "items", "id",
                                   lambda row: collect(row, state), state=state):
                return
        bank = identity["bank_id"]
        statuses = {}
        for start in rows:
            self.memory_provenance(identity, rows, statuses, start)
        for source_id, row in rows.items():
            status = statuses[source_id]
            try:
                if self.off(identity, "memory", source_id, parent=status == "excluded"):
                    continue
                fact_type = row.get("fact_type")
                output_kind = fact_type if fact_type in {"world", "experience", "observation"} else "memory"
                refs = [key(identity, "memory", ref) for ref in (row.get("source_memory_ids") or [])]
                if row.get("document_id"):
                    refs.append(key(identity, "document", row["document_id"]))
                if status == "review" and (self.unsafe or self.denied_documents[bank]):
                    self.sink.record(identity, output_kind, source_id, "review", reason="provenance_unknown",
                                     references=refs, source_kind="memory")
                    continue
                if status == "evidence" and fact_type in {"world", "experience"} and row.get("document_id") \
                        and not row.get("edited_at"):
                    self.sink.record(identity, output_kind, source_id, "rebuild", references=refs,
                                     version=row.get("updated_at"), source_kind="memory")
                    continue
                endpoint = path + "/memories/" + segment(source_id)
                doc = read(self.provider, endpoint)
                require(doc["id"] == source_id and doc.get("bank_id", bank) == bank and all(
                    k not in row or k not in doc or doc[k] == row[k]
                    for k in ("document_id", "chunk_id", "fact_type", "state", "updated_at", "source_memory_ids")
                ), "source_changed")
                require(isinstance(doc.get("text"), str), "missing_original")
                meta = {k: doc[k] for k in ("context", "fact_type", "document_id", "chunk_id", "date", "mentioned_at",
                                            "occurred_start", "occurred_end", "created_at", "updated_at",
                                            "tags", "source_memory_ids", "proof_count", "state") if k in doc}
                if fact_type == "observation":
                    # The history response can contain obsolete fact text. Keep IDs and times only.
                    history = read(self.provider, endpoint + "/history")
                    meta["history"] = history_metadata(history)
                self.sink.record(identity, output_kind, source_id, status, row=meta, text=doc["text"],
                                 references=refs, reason="provenance_unknown" if status == "review" else None,
                                 source_kind="memory")
            except SourceError as exc:
                self.sink.record(identity, "memory", source_id, "error", reason=exc.code)
                self.sink.problem(identity, "memories", exc, source_id)

    def memory_provenance(self, identity, rows, statuses, start):
        """Resolve the evidence graph iteratively, so depth does not depend on recursion limits."""
        bank = identity["bank_id"]
        stack = [(start, False)]
        visiting = set()
        while stack:
            source_id, finish = stack.pop()
            if source_id in statuses:
                continue
            row = rows.get(source_id)
            if row is None:
                statuses[source_id] = "review"
                continue
            doc_id = row.get("document_id")
            if (key(identity, "memory", source_id) in self.denied or row.get("state") == "invalidated"
                    or doc_id in self.denied_documents[bank]
                    or key(identity, "chunk", row.get("chunk_id")) in self.denied):
                statuses[source_id] = "excluded"
                continue
            refs = row.get("source_memory_ids") or []
            if finish:
                visiting.remove(source_id)
                parents = {statuses[ref] for ref in refs}
                if "excluded" in parents:
                    statuses[source_id] = "excluded"
                elif (parents == {"evidence"} or doc_id in self.allowed_documents[bank]) and "review" not in parents:
                    statuses[source_id] = "evidence"
                else:
                    statuses[source_id] = "review"
            elif source_id in visiting:
                raise SourceError("cyclic_evidence")
            else:
                visiting.add(source_id)
                stack.append((source_id, True))
                stack.extend((ref, False) for ref in refs if ref not in statuses)

    def supplemental(self, identity, path):
        def item(kind, row, detail=None, extra=None):
            source_id = row["id"]
            if self.off(identity, kind, source_id):
                return
            approved = key(identity, kind, source_id) in self.approved
            if not approved and (self.unsafe or self.denied_documents[identity["bank_id"]]):
                self.review(identity, kind, source_id)
                return
            doc = read(self.provider, detail) if detail else row
            bank = identity["bank_id"]
            require(doc["id"] == source_id and doc.get("bank_id", bank) == bank, "scope_mismatch")
            text = doc.get("markdown" if kind == "provider_page" else "content")
            if kind in {"provider_page", "directive"}:
                require(isinstance(text, str), "missing_original")
            meta = {k: doc[k] for k in ("name", "source_query", "tags", "created_at", "updated_at",
                                        "last_refreshed_at", "trigger", "max_tokens", "priority",
                                        "is_active", "is_page", "is_knowledge_page", "timestamp") if k in doc}
            if extra:
                meta.update(extra)
            if kind == "mental_model":
                meta["history"] = history_metadata(read(self.provider, detail + "/history"))
            self.sink.record(identity, kind, source_id, "evidence" if approved else "review",
                             row=meta, text=text if isinstance(text, str) else None,
                             reason=None if approved else "provenance_unknown")

        excluded_models = set()
        try:
            nodes = [(row, None) for row in read(self.provider, path + "/pages/tree")["roots"]]
            seen = set()
            excluded_parents = set()
            while nodes:
                row, parent = nodes.pop()
                source_id = row["id"]
                require(source_id not in seen and row.get("parent_id") == parent, "invalid_page_tree")
                seen.add(source_id)
                kind = "provider_page" if row["kind"] == "page" else "provider_folder"
                is_denied = (parent in excluded_parents
                             or key(identity, "mental_model", row.get("mental_model_id")) in self.denied)
                if not self.off(identity, kind, source_id, parent=is_denied):
                    if kind == "provider_page":
                        item(kind, row, path + "/pages/" + segment(source_id),
                             {"parent_id": parent, "mental_model_id": row.get("mental_model_id"),
                              "managed": row.get("managed")})
                    else:
                        self.sink.record(identity, kind, source_id, "evidence",
                                         row={"name": row["name"], "parent_id": parent})
                else:
                    excluded_parents.add(source_id)
                    if row.get("mental_model_id"):
                        excluded_models.add(row["mental_model_id"])
                nodes.extend((node, source_id) for node in row.get("children", []))
            self.sink.coverage(identity, "pages_tree", len(seen), 1)
        except SourceError as exc:
            self.sink.problem(identity, "pages_tree", exc)
            return

        def model(row):
            if row["id"] in excluded_models:
                self.off(identity, "mental_model", row["id"], parent=True)
            else:
                item("mental_model", row, path + "/mental-models/" + segment(row["id"]))
        self.collection(identity, "mental_models", path + "/mental-models", "items", "id", model)
        self.collection(identity, "directives", path + "/directives", "items", "id",
                        lambda row: item("directive", row), active_only="false")

    def run(self):
        app_id = ident("betonning")
        try:
            self.app_inventory()
        except SourceError as exc:
            self.sink.problem(app_id, "wiki", exc)
            # Without the current authoritative inventory, a provider copy may be a deletion.
            return
        banks = {(bank["family"], bank["id"]): bank for bank in self.policy["banks"]}
        if self.provider is not None:
            self.sink.provider_version = read(self.provider, "/version")["api_version"]
            require(self.sink.provider_version == "1.3.0", "unsupported_provider_version")
        else:
            require(not banks, "provider_required")

        discovered = {}
        for family in ("memory_bank", "knowledge_bank") if self.provider is not None else ():
            path = "/v1/default/" + ("banks" if family == "memory_bank" else "knowledge-banks")
            self.collection(ident(family), "banks", path, "banks", "bank_id",
                            lambda row: discovered.update({(family, row["bank_id"]): path}))
        for family, bank in sorted(discovered.keys() | banks.keys()):
            rule = banks.get((family, bank))
            identity = ident(family, bank, rule["scope"] if rule else "unmapped",
                             rule["project_id"] if rule else None)
            if self.off(identity, "bank", bank):
                continue
            if rule is None:
                self.review(identity, "bank", bank, reason="ownership_unknown")
                continue
            if (family, bank) not in discovered:
                self.sink.problem(identity, "bank", SourceError("approved_bank_missing"))
                continue
            self.sink.record(identity, "bank", bank, "evidence")
            scope, project = rule["scope"], rule["project_id"]
            require((project is None and scope in {"global", "global_history"})
                    or (project in self.projects and scope in {"project", "project_history"}), "scope_mismatch")
            if rule.get("anchor") is not None:
                anchor = rule["anchor"]
                local = self.managed.get((bank, anchor))
                require(local is not None, "source_anchor_unverified")
                doc = read(self.provider, discovered[family, bank] + "/" + segment(bank) + "/documents/" + segment(anchor))
                require(doc.get("bank_id") == bank and doc.get("id") == anchor
                        and decoded_document(doc) == local[2], "source_anchor_unverified")
        if self.provider is not None and self.managed:
            require(any(rule.get("anchor") for rule in banks.values()), "source_anchor_unverified")

        # Memory documents establish which cross-family split files still have a current source.
        for (family, bank), root in sorted(discovered.items(), reverse=True):
            rule = banks.get((family, bank))
            if rule is None:
                continue
            identity = ident(family, bank, rule["scope"], rule["project_id"])
            if key(identity, "bank", bank) in self.denied:
                continue
            path = root + "/" + segment(bank)
            knowledge = family == "knowledge_bank"
            self.operations(identity, path)

            def document(row):
                source_id = row["document_id" if knowledge else "id"]
                try:
                    self.original(identity, path, row, knowledge=knowledge)
                except SourceError as exc:
                    doc_kind = "knowledge_document" if knowledge else "document"
                    if key(identity, doc_kind, source_id) not in self.sink.records:
                        self.sink.record(identity, doc_kind, source_id, "error", reason=exc.code)
                    self.sink.problem(identity, "documents", exc, source_id)
            self.collection(identity, "documents", path + "/documents",
                            "documents" if knowledge else "items", "document_id" if knowledge else "id", document)
            if not knowledge:
                self.memories(identity, path)
                self.supplemental(identity, path)

        for (bank, source_id), (identity, kind, row) in self.managed.items():
            if self.provider is None:
                # Without a provider comparison, only the separate absence check
                # establishes that the legacy bulk endpoint served local bodies.
                if self.sink.delivery is None:
                    self.review(identity, kind, row["id"], row, row["body_md"],
                                reason="provider_absence_unverified")
                else:
                    self.sink.record(identity, kind, row["id"], "original", row=row, text=row["body_md"],
                                     version=row.get("revision") or row["created_at"])
            elif (bank, source_id) not in self.matched:
                self.sink.record(identity, kind, row["id"], "error", reason="missing_verified_original")
                self.sink.problem(identity, kind, SourceError("missing_verified_original"), source_id)
        for family, bank, kind, source_id in sorted(self.approved - self.sink.records.keys()):
            rule = banks[family, bank]
            identity = ident(family, bank, rule["scope"], rule["project_id"])
            if key(identity, "bank", bank) not in self.denied:
                self.sink.record(identity, kind, source_id, "error", reason="approved_record_missing")
                self.sink.problem(identity, kind, SourceError("approved_record_missing"), source_id)


def history_metadata(history):
    fields = {"id", "created_at", "updated_at", "changed_at", "timestamp", "old_observation_id",
              "source_memory_ids", "source_fact_ids", "new_source_memory_ids", "operation_id",
              "version", "kind", "outcome", "previous_mentioned_at", "previous_occurred_start",
              "previous_occurred_end"}
    if isinstance(history, dict):
        history = history["history"]
    require(isinstance(history, list), "invalid_history")
    return [{k: row[k] for k in fields & row.keys()} for row in history]
