"""Local client for source documents and scoped memory retrieval."""

from __future__ import annotations

import hashlib
import json
from urllib.parse import quote, urlsplit

import httpx
from starlette.exceptions import HTTPException

from .config import env, raw_env

_DOCKER_URL = "http://hindsight:8888"


class HindsightUnavailable(HTTPException):
    def __init__(self, detail: str = "Hindsight source unavailable or inconsistent"):
        super().__init__(503, detail)


def enabled() -> bool:
    return bool(env("HEGEMONE_HINDSIGHT_URL"))


def bank_id(project_id: int | None, *, history: bool = False) -> str:
    bank = "hegemone-global" if project_id is None else f"hegemone-project-{int(project_id)}"
    return bank + "-history" if history else bank


def document_id(row, *, history: bool = False) -> str:
    return f"{'revision' if history else 'page'}-{int(row['id'])}"


def _request(method, bank, path="", *, payload=None, missing=False):
    base = env("HEGEMONE_HINDSIGHT_URL", "").rstrip("/")
    try:
        location = urlsplit(base)
        loopback = (
            location.scheme in {"http", "https"}
            and location.hostname in {"127.0.0.1", "::1", "localhost"}
            and not (location.username or location.password or location.query or location.fragment)
        )
        docker = base == _DOCKER_URL and raw_env("HEGEMONE_HINDSIGHT_ALLOW_DOCKER") == "true"
        if not (loopback or docker):
            raise HindsightUnavailable()
        key = env("HEGEMONE_HINDSIGHT_API_KEY")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        # CPU inference in Compose can take longer than the native provider.
        timeout = 300 if docker and method == "POST" and path == "/memories" else 180
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout, connect=3)) as client:
            response = client.request(method, f"{base}/v1/default/banks/{quote(bank, safe='')}{path}",
                                      json=payload, headers=headers)
        if response.status_code == 404 and missing:
            return None
        response.raise_for_status()
        return response.json() if response.content else {}
    except (httpx.HTTPError, ValueError):
        raise HindsightUnavailable() from None


def ensure_bank(bank: str):
    if _request("GET", bank, "/config", missing=True) is not None:
        return
    settings = {"name": bank, "enable_observations": True}
    if bank.endswith("-history"):
        settings.update(enable_observations=False, retain_extraction_mode="chunks")
    _request("PUT", bank, payload=settings)


def write_document(bank, identifier, row):
    body = row["body_md"]
    metadata = {k: v for k, v in row.items() if k != "body_md"}
    # Preserve leading/trailing whitespace even when the extraction engine strips it.
    prefix = body[:len(body) - len(body.lstrip())]
    middle = body[len(prefix):]
    suffix = middle[len(middle.rstrip()):]
    metadata["_edge"] = [prefix, suffix]
    metadata["_sha256"] = hashlib.sha256(body.encode()).hexdigest()
    item = {"document_id": identifier, "content": body.strip() or "[empty source]",
            "metadata": {"hegemone": json.dumps(metadata, ensure_ascii=False, sort_keys=True)}}
    stamp = row.get("updated_at") or row.get("created_at")
    if stamp:
        item["timestamp"] = stamp
    _request("POST", bank, "/memories", payload={"items": [item], "async": False})


def dashboard_text(bank, identifier):
    """Read the current document instead of trusting a possibly stale recall chunk."""
    if not identifier or identifier in {".", ".."}:
        return None
    doc = _request("GET", bank, "/documents/" + quote(identifier, safe=""), missing=True)
    if doc is None:
        return None
    if not isinstance(doc.get("original_text"), str):
        raise HindsightUnavailable()
    return doc["original_text"]


def read_document(bank, identifier):
    doc = _request("GET", bank, "/documents/" + quote(identifier, safe=""), missing=True)
    if doc is None:
        return None
    try:
        # Current documents can be edited in the official dashboard. An edit
        # can replace the import metadata. History remains immutable.
        current = identifier.startswith("page-") and not bank.endswith("-history")
        if current and not (doc.get("document_metadata") or {}).get("hegemone"):
            if not isinstance(doc.get("original_text"), str):
                raise HindsightUnavailable()
            return {"body_md": doc["original_text"]}
        metadata = json.loads(doc["document_metadata"]["hegemone"])
        prefix, suffix = metadata.pop("_edge")
        expected = metadata.pop("_sha256")
        text = doc["original_text"]
        body = prefix + text + suffix
        if hashlib.sha256(body.encode()).hexdigest() != expected:
            if text != "[empty source]" or hashlib.sha256((prefix + suffix).encode()).hexdigest() != expected:
                if current:
                    return {"body_md": text}
                raise ValueError
            body = prefix + suffix
        return {**metadata, "body_md": body}
    except (KeyError, TypeError, AttributeError, ValueError):
        raise HindsightUnavailable() from None


def delete_document(bank, identifier):
    _request("DELETE", bank, "/documents/" + quote(identifier, safe=""), missing=True)


def recalled_pages(bank, query, budget):
    result = _request("POST", bank, "/memories/recall", missing=True, payload={
        "query": query[:4000], "budget": "low", "max_tokens": max(64, min(2048, budget // 4)),
        "types": ["world", "experience"], "include": {"chunks": {}, "entities": None},
    })
    if result is None:
        return {}
    chunks = result.get("chunks") or {}
    matches: dict[str, str] = {}
    for item in result["results"]:
        identifier = item.get("document_id")
        if identifier:
            chunk = chunks.get(item.get("chunk_id"), {})
            matches.setdefault(identifier, chunk.get("text", ""))
    return matches
