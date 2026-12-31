"""Session-local reply hints piggyback on successful MCP tool results.

No background task, ticket subscription rows or shared inbox read markers.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from contextvars import ContextVar
from uuid import uuid4
from collections import OrderedDict
from dataclasses import dataclass, field
from collections.abc import Sequence
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import ReadResourceContents
from mcp.types import CallToolResult, ContentBlock, GetPromptResult, Prompt, PromptMessage, Resource, TextContent
from pydantic import AnyUrl

feedback_session_id: ContextVar[str | None] = ContextVar("feedback_session_id", default=None)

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
    if data.get("dependency_review_required") or name in {"create_items", "preview_impact", "review_dependencies", "relate_items"}:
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
        "get_work_package": "work-queue", "get_work_context": "ticket-management",
        "start_work": "ticket-management", "pause_work": "ticket-management",
        "complete_work": "delivery", "record_delivery": "delivery",
        "resume_project": "work-queue", "record_finding": "delivery", "list_evaluations": "delivery",
        "configure_assessment": "human-handoff",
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
    session_id: str = field(default_factory=lambda: str(uuid4()))
    cursors: OrderedDict[str, int | None] = field(default_factory=OrderedDict)
    pending_creations: OrderedDict[str, None] = field(default_factory=OrderedDict)
    versions: dict[str, str] = field(default_factory=dict)
    notified: dict[str, str] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def read_skill(self, doc):
        self.versions[doc["name"]] = doc["version"]
        self.notified.pop(doc["name"], None)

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

    async def list_tools(self):
        """Omit generated display titles while preserving every argument and constraint."""
        tools = await super().list_tools()
        for tool in tools:
            schema = tool.inputSchema
            properties = {}
            for name, parameter in schema.get("properties", {}).items():
                field = {k: v for k, v in parameter.items() if k != "title"}
                # A JSON Schema type array expresses the same nullable scalar
                # without repeating two schemas for every optional argument.
                options = field.get("anyOf", [])
                if len(options) == 2 and all(
                    set(option) == {"type"} and isinstance(option["type"], str)
                    for option in options
                ):
                    field["type"] = [option["type"] for option in field.pop("anyOf")]
                if field.get("default") is None:
                    field.pop("default", None)
                properties[name] = field
            tool.inputSchema = {k: v for k, v in schema.items() if k != "title"}
            tool.inputSchema["properties"] = properties
        return tools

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
        doc = await self._read_guide(str(uri)[len(SKILL_URI):])
        body = doc.pop("body_md")
        return [ReadResourceContents(content=body, mime_type="text/markdown", meta=doc)]

    async def get_prompt(self, name, arguments=None):
        if arguments:
            raise ValueError("Skill prompts do not accept arguments")
        doc = await self._read_guide(name)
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

    def _watch(self, ctx, key):
        try:
            session = ctx.session
        except (ValueError, LookupError, AttributeError):
            return None
        identity = hashlib.sha256(key.encode()).digest()
        existing = self._watches.get(session)
        if existing is None or existing[0] != identity:
            existing = (identity, _Watch())
            self._watches[session] = existing
        return existing[1]

    async def _read_guide(self, name):
        ctx = self.get_context()
        key = self._notification_key(ctx)
        doc = await self._skill_request(ctx, name)
        watch = self._watch(ctx, key)
        if watch is not None and self._notification_key(ctx) == key:
            async with watch.lock:
                watch.read_skill(doc)
        return doc

    async def _changed_guides(self, ctx, watch, skill):
        check = [n for n in ("hegemone-start-here", skill) if n in watch.versions]
        if not check:
            return []
        try:
            catalogue = await asyncio.wait_for(self._skill_request(ctx), timeout=2)
            versions = {entry["name"]: entry["version"] for entry in catalogue}
        except Exception:
            # A failed advisory read cannot invalidate or replay an accepted write.
            return []
        changed = []
        for name in check:
            version = versions.get(name)
            if version and version != watch.versions[name] and watch.notified.get(name) != version:
                watch.notified[name] = version
                changed.append(name)
        return changed

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        ctx = self.get_context()
        key = self._notification_key(ctx)
        watch = self._watch(ctx, key)
        if watch is None:
            return await super().call_tool(name, arguments)
        # A first question may be answered before its result reaches the client.
        # Establish its baseline before asking, not after a possible answer.
        if name in ('ask_question', 'request_session_handoff') and _canonical(arguments.get('ref')) is not None:
            ref = _canonical(arguments['ref'])
            async with watch.lock:
                if ref not in watch.cursors:
                    watch.remember(ref)
                    await self._poll(watch,key,only=ref)
        token = feedback_session_id.set(watch.session_id)
        try:
            result: Sequence[ContentBlock] | dict[str, Any] | tuple[list[TextContent], dict[str, Any]]
            result = await super().call_tool(name, arguments)
        finally:
            feedback_session_id.reset(token)
        if self._notification_key(ctx) != key:
            return result
        async with watch.lock:
            if name in ('get_item', 'get_next_item', 'get_work_context'):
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
                        review_notice = TextContent(type='text', text=json.dumps(item, ensure_ascii=False, indent=2))
                        result = [review_notice], item
            if name == 'review_dependencies':
                for ref in _tool_data(result).get('reviewed_refs', []):
                    watch.pending_creations.pop(ref, None)
            if name == "get_skill":
                watch.read_skill(_tool_data(result))
            skill = _recommended(name, arguments, _tool_data(result))
            if skill:
                hint = f'get_skill(name="{skill}")'
                fields: dict[str, Any] = {"recommended_skill": skill}
                changed = await self._changed_guides(ctx, watch, skill)
                if changed:
                    fields["updated_skills"] = changed
                    hint = "Reload " + ", ".join(f'get_skill(name="{n}")' for n in changed)
                fields["skill_hint"] = hint
                result = _with_hint(result, fields, hint)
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
