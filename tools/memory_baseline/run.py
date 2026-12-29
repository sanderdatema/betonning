"""Measure the shipped MCP route against a disposable, loopback-only installation."""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import math
import os
import re
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
import tiktoken

FIXTURE = Path(__file__).with_name("scenarios.json")
ENCODING = "o200k_base"
REF = re.compile(r"\b[A-Z][A-Z0-9]+-[0-9]+\b")
RESTRICTED_MARKER = "QUARTZ-VAULT-COUNTERPART"


def api(client, method, path, body=None, *, statuses=(200, 201)):
    reply = client.request(method, "/api/v1" + path, json=body)
    if reply.status_code not in statuses:
        raise RuntimeError(f"{method} {path}: HTTP {reply.status_code}")
    return reply.json() if reply.content else None


def wait_for(check, description, timeout=600):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if result := check():
                return result
        except httpx.TransportError:
            pass
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {description}")


def health(client, path):
    return client.get(path).status_code == 200


def stamp():
    return datetime.now(timezone.utc).isoformat()


class Probe:
    def __init__(self, base):
        self.base = base
        self.client = httpx.Client(base_url=base, trust_env=False, timeout=15) if base else None

    def document(self, project_id, identifier):
        bank = f"hegemone-project-{project_id}"
        reply = self.client.get(f"/v1/default/banks/{bank}/documents/{identifier}")
        if reply.status_code == 404:
            return None
        reply.raise_for_status()
        return reply.json()["original_text"]


