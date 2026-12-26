import asyncio
from types import SimpleNamespace
from uuid import UUID

from betonning import mcp_server
from test_mcp_server import agent_env as agent_env, isolated_mcp_configuration as isolated_mcp_configuration


def test_feedback_uses_session_identity_and_authenticated_http(monkeypatch):
    calls = []

    class Session:
        pass

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, **kwargs):
            calls.append((method, path, kwargs["json"]))
            return SimpleNamespace(raise_for_status=lambda: None, content=b"{}", json=lambda: {"status": "received"})

    keys = []
    monkeypatch.setattr(mcp_server, "_client", lambda key: keys.append(key) or Client())
    monkeypatch.setattr(mcp_server, "_resolve_key", lambda ctx=None: "test-agent")
    server = mcp_server.build_server()
    ctx = SimpleNamespace(session=Session())
    monkeypatch.setattr(server, "get_context", lambda: ctx)
    args = {"category": "bug", "title": "Queue view fails", "description": "The queue returns a server error."}

    async def scenario():
        await server.call_tool("submit_feedback", args)
        await server.call_tool("submit_feedback", {
            **args, "existing_ref": "DEMO-1",
            "source_refs": ["DEMO-2"], "source_refs_consent": True,
            "additional_evidence": "The queue also fails after a page refresh.",
        })
        ctx.session = Session()
        await server.call_tool("submit_feedback", args)
        await mcp_server.submit_feedback(**args)

    asyncio.run(scenario())
    assert keys == ["test-agent"] * 4
    assert all(method == "POST" and path == "/api/v1/feedback" for method, path, _ in calls)
    ids = [body["session_id"] for _, _, body in calls]
    assert all(str(UUID(value)) == value for value in ids)
    assert ids[0] == ids[1] and len({ids[0], ids[2], ids[3]}) == 3
    assert calls[1][2]["existing_ref"] == "DEMO-1"
    assert calls[1][2]["source_refs"] == ["DEMO-2"]
    assert calls[1][2]["source_refs_consent"] is True
    assert calls[1][2]["additional_evidence"] == "The queue also fails after a page refresh."
    assert "source_refs" not in calls[0][2]


def test_invitation_only_on_unexpected_failures():
    import httpx
    import pytest

    async def scenario():
        for path, code, invite in (("/api/v1/items/DEMO-1", 500, True),
                                    ("/api/v1/feedback", 500, False),
                                    ("/api/v1/skills/feedback", 503, False),
                                    ("/api/v1/items/DEMO-1", 403, False)):
            transport = httpx.MockTransport(lambda req: httpx.Response(code, json={"detail": "fixture"}))
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                with pytest.raises(RuntimeError, match="fixture") as error:
                    await mcp_server._call(client, "GET", path)
                assert ("get_skill" in str(error.value)) == invite

    asyncio.run(scenario())


def test_mcp_feedback_reaches_the_backlog_once(client, auth, conn, project, monkeypatch):
    import json
    import httpx
    from betonning.repo import users

    _, token = users.create(conn, handle="observer", display_name="Observer")
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", project)
    monkeypatch.setenv("BETONNING_API_KEY", token)
    monkeypatch.setattr(mcp_server, "_client", lambda key: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app), base_url="http://test",
        headers={"Authorization": f"Bearer {key}"}))
    server = mcp_server.build_server()

    class Session:
        pass

    ctx = SimpleNamespace(session=Session())
    monkeypatch.setattr(server, "get_context", lambda: ctx)

    async def scenario():
        async def submit(**kwargs):
            payload = {"category": "bug", "title": "Project queue filter fails",
                       "description": "Filtering by label hides every task.", "source_project": project,
                       "tool": "get_work_queue", **kwargs}
            result = await server.call_tool("submit_feedback", payload)
            return json.loads(result[0].text)

        assert (await submit())["status"] == "created"
        assert (await submit())["status"] == "already_reported"
        ctx.session = Session()
        title = "Project queue label filter fails"
        candidate = await submit(title=title)
        assert candidate["status"] == "possible_duplicate"
        matched = await submit(title=title, existing_ref=candidate["candidates"][0]["ref"])
        assert matched == {"status": "matched", "ref": "SOS-1", "reports": 2}

    asyncio.run(scenario())
    listing = client.get("/api/v1/projects/SOS/items", headers=auth).json()
    assert len(listing) == 1 and listing[0]["state"] == "backlog"
    item = client.get("/api/v1/items/SOS-1", headers=auth).json()
    assert item["feedback"]["reports"] == 2 and item["feedback"]["agents"] == 1
    assert item["feedback"]["projects"] == 1 and not item["comments"]


def test_list_feedback_tool_and_direct_match(agent_env, monkeypatch):
    import json
    monkeypatch.setenv("HEGEMONE_FEEDBACK_PROJECT", "SOS")
    server = mcp_server.build_server()

    async def scenario():
        assert "list_feedback" in {tool.name for tool in await server.list_tools()}
        await mcp_server.submit_feedback("bug", "Lost scroll position", "Opening a card resets the board.")
        response = await server.call_tool("list_feedback", {"limit": 1})
        rows = json.loads(response[0].text)["items"]
        match = await mcp_server.submit_feedback("bug", "Unexpected jump to top",
                                                  "Selecting a ticket moves the viewport.",
                                                  existing_ref=rows[0]["ref"])
        assert match == {"ref": "SOS-1", "status": "matched", "reports": 2}

    asyncio.run(scenario())
