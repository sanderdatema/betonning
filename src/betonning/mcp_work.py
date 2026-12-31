"""HTTP client calls for explicit work actions and revision-aware context."""

from __future__ import annotations

from mcp.server.fastmcp import Context


async def get_work_context(
    ref: str, previous_revision: str | None = None, ctx: Context | None = None,
) -> dict:
    """Read task, plans, rules and stops. Pass previous_revision for changes. Always inspect
    freshness.review_recommended and verify older work against current decisions and code."""
    from .mcp_server import _call, _client, _resolve_key

    params = {"previous_revision": previous_revision} if previous_revision is not None else None
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/work-context", params=params)


async def start_work(
    ref: str, expected_revision: str, state: str | None = None, ctx: Context | None = None,
) -> dict:
    """Start authorized work using the reviewed get_work_context revision. On a stop follow the
    supplied next_step where available. Recheck context before retrying."""
    from .mcp_server import _call, _client, _resolve_key

    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{ref}/start-work",
                           json={"expected_revision": expected_revision, "state": state})


async def pause_work(
    ref: str, expected_revision: str, reason: str, owner: str, next_step: str,
    state: str | None = None, ctx: Context | None = None,
) -> dict:
    """Pause using the reviewed context revision. Record reason, owner and next step in a note.
    Assignment is preserved."""
    from .mcp_server import _call, _client, _resolve_key

    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{ref}/pause-work", json={
            "expected_revision": expected_revision, "state": state,
            "reason": reason, "owner": owner, "next_step": next_step,
        })
