"""Session-local reply hints piggyback on successful MCP tool results.

No background task, ticket subscription rows or shared inbox read markers.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import ReadResourceContents
from mcp.types import CallToolResult, GetPromptResult, Prompt, PromptMessage, Resource, TextContent
from pydantic import AnyUrl

SKILL_URI = "hegemone://skills/"

MAX_WATCHED = 32
MAX_PENDING_CREATIONS = 50


def _canonical(ref):
    if not isinstance(ref,str) or len(ref)>80:
        return None
    key,separator,seq = ref.strip().rpartition('-')
    return f'{key.upper()}-{int(seq)}' if separator and key and seq.isdecimal() else None


def _tool_data(result):
    if isinstance(result,tuple) and len(result)==2 and isinstance(result[1],dict):
        return result[1]
    content = result.content if isinstance(result,CallToolResult) else result
    if isinstance(content,list):
        for part in content:
            if isinstance(part,TextContent):
                try:
                    value=json.loads(part.text)
                    if isinstance(value,dict):
                        return value
                except ValueError:
                    continue
    return {}


def _recommended(name, arguments, data):
    if data.get("dependency_review_required") or name in {"create_items", "review_dependencies", "relate_items"}:
        return "dependency-planning"
    item = data.get("item") or data
    if name in {"ask_question", "request_session_handoff", "get_open_questions"} or (
        item.get("human_test_by") or item.get("human_test_pending") or arguments.get("handover_md")
    ):
        return "human-handoff"
    if name == "update_item" and arguments.get("assignee"):
        return "agent-coordination"
    if (name in {"update_item", "set_state", "move_item"} and arguments.get("state") == "done"
            or name == "get_item" and item.get("state") == "in-progress"):
        return "delivery"
    return {
        "create_item": "ticket-management", "update_item": "ticket-management",
        "get_work_queue": "work-queue", "get_next_item": "work-queue",
        "load_memory": "memory", "set_memory": "memory", "get_memory_page": "memory",
        "get_inbox": "agent-coordination", "get_my_issues": "agent-coordination",
    }.get(name)


def _with_hint(result, fields, hint):
    """Preserve list and string payloads. Keep JSON text in sync with structured records."""
    text = TextContent(type="text", text=hint)
    if isinstance(result, tuple):
        content, structured = result
        if "result" in structured:
            return [*content, text], {**structured, **fields}
        data = {**structured, **fields}
        return [TextContent(type="text", text=json.dumps(data, ensure_ascii=False))], data
    if isinstance(result, list):
        if len(result) == 1 and _tool_data(result):
            data = {**_tool_data(result), **fields}
            return [TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]
        return [*result, text]
    return result


@dataclass
class _Watch:
    cursors: OrderedDict[str, int | None] = field(default_factory=OrderedDict)
    pending_creations: OrderedDict[str, None] = field(default_factory=OrderedDict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def remember(self, ref, cursor=None):
        old = self.cursors.pop(ref, None)
        self.cursors[ref] = max(old or 0, cursor) if cursor is not None else old
        while len(self.cursors) > MAX_WATCHED:
            self.cursors.popitem(last=False)

    def remember_creation(self, ref: str) -> list[str]:
        self.pending_creations[ref] = None
        self.pending_creations.move_to_end(ref)
        if len(self.pending_creations) > MAX_PENDING_CREATIONS:
            self.pending_creations.popitem(last=False)
        project = ref.rsplit('-', 1)[0]
        return [
            pending for pending in self.pending_creations
            if pending.rsplit('-', 1)[0] == project
        ]


class SessionUpdatesMCP(FastMCP):
    def __init__(self, *args, notification_client, notification_key, skill_request, **kwargs):
        self._skill_request = skill_request
        self._notification_client = notification_client
        self._notification_key = notification_key
        self._watches: weakref.WeakKeyDictionary[Any, tuple[bytes, _Watch]] = weakref.WeakKeyDictionary()
        super().__init__(*args, **kwargs)

    async def list_resources(self):
        return [
            Resource(uri=AnyUrl(SKILL_URI + entry["name"]), name=entry["name"],
                     description=entry["when_to_use"], mimeType="text/markdown", _meta=entry)
            for entry in await self._skill_request(self.get_context())
        ]

    async def list_prompts(self):
        return [
            Prompt(name=entry["name"], description=entry["when_to_use"], _meta=entry)
            for entry in await self._skill_request(self.get_context())
        ]

    async def read_resource(self, uri):
        if not str(uri).startswith(SKILL_URI):
            raise ValueError("Unknown skill resource")
        doc = await self._skill_request(self.get_context(), str(uri)[len(SKILL_URI):])
        body = doc.pop("body_md")
        return [ReadResourceContents(content=body, mime_type="text/markdown", meta=doc)]

    async def get_prompt(self, name, arguments=None):
        if arguments:
            raise ValueError("Skill prompts do not accept arguments")
        doc = await self._skill_request(self.get_context(), name)
        body = doc.pop("body_md")
        return GetPromptResult(description=doc["description"], _meta=doc, messages=[
            PromptMessage(role="user", content=TextContent(type="text", text=body)),
        ])

    async def _poll(self, watch, key, only=None):
        if not watch.cursors:
            return None
        try:
            async with self._notification_client(key) as client:
                response = await client.get('/api/v1/me/session-updates',
                                            params={'cursors':json.dumps({only:watch.cursors[only]} if only else watch.cursors)})
                response.raise_for_status()
                data = response.json()
            for ref in data['unavailable']:
                watch.cursors.pop(ref,None)
            for ref,cursor in data['cursors'].items():
                if ref in watch.cursors:
                    watch.cursors[ref] = cursor
            return data if data.get('updates') else None
        except Exception:
            # Notification failure must not fail a successful primary operation.
            # Keep cursors so a later successful request can retry the read.
            return None

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        ctx = self.get_context()
        try:
            session = ctx.session
        except (ValueError, LookupError):
            return await super().call_tool(name, arguments)
        key = self._notification_key(ctx)
        identity = hashlib.sha256(key.encode()).digest()
        existing = self._watches.get(session)
        if existing is None or existing[0] != identity:
            watch = _Watch()
            self._watches[session] = (identity, watch)
        else:
            watch = existing[1]
        # A first question may be answered before its result reaches the client.
        # Establish its baseline before asking, not after a possible answer.
        if name in ('ask_question', 'request_session_handoff') and _canonical(arguments.get('ref')) is not None:
            ref = _canonical(arguments['ref'])
            async with watch.lock:
                if ref not in watch.cursors:
                    watch.remember(ref)
                    await self._poll(watch,key,only=ref)
        result = await super().call_tool(name, arguments)
        if self._notification_key(ctx) != key:
            return result
        async with watch.lock:
            if name in ('get_item', 'get_next_item'):
                item = _tool_data(result)
                if name == 'get_next_item':
                    item = item.get('item') or {}
                if isinstance(item.get('ref'),str):
                    watch.remember(item['ref'], item.get('last_event_id'))
            if name == 'create_item':
                item = _tool_data(result)
                ref = _canonical(item.get('ref'))
                if ref is not None:
                    pending = watch.remember_creation(ref)
                    if len(pending) > 1:
                        refs = json.dumps(pending)
                        step = (
                            "Controleer de afhankelijkheden tussen deze tickets. Voeg "
                            "benodigde relaties toe via relate_items en roep daarna "
                            f"review_dependencies(refs={refs}) aan. Geef een "
                            "independent_reason mee voor onafhankelijke tickets."
                        )
                        next_step = item.get('next_step')
                        item = {
                            **item,
                            'dependency_review_required': True,
                            'unreviewed_items': pending,
                            'next_step': f'{next_step}\n\n{step}' if next_step else step,
                        }
                        content = TextContent(type='text', text=json.dumps(item, ensure_ascii=False, indent=2))
                        result = [content], item
            if name == 'review_dependencies':
                for ref in _tool_data(result).get('reviewed_refs', []):
                    watch.pending_creations.pop(ref, None)
            skill = _recommended(name, arguments, _tool_data(result))
            if skill:
                hint = f'get_skill(name="{skill}")'
                result = _with_hint(result, {"recommended_skill": skill, "skill_hint": hint}, hint)
            notice = await self._poll(watch,key)
        if not notice:
            return result
        text = TextContent(type='text',text=notice['notice'])
        if isinstance(result,tuple) and len(result)==2 and isinstance(result[1],dict):
            content, structured = result
            return [*content,text], {**structured,'_session_updates':notice['updates'],'_session_notice':notice['notice']}
        if isinstance(result,CallToolResult):
            return result.model_copy(update={'content':[*result.content,text]})
        if isinstance(result,list):
            return [*result,text]
        return result