@contextmanager
def installation(source, directory, setup, hindsight, port, log):
    base = f"http://127.0.0.1:{port}"
    env = {
        "PATH": os.defpath,
        "PYTHONPATH": str(source / "src"),
        "PYTHON_DOTENV_DISABLED": "1",
        "HEGEMONE_BASE_URL": base,
        "HEGEMONE_PUBLIC_URL": base,
        "HEGEMONE_DB": str(directory / "fixture.db"),
        "HEGEMONE_SETUP_TOKEN": setup,
        "HEGEMONE_MEDIA_SECRET": secrets.token_urlsafe(40),
        "HEGEMONE_HINDSIGHT_URL": hindsight or "",
        "HEGEMONE_WIKI_COMPILE_ENABLED": "1",
        "HEGEMONE_WIKI_COMPILE_INTERVAL": "2",
        "HEGEMONE_WIKI_COMPILE_DEBOUNCE": "0",
        "HEGEMONE_WIKI_CONTEXT_BUDGET": "12000",
        "HEGEMONE_LANGUAGE": "en",
        "HEGEMONE_AI_LANGUAGE": "en",
        "HEGEMONE_TRIAGE_ENABLED": "0",
        "HEGEMONE_LLM_ENABLED": "0",
        "HEGEMONE_EMBED_ENABLED": "0",
    }
    started = time.monotonic()
    with log.open("ab") as logs:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "betonning.server:app",
             "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
            env=env, cwd=directory, stdout=logs, stderr=logs,
        )
        with httpx.Client(base_url=base, trust_env=False, timeout=20) as client:
            try:
                def alive():
                    if process.poll() is not None:
                        raise RuntimeError(f"Server exited. See {log}")
                    return health(client, "/health")

                wait_for(alive, "Betonning health", timeout=30)
                yield base, client, time.monotonic() - started
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def seed(admin, setup, fixture, probe, *, local_pages=False):
    owner = admin.post("/api/v1/setup", headers={"X-Setup-Token": setup},
                       json={"handle": "operator", "display_name": "Operator", "locale": "en"})
    if owner.status_code != 201:
        raise RuntimeError(f"Setup: HTTP {owner.status_code}")
    admin.headers["Authorization"] = "Bearer " + owner.json()["api_key"]
    projects = [case["project"] for case in fixture["cases"]]
    all_projects = projects + [fixture["restricted"]["project"]]
    project_ids = {}
    for idx, project in enumerate(all_projects):
        route = "/onboarding/project" if idx == 0 else "/projects"
        api(admin, "POST", route, {"key": project, "name": project})
        if idx == 0:
            api(admin, "POST", "/onboarding/complete")
        project_ids[project] = api(admin, "PUT", f"/projects/{project}/wiki-compile", {"enabled": True})["id"]
    keys = {}
    for handle in ("agent-one", "agent-two", "reader"):
        keys[handle] = api(admin, "POST", "/users", {
            "handle": handle, "display_name": handle.title(), "kind": "agent", "agent_type": "coding",
        })["api_key"]
    api(admin, "PATCH", "/users/reader", {
        "api_key_projects": projects, "api_key_scopes": ["read"],
    })

    measurements = []
    for case in fixture["cases"]:
        project = case["project"]
        project_route = f"/projects/{project}"
        for page in case.get("pages", []) if probe.client or local_pages else []:
            route = project_route + "/wiki"
            started_at, started = stamp(), time.monotonic()
            api(admin, "POST", route, {
                "slug": page["slug"], "title": page["title"], "body_md": page["initial"],
            }, statuses=(201, 202))
            page_route = f"{route}/{page['slug']}"
            identifier = None
            for operation, body in (("create", page["initial"]), ("update", page["updated"])):
                if operation == "update":
                    started_at, started = stamp(), time.monotonic()
                    api(admin, "PATCH", page_route, {"body_md": body}, statuses=(200, 202))

                def delivered():
                    reply = admin.get("/api/v1" + page_route)
                    if reply.status_code == 200 and reply.json()["body_md"] == body:
                        return reply.json()
                    return None

                current = wait_for(delivered, f"{page['slug']} {operation}")
                current_id = f"page-{current['id']}"
                if identifier is not None and current_id != identifier:
                    raise RuntimeError("The page update changed its ID")
                identifier = current_id
                if probe.client and probe.document(project_ids[project], identifier) != body:
                    raise RuntimeError(f"Wrong stored document for {page['slug']}")
                measurements.append({"operation": operation, "source": page["slug"], "id": identifier,
                                     "start": started_at, "end": stamp(),
                                     "visible_ms": round((time.monotonic() - started) * 1000, 3)})

        closed = []
        for ticket in case["tickets"]:
            item = api(admin, "POST", project_route + "/items", {
                "title": ticket["title"], "description_md": ticket["description_md"], "workload": "light",
            })
            if item["ref"] != ticket["ref"]:
                raise RuntimeError(f"Unexpected reference {item['ref']}")
            ref = item["ref"]
            previous = None
            for comment in ticket.get("comments", []):
                if ticket.get("reopen"):
                    continue
                payload = {"body_md": comment["body_md"], "kind": comment.get("kind", "comment")}
                if comment["author"] == "operator":
                    result = api(admin, "POST", f"/items/{ref}/comments", payload)
                else:
                    if previous is not None:
                        payload["reviewed_comment_id"] = previous
                    with httpx.Client(base_url=admin.base_url, trust_env=False, timeout=20,
                                      headers={"Authorization": "Bearer " + keys[comment["author"]]}) as agent:
                        result = api(agent, "POST", f"/items/{ref}/comments", payload)
                previous = result["id"]
                if comment.get("withdraw"):
                    api(admin, "POST", f"/comments/{previous}/withdraw", {"reason": comment["withdraw"]})
            api(admin, "PATCH", f"/items/{ref}", {"state": ticket["state"]})
            if ticket["state"] == "done":
                closed.append((item, ticket))

        for source, kind, target in case.get("relations", []):
            api(admin, "POST", f"/items/{source}/relations", {"type": kind, "target": target})

        for item, ticket in closed:
            identifier = f"ticket-{item['id']}"
            if probe.client:
                wait_for(lambda: probe.document(project_ids[project], identifier), f"{ticket['ref']} index")
            if ticket.get("reopen"):
                api(admin, "PATCH", f"/items/{item['ref']}", {"state": "todo"})
                for comment in ticket["comments"]:
                    api(admin, "POST", f"/items/{item['ref']}/comments", {"body_md": comment["body_md"]})
                if probe.client:
                    wait_for(lambda: probe.document(project_ids[project], identifier) is None,
                             f"{ticket['ref']} index removal")

    restricted = fixture["restricted"]
    item = api(admin, "POST", f"/projects/{restricted['project']}/items", {
        "title": restricted["title"], "description_md": restricted["description_md"],
        "state": "done", "workload": "light",
    })
    if item["ref"] != restricted["ref"]:
        raise RuntimeError("Unexpected restricted source reference")
    if probe.client:
        wait_for(lambda: probe.document(project_ids[restricted["project"]], f"ticket-{item['id']}"),
                 "restricted source index")
    return keys["reader"], measurements


