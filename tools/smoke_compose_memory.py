"""Verify standalone knowledge and restore with isolated Compose projects."""

from __future__ import annotations

import argparse
import asyncio
from datetime import timedelta
import json
from pathlib import Path
import secrets
import tempfile
import uuid

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from smoke_container import SmokeFailure, command, failure_message, response

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "/api/v1/projects/SMOKE"
SOURCES = {
    "weather-station": "The volunteer weather station records rainfall with a copper gauge.",
    "getijdenmeter": "De getijdenmeter van de haven wordt elke dinsdag gekalibreerd.",
}


def compose(project, env_file, *args, **kwargs):
    if args[0] == "up":
        print(f"Starting Compose project {project}", flush=True)
    return command(
        "docker", "compose", "--project-name", project,
        "--env-file", str(env_file), "--file", str(ROOT / "compose.yaml"),
        "--file", str(env_file.with_name("image.json")),
        *args, **kwargs,
    )


def origin(project, env_file, service, port):
    binding = compose(project, env_file, "port", service, str(port))
    if not binding.startswith("127.0.0.1:"):
        raise SmokeFailure(f"{service} is not bound to loopback")
    return "http://" + binding


def add_source(client, slug, body):
    page = response(client, "POST", PROJECT + "/wiki", expected=201,
                    json={"slug": slug, "title": slug, "body_md": body})
    if response(client, "GET", PROJECT + "/wiki/" + slug)["body_md"] != body:
        raise SmokeFailure("New source bytes differ")
    return page


async def verify_recall(base, key):
    async with streamablehttp_client(
        base + "/mcp/", headers={"Authorization": "Bearer " + key},
        timeout=30, sse_read_timeout=30,
    ) as (read, write, _):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=30)) as session:
            await session.initialize()
            for project in ("SMOKE", "OTHER"):
                result = await session.call_tool("load_memory", {"project": project, "query": "[[weather-station]] [[getijdenmeter]]"})
                content = "\n".join(block.text for block in result.content if block.type == "text")
                if result.isError or any(
                    (body in content) != (project == "SMOKE") for body in SOURCES.values()
                ):
                    raise SmokeFailure(f"Unexpected scoped memory for {project}")


def volumes(project, env_file, directory, restore=False):
    archive = directory / "hegemone.tar"
    args = ("run", "--rm", "--no-deps", "-T", "--entrypoint", "tar", "hegemone", "-C", "/data")
    if restore:
        with archive.open("rb") as source:
            compose(project, env_file, *args, "-xf", "-", "--no-same-owner", stdin=source)
    else:
        with archive.open("wb") as target:
            compose(project, env_file, *args, "-cf", "-", ".", stdout=target)


def run(directory, image):
    project = "memory-smoke-" + uuid.uuid4().hex[:12]
    restored = project + "-restore"
    setup = secrets.token_urlsafe(40)
    env_file = directory / "fixture.env"
    env_file.touch(mode=0o600)
    env_file.with_name("image.json").write_text(json.dumps({"services": {"hegemone": {"image": image}}}))
    env_file.write_text(
        f"HEGEMONE_MEDIA_SECRET={secrets.token_urlsafe(40)}\nHEGEMONE_SETUP_TOKEN={setup}\n"
        "HEGEMONE_PORT=0\n"
    )

    def up(name, *args):
        compose(name, env_file, "up", "-d", "--wait", "--wait-timeout", "90", *args)

    def app_origin(name):
        return origin(name, env_file, "hegemone", 8000)

    try:
        if compose(project, env_file, "config", "--services").splitlines() != ["hegemone"]:
            raise SmokeFailure("Expected one standalone Compose service")
        up(project, "--no-build")
        container = compose(project, env_file, "ps", "-q", "hegemone")
        published = command("docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}", container)
        if set(json.loads(published) or {}) != {"8000/tcp"}:
            raise SmokeFailure("Unexpected published ports")
        base = app_origin(project)
        with httpx.Client(base_url=base, timeout=20, trust_env=False) as client:
            admin = response(client, "POST", "/api/v1/setup", expected=201,
                             headers={"X-Setup-Token": setup},
                             json={"handle": "operator", "display_name": "Operator", "locale": "en"})
            headers = {"Authorization": "Bearer " + admin["api_key"]}
            client.headers.update(headers)
            response(client, "POST", "/api/v1/onboarding/project", expected=201,
                     json={"key": "SMOKE", "name": "Smoke project"})
            response(client, "POST", "/api/v1/onboarding/complete")
            response(client, "POST", "/api/v1/projects", expected=201,
                     json={"key": "OTHER", "name": "Other project"})
            task = response(client, "POST", PROJECT + "/items", expected=201,
                            json={"title": "Synthetic Compose task"})
            attachment = response(client, "POST", f"/api/v1/items/{task['ref']}/attachments",
                                  expected=201, files={"file": ("sample.md", b"fixture", "text/plain")})

            pages = {slug: add_source(client, slug, body) for slug, body in SOURCES.items()}
            asyncio.run(verify_recall(base, admin["api_key"]))

        compose(project, env_file, "stop", "hegemone")
        volumes(project, env_file, directory)
        compose(project, env_file, "down", "-v")
        volumes(restored, env_file, directory, restore=True)
        up(restored, "--no-build")
        with httpx.Client(base_url=app_origin(restored), headers=headers, trust_env=False, timeout=20) as client:
            response(client, "GET", "/api/v1/items/" + task["ref"])
            attachment_reply = client.get(attachment["url"])
            if attachment_reply.status_code != 200 or attachment_reply.content != b"fixture":
                raise SmokeFailure("Restored attachment mismatch")
            for slug, page in pages.items():
                path = PROJECT + "/wiki/" + slug
                if response(client, "GET", path) != page:
                    raise SmokeFailure("Restored page differs")
                revision, = response(client, "GET", path + "/revisions")
                version = response(client, "GET", f"{path}/revisions/{revision['id']}")
                if version["revision"]["body_md"] != SOURCES[slug]:
                    raise SmokeFailure("Restored source history differs")
            asyncio.run(verify_recall(str(client.base_url).rstrip("/"), admin["api_key"]))
    finally:
        for name in (restored, project):
            compose(name, env_file, "down", "-v")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="hegemone:local")
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="betonning-memory-smoke-") as directory:
            run(Path(directory), args.image)
        print(json.dumps({"ok": True, "checks": ["standalone_compose", "scoped_recall", "restore", "revision_history"]}))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": failure_message(exc)}))
        raise SystemExit(1) from None
