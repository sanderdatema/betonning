"""Opt-in integration test: CADDY_BIN=/path/to/caddy pytest tests/test_maintenance_proxy.py."""

import asyncio
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from betonning import db
from betonning.repo import users


CADDY = os.environ.get("CADDY_BIN")
pytestmark = pytest.mark.skipif(not CADDY, reason="set CADDY_BIN to a Caddy executable")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(url, process):
    for _ in range(100):
        if process.poll() is not None:
            raise AssertionError("local process exited before becoming ready")
        try:
            return httpx.get(url, timeout=0.2)
        except httpx.TransportError:
            time.sleep(0.1)
    raise AssertionError("local process did not become ready")


def test_maintenance_and_recovery(tmp_path):
    app_port, proxy_port = free_port(), free_port()
    db_path = tmp_path / "app.db"
    db.init_db(db_path).close()
    conn = db.connect(db_path)
    _, key = users.create(conn, handle="person", display_name="Person", kind="human")
    conn.close()
    sentinel = tmp_path / "not-ready"
    launcher = tmp_path / "app.py"
    launcher.write_text('''\
import os
from pathlib import Path
import uvicorn
from betonning.server import create_app
from starlette.responses import Response
app = create_app(os.environ["TEST_DB"], enable_dispatcher=False, enable_mcp=True)
class Readiness:
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/health" and Path(os.environ["TEST_NOT_READY"]).exists():
            await Response("starting", status_code=503)(scope, receive, send)
        elif scope["type"] == "http" and scope["path"] == "/fixture":
            body = await receive()
            with open(os.environ["TEST_REQUESTS"], "ab") as requests:
                requests.write(body.get("body", b"") + b"\\n")
            await Response("upstream response", status_code=503, headers={"x-fixture": "upstream"})(scope, receive, send)
        else:
            await app(scope, receive, send)
uvicorn.run(Readiness(), host="127.0.0.1", port=int(os.environ["TEST_PORT"]), log_level="error", lifespan="on")
''')
    snippet = Path(__file__).resolve().parents[1] / "deploy/Caddyfile.maintenance"
    config = tmp_path / "Caddyfile"
    config.write_text(f'{{\n admin off\n auto_https off\n}}\nimport "{snippet}"\nhttp://127.0.0.1:{proxy_port} {{\n import betonning_with_maintenance\n}}\n')
    env = os.environ.copy()
    env.update(TEST_DB=str(db_path), TEST_NOT_READY=str(sentinel), TEST_PORT=str(app_port),
               BETONNING_UPSTREAM=f"127.0.0.1:{app_port}", BETONNING_BASE_URL=f"http://127.0.0.1:{app_port}",
               TEST_REQUESTS=str(tmp_path / "requests"))
    app = subprocess.Popen([sys.executable, str(launcher)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proxy = None
    base = f"http://127.0.0.1:{proxy_port}"

    async def mcp_probe():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=5) as client:
            async with streamable_http_client(base + "/mcp/", http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.list_tools()

    try:
        wait_for(f"http://127.0.0.1:{app_port}/health", app)
        proxy = subprocess.Popen([CADDY, "run", "--config", str(config), "--adapter", "caddyfile"],
                                 env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(base + "/health", proxy)
        assert asyncio.run(mcp_probe()).tools
        assert httpx.get(base + "/api/v1/projects").status_code == 401
        response = httpx.post(base + "/fixture", content=b"one write")
        assert response.status_code == 503 and response.text == "upstream response"
        assert response.headers["x-fixture"] == "upstream"
        assert (tmp_path / "requests").read_bytes() == b"one write\n"
        sentinel.touch()
        response = httpx.post(base + "/mcp/", content=b"test")
        assert response.status_code == 503 and response.headers["retry-after"] == "30"
        assert "temporarily unavailable" in response.text
        with pytest.raises(Exception) as exc:
            asyncio.run(mcp_probe())
        print("MCP client when unready:", repr(exc.value))
        sentinel.unlink()
        assert asyncio.run(mcp_probe()).tools
        app.terminate()
        app.wait(timeout=10)
        response = httpx.post(base + "/mcp/", content=b"test")
        assert response.status_code == 503 and response.headers["retry-after"] == "30"
        with pytest.raises(Exception) as exc:
            asyncio.run(mcp_probe())
        print("MCP client when stopped:", repr(exc.value))
        app = subprocess.Popen([sys.executable, str(launcher)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_for(f"http://127.0.0.1:{app_port}/health", app)
        assert asyncio.run(mcp_probe()).tools
    finally:
        for process in (proxy, app):
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
