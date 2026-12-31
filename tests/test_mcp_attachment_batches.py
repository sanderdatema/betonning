"""Ticket image batches through the MCP tool and attachment API."""

import asyncio
import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from betonning import mcp_server
from test_mcp_server import mcp_env as mcp_env


def test_select_ticket_images_by_stable_ids(mcp_env):
    auth = {"Authorization": f"Bearer {mcp_env.state.mcp_test_key}"}
    client = TestClient(mcp_env)
    server = mcp_server.build_server()

    def create_ticket(title):
        response = client.post("/api/v1/projects/SOS/items", json={"title": title}, headers=auth)
        assert response.status_code == 201
        return response.json()["ref"]

    def upload(ref, data):
        response = client.post(
            f"/api/v1/items/{ref}/attachments",
            files={"file": ("screenshot.png", data, "image/png")},
            headers=auth,
        )
        assert response.status_code == 201
        return response.json()["id"]

    ref = create_ticket("Image review")
    png = b"\x89PNG\r\n\x1a\n"
    images = {upload(ref, png + bytes([i])): png + bytes([i]) for i in range(23)}
    unrelated_id = upload(create_ticket("Separate review"), png + b"unrelated")

    async def call(**kwargs):
        blocks = await server.call_tool("get_attachments", {"ref": ref, **kwargs})
        return json.loads(blocks[0].text), blocks

    async def scenario():
        ids = list(images)
        offset = 0
        all_ids = []
        while offset is not None:
            result, blocks = await call(offset=offset)
            assert len(result["items"]) <= 8
            for index, entry in enumerate(result["items"], start=offset + 1):
                attachment_id = entry["attachment_id"]
                assert entry["number"] == index
                assert entry["filename"] == "screenshot.png"
                image = blocks[entry["content_index"]]
                assert base64.b64decode(image.data) == images[attachment_id]
                all_ids.append(attachment_id)
            offset = result["next_offset"]
        assert all_ids == ids

        saved_id = ids[9]
        selected = [ids[-1], unrelated_id, saved_id]
        result, blocks = await call(attachment_ids=selected)
        first, missing, saved = result["items"]
        assert first["attachment_id"] == ids[-1]
        assert missing == {"number": 2, "attachment_id": unrelated_id, "status": "missing"}
        assert saved["number"] == 3 and saved["attachment_id"] == saved_id
        assert base64.b64decode(blocks[saved["content_index"]].data) == images[saved_id]

    asyncio.run(scenario())


def test_image_batch_pages_at_byte_limit_and_reports_missing_blob(monkeypatch):
    metadata = [
        {"id": i, "filename": "shot.png", "content_type": "image/png", "size": 6, "sha256": str(i)}
        for i in range(1, 4)
    ]
    fetched = []

    def request(req):
        if req.url.path == "/api/v1/items/TEST-1/attachments":
            return httpx.Response(200, json=metadata)
        media_id = req.url.path.rsplit("/", 1)[-1]
        fetched.append(media_id)
        if media_id == "2":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"123456")

    monkeypatch.setattr(mcp_server, "MAX_INLINE_ATTACHMENT_BYTES", 10)
    monkeypatch.setattr(mcp_server, "_resolve_key", lambda ctx: "fixture")
    monkeypatch.setattr(
        mcp_server, "_client",
        lambda key: httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(request)),
    )

    first, *_ = asyncio.run(mcp_server.get_attachments("TEST-1"))
    assert first["next_offset"] == 1
    assert fetched == ["1"]
    second, *images = asyncio.run(mcp_server.get_attachments("TEST-1", offset=1))
    assert second["next_offset"] is None
    assert [i["status"] for i in second["items"]] == ["missing", "ok"]
    assert len(images) == 1
    assert fetched == ["1", "2", "3"]


def test_image_batch_stops_when_ticket_access_is_denied(monkeypatch):
    def request(req):
        assert req.url.path == "/api/v1/items/TEST-1/attachments"
        return httpx.Response(403, json={"detail": "Project denied"})

    monkeypatch.setattr(mcp_server, "_resolve_key", lambda ctx: "fixture")
    monkeypatch.setattr(
        mcp_server, "_client",
        lambda key: httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(request)),
    )

    with pytest.raises(RuntimeError, match="403: Project denied"):
        asyncio.run(mcp_server.get_attachments("TEST-1", attachment_ids=[1]))