def questions(fixture):
    for case in fixture["cases"]:
        for query in case["queries"]:
            yield {
                "id": case["id"] + "/" + query["mode"], "project": case["project"],
                "ref": case["tickets"][0]["ref"],
                **{name: case[name] for name in ("required", "evidence", "forbidden", "action")},
                **query,
            }
    yield fixture["irrelevant"]


def result_text(result):
    return "\n".join(block.text for block in result.content if block.type == "text")


def result_data(result):
    if result.isError:
        return None
    if result.structuredContent is not None:
        payload = result.structuredContent
        return payload.get("result", payload)
    blocks = [json.loads(block.text) for block in result.content if block.type == "text"]
    if len(blocks) == 1:
        return blocks[0]
    return blocks


def markers(question, content):
    if not question["evidence"]:
        return None
    lower = content.casefold()
    return all(any(alternative.casefold() in lower for alternative in group.split("|"))
               for group in question["evidence"])


async def measure(base, key, suite, warm, encoding, emit, *, lexical_retry=False):
    async with streamablehttp_client(base + "/mcp/", headers={"Authorization": "Bearer " + key},
                                     timeout=20, sse_read_timeout=30) as (read, write, _):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=30)) as session:
            started = time.perf_counter()
            await session.initialize()
            emit({"type": "mcp-initialize", "ms": round((time.perf_counter() - started) * 1000, 3)})
            for sample in range(warm + 1):
                todo = suite[:1] if sample == 0 else suite
                phase = "first-after-app-restart" if sample == 0 else "warm"
                for question in todo:
                    calls = []

                    async def call(name, **args):
                        start = time.perf_counter()
                        result = await session.call_tool(name, args)
                        ms = (time.perf_counter() - start) * 1000
                        content = result_text(result)
                        calls.append({"name": name, "args": args, "ms": round(ms, 3),
                                      "chars": len(content), "tokens": len(encoding.encode_ordinary(content)),
                                      "error": result.isError, "content": content})
                        return result

                    project = question["project"]
                    start_mode = question["mode"] == "start"
                    if start_mode and question.get("work_context"):
                        first = await call("get_work_context", ref=question["ref"])
                        full = result_data(first)
                        assert full and full["status"] == "full", question["id"]
                        context = full["context"]
                        assert {
                            "item", "plan", "parent_plan", "discussion", "assignment",
                            "guardrails", "stop_conditions", "knowledge",
                        } <= context.keys()
                        assert markers(question, result_text(first)), question["id"]
                        entries = context["knowledge"]
                        tokens = len(encoding.encode_ordinary(json.dumps(entries, indent=2, ensure_ascii=False))) if entries else 0
                        for entry in entries:
                            assert entry["url"].startswith(base + "/"), entry
                        if question["id"].startswith("future-run/"):
                            assert not entries
                        delta = await call("get_work_context", ref=question["ref"], previous_revision=full["revision"])
                        resumed = result_data(delta)
                        assert resumed and resumed["status"] == "unchanged" and resumed["context"] == {}
                        emit({"type": "question", "id": question["id"], "phase": phase, "sample": sample,
                              "prompt": question["prompt"], "prompt_tokens": len(encoding.encode_ordinary(question["prompt"])),
                              "additional_tokens": tokens, "sources": [entry["url"] for entry in entries],
                              "memory_markers": None, "all_markers": True, "denied": None,
                              "restricted_text_returned": RESTRICTED_MARKER in result_text(first),
                              "calls": calls[:1]})
                        emit({"type": "work-context-resume", "id": question["id"], "phase": phase,
                              "call": calls[1]})
                        continue
                    if start_mode:
                        await call("load_memory", project=project, ticket_ref=question["ref"])
                        await call("get_work_context", ref=question["ref"])
                        item = await call("get_item", ref=question["ref"])
                        refs = {question["ref"]}
                        related = (result_data(item) or {}).get("relations", {}).get("relates_to", [])
                        for ref in related[:2]:
                            if ref.startswith(project + "-") and ref not in refs:
                                await call("get_item", ref=ref)
                                refs.add(ref)
                    elif lexical_retry and question.get("retry_recall"):
                        await call("load_memory", project=project, query=question["prompt"])
                        await call("load_memory", project=project, query=question["retry_recall"])
                    else:
                        await call("load_memory", project=project, query=question["prompt"])
                        found = await call("list_items", project=project, query=question["search"], limit=5)
                        rows = result_data(found) or []
                        if lexical_retry and not rows and not found.isError and question.get("retry_search"):
                            found = await call("list_items", project=project, query=question["retry_search"], limit=5)
                            rows = result_data(found) or []
                        if isinstance(rows, dict):
                            rows = [rows]
                        refs = set()
                        for row in rows:
                            ref = row.get("ref", "")
                            if REF.fullmatch(ref) and ref.startswith(project + "-") and ref not in refs:
                                item = await call("get_item", ref=ref)
                                refs.add(ref)
                                related = (result_data(item) or {}).get("relations", {}).get("relates_to", [])
                                for linked in related[:2]:
                                    if linked.startswith(project + "-") and linked not in refs and len(refs) < 3:
                                        await call("get_item", ref=linked)
                                        refs.add(linked)
                            if len(refs) >= 3:
                                break
                    denied = None
                    if question.get("denied_ref"):
                        denial = await call("get_item", ref=question["denied_ref"])
                        denied = denial.isError and "403" in result_text(denial)
                    content = "\n".join(call["content"] for call in calls)
                    emit({"type": "question", "id": question["id"], "phase": phase, "sample": sample,
                          "prompt": question["prompt"], "prompt_tokens": len(encoding.encode_ordinary(question["prompt"])),
                          "memory_markers": markers(question, calls[0]["content"]),
                          "all_markers": markers(question, content), "denied": denied,
                          "restricted_text_returned": RESTRICTED_MARKER in content,
                          "calls": calls})


