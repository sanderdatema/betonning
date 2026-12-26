"""Transport for a single operator-configured product feedback inbox."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import hmac
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import HTTPException
import httpx

from .webhook_targets import pinned_target

PATH = "/api/v1/feedback/peer"


@dataclass(frozen=True)
class Peer:
    origin: str = ""
    send_secret: str = field(default="", repr=False)
    receive_sha256: str = field(default="", repr=False)

    def session_alias(self, agent_id: int, session_id: UUID) -> str:
        message = f"feedback:{agent_id}:{session_id}".encode()
        digest = hmac.digest(self.send_secret.encode(), message, "sha256")
        return str(UUID(bytes=digest[:16], version=4))

    def accepts(self, authorization: str) -> bool:
        scheme, _, secret = authorization.partition(" ")
        if not self.receive_sha256 or scheme.lower() != "bearer" or not re.fullmatch("[a-f0-9]{64}", secret):
            return False
        return hmac.compare_digest(hashlib.sha256(secret.encode()).hexdigest(), self.receive_sha256)


def load(db_path: str) -> Peer:
    path = Path(db_path).with_name("feedback-peer.json")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Peer()
    except (ValueError, OSError):
        raise ValueError("Cannot load feedback peer configuration") from None
    if isinstance(config, dict):
        if set(config) == {"receive_sha256"} and re.fullmatch("[a-f0-9]{64}", str(config["receive_sha256"])):
            return Peer(receive_sha256=str(config["receive_sha256"]))
        if set(config) == {"origin", "send_secret"} and re.fullmatch("[a-f0-9]{64}", str(config["send_secret"])):
            origin = str(config["origin"]).removesuffix("/")
            parsed = urlsplit(origin)
            if (parsed.scheme == "https" and parsed.hostname and not parsed.username
                    and not parsed.password and origin == "https://" + parsed.netloc
                    and re.fullmatch(r"[a-zA-Z0-9.-]+(:[0-9]{1,5})?", parsed.netloc)):
                return Peer(origin=origin, send_secret=str(config["send_secret"]))
    raise ValueError("Invalid feedback peer configuration")


async def _request(peer, method, params, payload):
    target, headers, extensions = await pinned_target(peer.origin + PATH)
    headers["Authorization"] = "Bearer " + peer.send_secret
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8) as client:
        response = await client.request(method, target, headers=headers, extensions=extensions,
                                        params=params, json=payload)
        response.raise_for_status()
        return response.json()


def exchange(peer, method, *, params=None, payload=None):
    """Run on a synchronous route's worker thread. Never replay a failed write locally."""
    try:
        result = asyncio.run(_request(peer, method, params, payload))
        if isinstance(result, dict) and "status" in result:
            return result
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            raise HTTPException(409, "Refresh the central feedback list before retrying.") from None
        if exc.response.status_code == 429:
            raise HTTPException(429, "Central feedback rate limit reached.") from None
    except (httpx.HTTPError, OSError, ValueError):
        pass
    raise HTTPException(502, "Central feedback inbox unavailable.")
