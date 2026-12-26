"""HTTP client calls for explicit work actions and revision-aware context."""

from __future__ import annotations

from mcp.server.fastmcp import Context


async def get_work_context(
    ref: str, previous_revision: str | None = None, ctx: Context | None = None,
) -> dict:
    """Read the task, plan sources, discussion, assignment, rules, and stop conditions.

    Pass the prior revision to receive only changed context sections. A full
    response replaces previous context. Active rules are binding. Proposals
    are informational. Read context before starting work the user authorized.
    """
    from .mcp_server import _call, _client, _resolve_key

    params = {"previous_revision": previous_revision} if previous_revision is not None else None
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/work-context", params=params)


async def start_work(
    ref: str, expected_revision: str, state: str | None = None, ctx: Context | None = None,
) -> dict:
    """Move explicitly authorized work to an existing started state.

    Read get_work_context and use its current revision. On a conflict, read
    the changes and stop if any stop condition applies. The response confirms
    the saved state. Do this before implementing or delegating.
    """
    from .mcp_server import _call, _client, _resolve_key

    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{ref}/start-work",
                           json={"expected_revision": expected_revision, "state": state})


async def pause_work(
    ref: str, expected_revision: str, reason: str, owner: str, next_step: str,
    state: str | None = None, ctx: Context | None = None,
) -> dict:
    """Move unfinished work to an existing unstarted state and record the reason.

    Give the next action and who owns it. This records the owner in the note
    and keeps the ticket assignment. Supply the revision you reviewed with
    get_work_context. Use complete_work for delivery and human test handoff.
    """
    from .mcp_server import _call, _client, _resolve_key

    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{ref}/pause-work", json={
            "expected_revision": expected_revision, "state": state,
            "reason": reason, "owner": owner, "next_step": next_step,
        })