def distribution(values):
    return {"n": len(values), "p50": round(statistics.median(values), 3),
            "p95_nearest_rank": round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 3)}


def summarize(events):
    phases = defaultdict(list)
    for event in events:
        if event["type"] == "question":
            phases[event["phase"]].append(event)
    return {
        phase: {
            "recall_ms": distribution([row["calls"][0]["ms"] for row in rows]),
            "recall_chars": distribution([row["calls"][0]["chars"] for row in rows]),
            "recall_tokens": distribution([row["calls"][0]["tokens"] for row in rows]),
            "ticket_search_ms": distribution(searches) if (searches := [
                call["ms"] for row in rows for call in row["calls"] if call["name"] == "list_items"
            ]) else None,
            "question_ms": distribution([sum(call["ms"] for call in row["calls"]) for row in rows]),
            "question_tool_calls": distribution([len(row["calls"]) for row in rows]),
            "question_tool_tokens": distribution([sum(call["tokens"] for call in row["calls"]) for row in rows]),
            "question_input_content_tokens": distribution([
                row["prompt_tokens"] + sum(call["tokens"] for call in row["calls"]) for row in rows
            ]),
            "recall_errors": sum(row["calls"][0]["error"] for row in rows),
            "tool_errors": sum(call["error"] for row in rows for call in row["calls"]),
            "restricted_text_returned": sum(row["restricted_text_returned"] for row in rows),
            "marker_matches": sum(row["all_markers"] is True for row in rows),
            "memory_marker_matches": sum(row["memory_markers"] is True for row in rows),
        }
        for phase, rows in phases.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Disposable source snapshot")
    parser.add_argument("--revision", required=True, help="Revision and any snapshot fingerprint")
    index = parser.add_mutually_exclusive_group(required=True)
    index.add_argument("--hindsight-port", type=int, help="Port of a fresh local Hindsight backend")
    index.add_argument("--without-index", action="store_true", help="Measure the unavailable-index control")
    parser.add_argument("--warm", type=int, default=2)
    parser.add_argument("--work-context", action="store_true",
                        help="Measure the one-call local start and unchanged resume against the same fixtures")
    parser.add_argument("--lexical-retry", action="store_true",
                        help="Measure the optional lexical follow-ups for translated queries")
    parser.add_argument("--question", action="append", metavar="ID",
                        help="Measure only the given question ID (repeatable)")
    parser.add_argument("--output", type=Path, required=True, help="New JSONL output outside the checkout")
    args = parser.parse_args()
    if args.warm < 1:
        parser.error("--warm must be positive")
    if args.work_context and not args.without_index:
        parser.error("--work-context uses local storage without Hindsight")
    fixture = json.loads(FIXTURE.read_text())
    suite = list(questions(fixture))
    if args.question:
        if unknown := set(args.question) - {question["id"] for question in suite}:
            parser.error(f"unknown question IDs: {', '.join(sorted(unknown))}")
        suite = [question for question in suite if question["id"] in args.question]
    if args.work_context:
        for question in suite:
            question["work_context"] = True
    encoding = tiktoken.get_encoding(ENCODING)
    setup = secrets.token_urlsafe(40)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    hindsight = f"http://127.0.0.1:{args.hindsight_port}" if args.hindsight_port else None
    probe = Probe(hindsight)
    if hindsight:
        wait_for(lambda: health(probe.client, "/health"), "Hindsight", timeout=900)
        banks = probe.client.get("/v1/default/banks")
        banks.raise_for_status()
        if banks.json().get("banks") != []:
            raise RuntimeError("Use a fresh Hindsight backend with no banks")

    with tempfile.TemporaryDirectory(prefix="synthetic-memory-") as directory, args.output.open("x") as output:
        events = []

        def emit(event):
            output.write(json.dumps(event, ensure_ascii=False) + "\n")
            output.flush()
            events.append(event)

        emit({"type": "configuration", "revision": args.revision, "tokenizer": ENCODING,
              "index": "hindsight" if hindsight else "local" if args.work_context else "disabled",
              "warm_per_question": args.warm,
              "question_count": len(suite), "budget_chars": 12000, "started": stamp(),
              "lexical_retry": args.lexical_retry})
        log = args.output.with_suffix(".server.log")
        with installation(args.source.resolve(), Path(directory), setup, hindsight, port, log) as (_, admin, _):
            seed_stamp, seed_started = stamp(), time.perf_counter()
            key, writes = seed(admin, setup, fixture, probe, local_pages=args.work_context)
            emit({"type": "seed", "start": seed_stamp, "end": stamp(), "page_writes": writes,
                  "ms": round((time.perf_counter() - seed_started) * 1000, 3),
                  "index": "hindsight" if hindsight else "local" if args.work_context else "disabled"})
        with installation(args.source.resolve(), Path(directory), "", hindsight, port, log) as (base, _, boot):
            emit({"type": "application-restart", "health_ms_upper_bound": round(boot * 1000, 3)})
            asyncio.run(measure(base, key, suite, args.warm, encoding, emit, lexical_retry=args.lexical_retry))
        summary = summarize(events)
        emit({"type": "summary", **summary})
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
