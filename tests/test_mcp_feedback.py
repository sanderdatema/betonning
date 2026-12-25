import asyncio
from types import SimpleNamespace
from uuid import UUID

from betonning import mcp_server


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
        await server.call_tool("submit_feedback", {**args, "existing_ref": "DEMO-1"})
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
