import asyncio
import json

import pytest

from betonning import mcp_server
from test_mcp_server import (
    _ctx_without_auth,
    isolated_mcp_configuration as isolated_mcp_configuration,
    mcp_env as mcp_env,
)


def test_same_guides_across_routes(mcp_env):
    server = mcp_server.build_server()

    async def scenario():
        resources = await server.list_resources()
        prompts = await server.list_prompts()
        catalogue = await mcp_server.list_skills()
        assert len(resources) == len(prompts) == len(catalogue) == 9
        for resource, prompt, entry in zip(resources, prompts, catalogue, strict=True):
            assert prompt.name == entry["name"] == resource.name
            tool = await server.call_tool("get_skill", {"name": prompt.name})
            doc = json.loads(tool[0].text)
            body = doc.pop("body_md")
            read = (await server.read_resource(resource.uri))[0]
            message = await server.get_prompt(prompt.name)
            assert read.content == message.messages[0].content.text == body
            assert read.meta == message.meta == doc == entry
        with pytest.raises(RuntimeError, match="404"):
            await server.get_prompt("unknown")
        with pytest.raises(ValueError):
            await server.read_resource("hegemone://skills/../other")
    asyncio.run(scenario())


def test_no_stdio_credentials_for_http(mcp_env, monkeypatch):
    server = mcp_server.build_server()
    monkeypatch.setattr(server, "get_context", _ctx_without_auth)
    for operation in (server.list_prompts(), server.read_resource("hegemone://skills/delivery")):
        with pytest.raises(RuntimeError, match="Bearer"):
            asyncio.run(operation)


def test_http_skills_use_the_callers_credentials(tmp_path, monkeypatch):
    import httpx
    from fastapi.testclient import TestClient
    from betonning import db, server
    from betonning.repo import users
    from test_mcp_server import INITIALIZE, MCP_HEADERS

    path = tmp_path / "transport.db"
    conn = db.init_db(path)
    _, token = users.create(conn, handle="reader", display_name="Reader")
    conn.close()
    monkeypatch.setenv("BETONNING_API_KEY", "invalid-local-fallback")
    monkeypatch.setattr(mcp_server, "_client", lambda key: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={"Authorization": f"Bearer {key}"}))
    app = server.create_app(path, enable_dispatcher=False, enable_mcp=True)
    with TestClient(app) as client:
        headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
        handshake = client.post("/mcp/", json=INITIALIZE, headers=headers)
        headers["Mcp-Session-Id"] = handshake.headers["mcp-session-id"]
        client.post("/mcp/", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})

        def rpc(method, **params):
            response = client.post("/mcp/", headers=headers,
                                   json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params})
            return json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))["result"]

        assert len(rpc("resources/list")["resources"]) == len(rpc("prompts/list")["prompts"]) == 9
        resource = rpc("resources/read", uri="hegemone://skills/delivery")["contents"][0]
        prompt = rpc("prompts/get", name="delivery")
        tool = rpc("tools/call", name="get_skill", arguments={"name": "delivery"})
        doc = json.loads(tool["content"][0]["text"])
        assert resource["text"] == prompt["messages"][0]["content"]["text"] == doc["body_md"]
        assert resource["_meta"]["version"] == prompt["_meta"]["version"] == doc["version"]


def test_skill_hints_preserve_results(mcp_env, monkeypatch):
    from types import SimpleNamespace
    from test_webhooks import _instr

    class Session:
        pass

    server = mcp_server.build_server()
    ctx = SimpleNamespace(session=Session())
    monkeypatch.setattr(server, "get_context", lambda: ctx)

    async def scenario():
        batch = await server.call_tool("create_items", {"project": "SOS", "items": [
            {"title": "First"}, {"title": "Second"},
        ]})
        assert batch[1]["result"][0]["dependency_review_required"]
        assert batch[1]["recommended_skill"] == "dependency-planning"
        assert "get_skill" in batch[0][-1].text
        result = await server.call_tool("create_item", {
            "project": "SOS", "title": "Manual", "human_test_by": "person",
        })
        assert json.loads(result[0].text)["recommended_skill"] == "human-handoff"

    asyncio.run(scenario())
    for trigger, expected in (("assigned", True), ("participant", False)):
        response = _instr({"type": trigger, "mentioned_by": None, "addressed_to": None if expected else ["other"]},
                          {"work_allowed": True, "state": "todo"})
        assert ("hegemone-start-here" in response["instructions"]) == expected


def test_changed_skills_are_session_local(mcp_env, monkeypatch):
    from types import SimpleNamespace
    from betonning import agent_skills

    class Session:
        pass

    server = mcp_server.build_server()
    ctx = SimpleNamespace(session=Session())
    monkeypatch.setattr(server, "get_context", lambda: ctx)
    guide = agent_skills.guide
    revision = "A"

    def current(name):
        return {**guide(name), "version": revision, "body_md": revision}

    monkeypatch.setattr("betonning.api.skills.guide", current)

    async def scenario():
        nonlocal revision

        async def queue():
            response = await server.call_tool("get_work_queue", {"project": "SOS"})
            return json.loads(response[0].text)

        await server.read_resource("hegemone://skills/hegemone-start-here")
        await server.get_prompt("work-queue")
        assert "updated_skills" not in await queue()
        revision = "B"
        assert (await queue())["updated_skills"] == ["hegemone-start-here", "work-queue"]
        assert "updated_skills" not in await queue()
        result = await server.call_tool("get_skill", {"name": "work-queue"})
        assert json.loads(result[0].text)["body_md"] == "B"
        revision = "C"
        assert "work-queue" in (await queue())["updated_skills"]
        ctx.session = Session()
        assert "updated_skills" not in await queue()
    asyncio.run(scenario())
