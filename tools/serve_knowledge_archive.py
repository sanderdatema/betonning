"""Serve a private installation copy on loopback for knowledge export."""

import argparse
import os
from pathlib import Path

from fastapi import Response
import uvicorn

from archive_knowledge import safe_stat, secure_directory
from betonning.server import create_app


def application(workspace):
    directory = secure_directory(workspace)
    database = directory / "source.sqlite3"
    safe_stat(database)
    app = create_app(database, archive_source=True, enable_mcp=False,
                     llm_client=None, embed_client=None)

    @app.middleware("http")
    async def read_only(request, call_next):
        if request.method not in {"GET", "HEAD"}:
            return Response(status_code=405, headers={"Allow": "GET, HEAD"})
        return await call_next(request)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    os.umask(0o077)
    uvicorn.run(application(args.workspace), host="127.0.0.1", port=args.port)
