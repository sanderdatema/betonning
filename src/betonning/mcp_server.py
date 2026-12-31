"""Betonning-toolserver voor het gemounte Streamable HTTP-endpoint.

Elke aanroeper stuurt een eigen Bearer-key mee. De tools geven die key per
request door aan de REST-API op HEGEMONE_BASE_URL (of BETONNING_BASE_URL).

De tool-docstrings beschrijven de werkwijze voor de aanroepende agent.
"""

from __future__ import annotations

import base64
import re
import time
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

import httpx
from pydantic import Field
from pydantic.experimental.missing_sentinel import MISSING
from mcp.server.fastmcp import Context

from .config import raw_env
from .models import EvidenceAttachmentIds, FollowupProposalIn
from .outbound import outbound

# Gepubliceerde protocolvolgorde; pariteit met de API wordt in tests bewaakt.
_WORK_CLASS_ORDER = ("routine", "standaard", "complex", "zeer-complex")
# Transportbudget voor inline base64; de HTTP-API valideert ook per MIME-type.
MAX_INLINE_ATTACHMENT_BYTES = 10 * 1024 * 1024


def _resolve_key(ctx: Context | None = None) -> str:
    """Lees de Bearer-key uit het inkomende MCP-request."""
    try:
        request = ctx.request_context.request if ctx is not None else None
    except ValueError:  # FastMCP-context buiten een request
        request = None
    auth = request.headers.get("authorization", "") if request is not None else ""
    if auth.lower().startswith("bearer "):
        key = auth[7:].strip()
        if key:
            return key
    raise RuntimeError(
        "Geen Authorization: Bearer-header. De MCP-server gebruikt uitsluitend "
        "de key van de aanroepende agent."
    )


def _client(key: str) -> httpx.AsyncClient:
    """Async HTTP-client naar de Betonning-API met de opgegeven key. Test-seam.

    Async is bewust: bij de in-de-app-gemounte MCP draait de tool in dezelfde
    event-loop als de API; een sync (blokkerende) call zou de loopback naar de
    eigen app laten deadlocken. Async laat de loop de zelf-call concurrent bedienen.
    """
    return httpx.AsyncClient(
        base_url=(raw_env("BETONNING_BASE_URL") or "http://127.0.0.1").rstrip("/"),
        headers={"Authorization": f"Bearer {key}"},
        timeout=15.0,
    )


def _wiki_base(project: str | None) -> str:
    return "/api/v1/wiki" if not project else f"/api/v1/projects/{project}/wiki"


def _nice_http_error(exc: httpx.HTTPStatusError) -> RuntimeError:
    """Vertaal een REST-fout naar een leesbare RuntimeError met de server-detail,
    zodat de agent een nette boodschap ziet i.p.v. een kale stacktrace."""
    detail: object
    try:
        detail = exc.response.json().get("detail")
    except Exception:  # noqa: BLE001 — geen JSON-body → val terug op de ruwe tekst
        detail = exc.response.text
    message = f"Betonning API {exc.response.status_code}: {detail}"
    if exc.response.status_code == 429:
        retry_after = exc.response.headers.get("Retry-After", "").strip()
        valid = retry_after.isascii() and retry_after.isdecimal()
        if retry_after and not valid:
            # HTTP-date permits the current format and two obsolete forms.
            for date_format in ("%a, %d %b %Y %H:%M:%S GMT", "%A, %d-%b-%y %H:%M:%S GMT", "%a %b %d %H:%M:%S %Y"):
                try:
                    datetime.strptime(retry_after, date_format)
                    valid = True
                    break
                except ValueError:
                    pass
        if valid:
            message += f" (Retry-After: {retry_after})"
    return RuntimeError(message)


async def _api(client: httpx.AsyncClient, method: str, path: str, **kwargs):
    resp = await client.request(method, path, **kwargs)
    resp.raise_for_status()
    return resp.json() if resp.content else None


async def _call(client: httpx.AsyncClient, method: str, path: str, **kwargs):
    """`_api` met foutvertaling: onbekende ref/validatie → nette RuntimeError."""
    try:
        return await _api(client, method, path, **kwargs)
    except httpx.HTTPStatusError as exc:
        error = _nice_http_error(exc)
        if exc.response.status_code >= 500 and not path.startswith(("/api/v1/feedback", "/api/v1/skills")):
            error = RuntimeError(f'{error} Optional: read get_skill(name="feedback") to report this product error.')
        raise error from exc


# --- Tool-implementaties (async thin wrappers om de REST-API) --------------


async def _skill_request(ctx, name=None):
    if name is not None and not re.fullmatch(r"[a-z0-9-]{1,80}", name):
        raise ValueError("Invalid skill name")
    path = "/api/v1/skills" + (f"/{name}" if name else "")
    async with _client(_resolve_key(ctx)) as client:
        try:
            return await _call(client, "GET", path)
        except httpx.RequestError:
            raise RuntimeError("Skill service unavailable. Retry before using this procedure.") from None


async def list_skills(ctx: Context | None = None) -> list[dict]:
    """Discover the active server's guides. Start with get_skill(name="hegemone-start-here")."""
    return await _skill_request(ctx)


async def get_skill(name: str, ctx: Context | None = None) -> dict:
    """Read the current Markdown guide by name, including language and version."""
    return await _skill_request(ctx, name)


async def list_feedback(
    limit: Annotated[int, Field(ge=1, le=100)] = 30,
    offset: Annotated[int, Field(ge=0)] = 0,
    ctx: Context | None = None,
) -> dict:
    """List agent feedback before reporting. Follow next_offset to the end. In central mode compare
    summaries and use refs only with submit_feedback."""
    async with _client(_resolve_key(ctx)) as client:
        try:
            return await _api(client, "GET", "/api/v1/feedback", params={"limit": limit, "offset": offset})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                return {"status": "restricted", "items": []}
            raise _nice_http_error(exc) from exc


async def submit_feedback(
    category: Literal["bug", "usability", "feature", "instructions"],
    title: str, description: str, suggestion: str | None = None,
    tool: str | None = None, source_project: str | None = None,
    existing_ref: str | None = None, distinct_reason: str | None = None,
    ctx: Context | None = None,
    *,
    source_refs: list[str] | None = None,
    source_refs_consent: bool | None = None,
    additional_evidence: str | None = None,
) -> dict:
    """Read the feedback guide and list_feedback first. Reuse existing_ref and put new examples in
    additional_evidence. Resolve possible_duplicate with an existing_ref or distinct_reason. In
    central mode send anonymized feedback directly without source fields. For local feedback never
    submit automatically. Ask before linking source_refs and set source_refs_consent after
    approval."""
    from .mcp_session_updates import feedback_session_id

    body: dict[str, str | list[str] | bool] = {"category": category, "title": title, "description": description,
            "session_id": feedback_session_id.get() or str(uuid4())}
    body.update({k: v for k, v in {"suggestion": suggestion, "tool": tool,
        "source_project": source_project, "existing_ref": existing_ref,
        "distinct_reason": distinct_reason, "source_refs": source_refs,
        "source_refs_consent": source_refs_consent,
        "additional_evidence": additional_evidence}.items() if v is not None})
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", "/api/v1/feedback", json=body)


async def load_memory(
    project: str | None = None, ctx: Context | None = None, *, ticket_ref: str | None = None, query: str | None = None
) -> str:
    """Zoek zelfstandig in globale en optioneel projectspecifieke kennis. ticket_ref en query
    sturen relevantie. Guardrails zijn bindend. Gebruik get_work_context voor de gewone start."""
    async with _client(_resolve_key(ctx)) as client:
        resp = await client.get(f"{_wiki_base(project)}/context",
                                params={k: v for k, v in {"ticket_ref": ticket_ref, "query": query}.items() if v is not None} or None)
        resp.raise_for_status()
        return "\n\n".join(filter(None, (resp.text, outbound("agent_ticket_tracking"))))


async def list_memory_pages(
    project: str | None = None, ctx: Context | None = None
) -> list[dict]:
    """Lijst kennisbronnen met een bestaande slug — globaal of van een project."""
    async with _client(_resolve_key(ctx)) as client:
        return await _api(client, "GET", _wiki_base(project))


async def get_memory_page(
    slug: str, project: str | None = None, ctx: Context | None = None
) -> dict:
    """Haal een kennisbron op via de bestaande slug."""
    async with _client(_resolve_key(ctx)) as client:
        return await _api(client, "GET", f"{_wiki_base(project)}/{slug}")


async def set_memory(
    slug: str,
    title: str,
    body_md: str = "",
    project: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Bewaar duurzame kennis onder een vaste slug. Bij pending beslist een mens. Controleer
    unverified via get_memory_page vóór een nieuwe poging. Verwijderen is mens-only."""
    base = _wiki_base(project)
    path = f"{base}/{quote(slug, safe='')}"
    async with _client(_resolve_key(ctx)) as client:
        existing = await client.get(path)
        fields: dict[str, str | None] = {"title": title, "body_md": body_md}
        if existing.status_code == 200:
            previous = existing.json()
            if not isinstance(previous, dict) or previous.get("slug") != slug:
                raise RuntimeError("Invalid knowledge source read before write.")
            method, destination = "PATCH", path
            fields["expected_revision"] = previous.get("revision")
        elif existing.status_code == 404:
            method, destination = "POST", base
            fields["slug"] = slug
        else:
            try:
                existing.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise _nice_http_error(exc) from exc
            raise RuntimeError(f"Unexpected knowledge response (HTTP {existing.status_code}).")

        try:
            written = await _api(client, method, destination, json=fields)
        except (httpx.RequestError, ValueError):
            return {"slug": slug, "status": "unverified", "reason": "write_response_unavailable"}
        if not isinstance(written, dict):
            return {"slug": slug, "status": "unverified", "reason": "write_response_unavailable"}
        if written.get("status") == "pending":
            return written
        stored_slug = written.get("slug")
        canonical_slug = re.sub(r"[^a-z0-9]+", "-", slug.strip().lower()).strip("-")
        source_id = written.get("id")
        revision = written.get("revision")
        if not canonical_slug or stored_slug != canonical_slug or source_id is None or not revision:
            return {**written, "status": "unverified", "reason": "write_response_unavailable"}

        try:
            current = await _api(client, "GET", f"{base}/{stored_slug}")
        except (httpx.HTTPError, ValueError):
            return {**written, "status": "unverified", "reason": "readback_unavailable"}
        if not isinstance(current, dict):
            return {**written, "status": "unverified", "reason": "readback_unavailable"}
        if (current.get("slug"), current.get("id"), current.get("revision"),
            current.get("title"), current.get("body_md")) != (
            stored_slug, source_id, revision, title, body_md
        ):
            return {**written, "status": "unverified", "reason": "readback_mismatch"}
        return {**current, "status": "verified"}


async def list_projects(ctx: Context | None = None) -> list[dict]:
    """Lijst de Betonning-projecten (key + naam) — handig om de scope te kiezen."""
    async with _client(_resolve_key(ctx)) as client:
        return await _api(client, "GET", "/api/v1/projects")


async def search_tickets(
    query: str, limit: int = 10, ctx: Context | None = None
) -> list[dict]:
    """Zoek in titels, omschrijvingen en reacties over projecten heen."""
    async with _client(_resolve_key(ctx)) as client:
        return await _api(
            client, "GET", "/api/v1/search", params={"q": query, "limit": limit}
        )


# --- Ticket-tools (thin wrappers om de items-REST-API, BETON-45) -----------


async def list_items(
    project: str,
    state: str | None = None,
    assignee: str | None = None,
    label: str | None = None,
    query: str | None = None,
    limit: int | None = None,
    ctx: Context | None = None,
    offset: int | None = None,
    archived: bool = False,
) -> list[dict]:
    """Filter projecttickets. Zonder limit worden alle matches teruggegeven; archief is standaard uit.
    Voor pagina's: kies limit 1–500 en verhoog offset met het aantal resultaten tot een pagina
    korter dan limit is. archived=true neemt ook gearchiveerde tickets mee. Gebruik get_item
    voor een exacte ref. Lees bij has_plan zo nodig get_plan; wacht bij human_test_pending."""
    params: dict = {}
    if state is not None:
        params["state"] = state
    if assignee is not None:
        params["assignee"] = assignee
    if label is not None:
        params["label"] = label
    if query is not None:
        params["q"] = query
    if limit is not None:
        params["limit"] = limit
    if offset is not None:
        params["offset"] = offset
    if archived:
        params["archived"] = True
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "GET", f"/api/v1/projects/{project}/items", params=params
        )


PLAN_INLINE_MAX = 20_000  # BETON-430: tekens plan_md die get_item inline meegeeft


def _test_instructions(item: dict) -> dict:
    if item.get("human_test_pending"):
        item["next_step"] = outbound("test.wait")
    elif item.get("human_test_by") and item.get("state") not in ("done", "cancelled"):
        item["next_step"] = outbound("test.steps")
    return item


async def get_item(ref: str, ctx: Context | None = None) -> dict:
    """Lees ticket, discussie en relaties. Actieve guardrail_md en applicable_guardrails zijn
    bindend. Bij has_plan geldt plan_md als plan_complete waar is en plan_content_revision gelijk
    is aan content_revision. Gebruik anders get_plan. Herlees bij een revisieverschil.
    Controleer werkklasse en model_for_you volgens get_work_context."""
    async with _client(_resolve_key(ctx)) as client:
        item = await _call(client, "GET", f"/api/v1/items/{ref}")
        if item.get("has_plan"):
            plan_result = await _call(client, "GET", f"/api/v1/items/{ref}/plan")
            plan = plan_result.get("plan_md")
            item["plan_content_revision"] = plan_result.get("content_revision")
            item["plan_complete"] = isinstance(plan, str) and len(plan) <= PLAN_INLINE_MAX
            if isinstance(plan, str):
                if len(plan) > PLAN_INLINE_MAX:
                    plan = (
                        plan[:PLAN_INLINE_MAX]
                        + f"\n\n[… plan afgekapt na {PLAN_INLINE_MAX} van "
                        f"{len(plan)} tekens — volledige tekst: get_plan(\"{ref}\")]"
                    )
                item["plan_md"] = plan
        item["model_for_you"] = await _model_for_you(client, item)
        return _test_instructions(item)


async def _model_for_you(client: httpx.AsyncClient, item: dict) -> dict | None:
    """Werkklasse van het ticket vertaald naar het model van de aanroepende
    harnas (BETON-476): ``{"class", "model"}``, of ``None`` als het ticket geen
    klasse heeft of de aanroeper geen harnas met een mapping is (bv. een mens
    of een Hermes-agent). Harnas = de handle (claude, codex)."""
    me = await _me(client)
    if me.get("kind") == "human":
        return None
    # Zwaarste klasse wint, zoals `model_classes.class_of_item` server-side.
    labels = item.get("labels") or []
    cls = next((c for c in reversed(_WORK_CLASS_ORDER) if c in labels), None)
    if cls is None:
        return None
    settings = await _call(client, "GET", "/api/v1/settings/model-classes")
    model = settings.get("mapping", {}).get(me.get("handle"), {}).get(cls)
    return {"class": cls, "model": model} if model else None


async def get_plan(ref: str, ctx: Context | None = None) -> dict:
    """Lees het volledige plan en content_revision als het inline plan ontbreekt, afgekapt is of
    afwijkt."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/plan")


_NO_PLAN_NEXT_STEP = (
    "Dit ticket heeft nog GEEN plan. Zet het nu: update_item(\"{ref}\", "
    "plan_md=...) met stappen, te wijzigen bestanden, tests, verificatie en "
    "commit-granulariteit. Na discussie zijn change_reason en "
    "expected_content_revision nodig."
)

_NO_PLAN_COMMENT_WARNING = (
    "Dit is de eerste comment op je ticket zonder plan. Lees get_item en geef "
    "bij plan_md ook change_reason en expected_content_revision mee. "
    "Maak een volgend ticket mét plan_md in de create_item-call zelf."
)


_ME_TTL = 300.0  # BETON-467: seconden dat GET /me per key onthouden wordt
_ME_CACHE: dict[str, tuple[float, dict]] = {}


async def _me(client: httpx.AsyncClient) -> dict:
    """Wie ben ik? Per key gecachet (kind/handle veranderen praktisch nooit),
    zodat create_item/comment_item niet elke keer een extra GET /me doen."""
    key = client.headers.get("Authorization", "")
    now = time.monotonic()
    hit = _ME_CACHE.get(key)
    if hit is not None and now - hit[0] < _ME_TTL:
        return hit[1]
    me = await _call(client, "GET", "/api/v1/me")
    if len(_ME_CACHE) > 256:
        _ME_CACHE.clear()
    _ME_CACHE[key] = (now, me)
    return me


async def _is_human(client: httpx.AsyncClient) -> bool:
    return (await _me(client)).get("kind") == "human"


async def create_item(
    project: str,
    title: str,
    description_md: str = "",
    state: str | None = None,
    priority: str | None = None,
    workload: str | None = None,
    assignee: str | None = None,
    parent: str | None = None,
    milestone: str | None = None,
    due_date: str | None = None,
    labels: list[str] | None = None,
    plan_md: str | None = None,
    human_test_by: str | None = None,
    ctx: Context | None = None,
    *,
    coordination_only: bool = False,
    item_type: Literal["task", "plan"] = "task",
) -> dict:
    """Maak een Task of Plan met plan_md. Gereed agentwerk vereist één werkklasse: routine, standaard,
    complex of zeer-complex. Kies op basis van onzekerheid, afhankelijkheden en oordeel en motiveer
    in één zin in omschrijving of plan. De klasse bepaalt per harnas model en redeneerinspanning.
    Workload schat tokenkosten. Gebruik human_test_by voor menselijke tests of oordeel;
    coordination_only voor een coördinerend hoofdticket. Zie create_items voor meerdere tickets."""
    body: dict = {"title": title, "description_md": description_md}
    if coordination_only:
        body["coordination_only"] = True
    if item_type != "task":
        body["item_type"] = item_type
    if human_test_by is not None:
        body["human_test_by"] = human_test_by
    if state is not None:
        body["state"] = state
    if priority is not None:
        body["priority"] = priority
    if workload is not None:
        body["workload"] = workload
    if assignee is not None:
        body["assignee"] = assignee
    if parent is not None:
        body["parent"] = parent
    if milestone is not None:
        body["milestone"] = milestone
    if due_date is not None:
        body["due_date"] = due_date
    if plan_md is not None:
        body["plan_md"] = plan_md
    if labels is not None:
        body["labels"] = labels
    async with _client(_resolve_key(ctx)) as client:
        item = await _call(
            client, "POST", f"/api/v1/projects/{project}/items", json=body
        )
        if not await _is_human(client):
            _creation_hints(item)
        return item


def _creation_hints(item: dict) -> None:
    steps = []
    if not item.get("has_plan"):
        steps.append(_NO_PLAN_NEXT_STEP.format(ref=item["ref"]))
    classes = {name.lower() for name in item.get("labels", [])} & set(_WORK_CLASS_ORDER)
    if len(classes) != 1:
        steps.append("Kies precies één werkklasselabel: routine, standaard, complex of zeer-complex. "
                     "Gebruik geen modelnamen als labels; de modelkeuze volgt uit de harnasmapping.")
    if steps:
        item["next_step"] = "\n\n".join(steps)


async def update_item(
    ref: str,
    title: str | None = None,
    description_md: str | None = None,
    state: str | None = None,
    priority: str | None = None,
    workload: str | None = None,
    assignee: str | None = None,
    parent: str | None = None,
    milestone: str | None = None,
    labels: list[str] | None = None,
    deferred_until: str | None = None,
    due_date: str | None = None,
    plan_md: str | None = None,
    expected_content_revision: int | None = None,
    change_reason: str | None = None,
    handover_md: Annotated[str, Field(min_length=1, max_length=300)] | None = None,
    human_test_by: str | None | MISSING = MISSING,
    progress_percent: int | None | MISSING = MISSING,
    ctx: Context | None = None,
    *,
    coordination_only: bool | None = None,
) -> dict:
    """Wijzig opgegeven velden. labels vervangt de set. Lees plan_md via get_plan. Geef na discussie
    bij wijzigingen in plan of omschrijving expected_content_revision en change_reason mee. Lees
    opnieuw bij conflict. Vraag toestemming voor scopewijzigingen. Bij overdracht aan een mens of
    verplichte test is handover_md nodig (één alinea, max 300 tekens). Alleen mensen wijzigen een
    bestaande tester. Wacht bij human_test_pending. progress_percent is 0–100 of null om te
    wissen. Gebruik coordination_only om de coördinerende rol van een hoofdticket te wijzigen."""
    body: dict = {}
    for key, value in (
        ("title", title),
        ("description_md", description_md),
        ("state", state),
        ("priority", priority),
        ("workload", workload),
        ("assignee", assignee),
        ("parent", parent),
        ("coordination_only", coordination_only),
        ("milestone", milestone),
        ("labels", labels),
        ("deferred_until", deferred_until),
        ("due_date", due_date),
        ("plan_md", plan_md),
        ("expected_content_revision", expected_content_revision),
        ("change_reason", change_reason),
        ("handover_md", handover_md),
    ):
        if value is not None:
            body[key] = value
    if human_test_by is not MISSING:
        body["human_test_by"] = human_test_by
    if progress_percent is not MISSING:
        body["progress_percent"] = progress_percent
    async with _client(_resolve_key(ctx)) as client:
        item = await _call(client, "PATCH", f"/api/v1/items/{ref}", json=body)
        return _test_instructions(item)


async def _set_state(ref: str, state: str, ctx: Context | None = None) -> dict:
    """Gedeelde implementatie voor ``set_state``/``move_item``: wissel de state
    (kolom) van een ticket."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "PATCH", f"/api/v1/items/{ref}", json={"state": state}
        )


async def set_state(
    ref: str, state: str, ctx: Context | None = None, *, compact: bool = False,
) -> dict:
    """Wissel naar een bestaande kolom. Gebruik voor verplichte menselijke tests update_item met
    handover_md en wacht op goedkeuring."""
    item = await _set_state(ref, state, ctx)
    if compact:
        return _test_instructions({key: item[key] for key in (
            "ref", "state", "content_revision", "updated_at", "assignee", "human_test_by",
            "human_test_pending", "has_open_question", "locked_at", "deferred_until",
        )})
    return item


async def move_item(ref: str, state: str, ctx: Context | None = None) -> dict:
    """DEPRECATED alias van ``set_state`` (wisselt de state, verplaatst niet naar
    een ander project; zie ``transfer_item``).
    """
    return await _set_state(ref, state, ctx)


async def comment_item(ref: str, body_md: str, ctx: Context | None = None, *, reviewed_comment_id: int | None = None, summary_md: str | None = None) -> dict:
    """Verwijs naar auteur, datum of citaat; @handle meldt. Plaats alleen nieuwe informatie. Herlees bij conflict; reviewed_comment_id alleen bij nieuw bewijs. Boven 800 tekens: samenvatting (max 300), witregel, één gesloten <details><summary>Onderbouwing</summary>...</details>-blok. Of geef losse onderbouwing als body_md en één niet-lege alinea van max 300 tekens als summary_md; Betonning maakt het blok."""
    if summary_md is not None:
        if not summary_md.strip() or len(summary_md.strip()) > 300 or "\n" in summary_md or "\r" in summary_md:
            raise RuntimeError("Geef summary_md als één niet-lege alinea van maximaal 300 tekens.")
        evidence = body_md.strip()
        if "\n\n<details>" in evidence and evidence.endswith("</details>"):
            raise RuntimeError("Geef bestaande opgemaakte Markdown zonder summary_md, of geef alleen de onderbouwing als body_md.")
        if evidence.startswith("<details>") and evidence.endswith("</details>"):
            body_md = f"{summary_md}\n\n{body_md}"
        else:
            body_md = f"{summary_md}\n\n<details><summary>Onderbouwing</summary>\n\n{body_md}\n\n</details>"
    async with _client(_resolve_key(ctx)) as client:
        # BETON-430: de eerste comment van een agent op een eigen ticket zonder
        # plan maakt revisiecontrole verplicht bij een latere planaanpassing.
        # Triage-comments tellen niet mee (zelfde regel als count_for_item).
        no_plan_first = False
        me = await _me(client)
        if me.get("kind") != "human":
            item = await _call(client, "GET", f"/api/v1/items/{ref}")
            no_plan_first = (
                not item.get("has_plan")
                and item.get("created_by") == me.get("handle")
                and not any(
                    c.get("author") != "triage" for c in item.get("comments") or []
                )
            )
        payload: dict[str, str | int] = {"body_md": body_md}
        if reviewed_comment_id is not None:
            payload["reviewed_comment_id"] = reviewed_comment_id
        comment = await _call(
            client, "POST", f"/api/v1/items/{ref}/comments", json=payload
        )
        warnings = []
        if no_plan_first:
            warnings.append(_NO_PLAN_COMMENT_WARNING)
        if warnings:
            comment["warning"] = "\n".join(warnings)
        return comment


async def relate_items(
    ref: str, relation: str, target: str, ctx: Context | None = None, *, reason: str | None = None
) -> dict:
    """Koppel ref aan target. Kies blocks of blocked_by voor harde eisen, prefer_before of
    prefer_after met reason voor volgorde, relates_to voor verwantschap en duplicate_of of
    duplicated_by voor duplicaten. Koppel uitvoering met implemented_by vanaf een Plan, of
    implements vanaf een Task."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "POST",
            f"/api/v1/items/{ref}/relations",
            json={"type": relation, "target": target, "reason": reason},
        )


async def transfer_item(ref: str, project: str, ctx: Context | None = None) -> dict:
    """Verplaats naar een ander project met nieuwe ref en standaardstatus. Milestone vervalt, labels
    worden vertaald en subtaken blijven achter."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{ref}/move", json={"project": project}
        )


# --- P1-ticket-tools (BETON-146: archive/unrelate/comments/activity) -------


async def archive_item(ref: str, ctx: Context | None = None) -> dict:
    """Archiveer één ticket. Het blijft opvraagbaar."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "DELETE", f"/api/v1/items/{ref}")


async def unrelate_items(
    ref: str, relation: str, target: str, ctx: Context | None = None
) -> dict:
    """Verwijder de relatie zoals bij relate_items, zonder reason."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "DELETE",
            f"/api/v1/items/{ref}/relations",
            json={"type": relation, "target": target},
        )


async def edit_comment(
    ref: str, comment_id: int, body_md: str, ctx: Context | None = None
) -> dict:
    """Bewerk je eigen reactie."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "PATCH",
            f"/api/v1/items/{ref}/comments/{comment_id}",
            json={"body_md": body_md},
        )


async def delete_comment(ref: str, comment_id: int, ctx: Context | None = None) -> dict:
    """Verwijder je eigen reactie."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "DELETE", f"/api/v1/items/{ref}/comments/{comment_id}"
        )


async def list_item_revisions(ref: str, ctx: Context | None = None) -> dict:
    """Lees eerdere wijzigingen aan omschrijving en plan met auteur, datum en reden."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/revisions")


async def list_item_activity(ref: str, ctx: Context | None = None) -> list[dict]:
    """Lees het gebeurtenissenlog van een ticket."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/activity")


async def list_project_activity(
    project: str,
    since_id: int | None = None,
    limit: int = 50,
    ctx: Context | None = None,
) -> list[dict]:
    """Lees projectactiviteit vanaf since_id, nieuwste eerst."""
    params: dict = {"limit": limit}
    if since_id is not None:
        params["since"] = since_id
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "GET", f"/api/v1/projects/{project}/activity", params=params
        )


# Hoeveel tekens van een tekst-attachment de MCP-tool teruggeeft. Een logbestand
# mag 5 MB zijn (BETON-374); dat hoort niet ongevraagd in een contextvenster.
ATTACHMENT_TEXT_LIMIT = 50_000

# Bewust een letterlijke set en geen import uit `repo.attachments`: dit module is
# gebruikt uitsluitend de HTTP-API.
ATTACHMENT_TEXT_TYPES = {"text/plain", "application/json"}


async def get_attachment(sha256: str, ctx: Context | None = None):
    """Lees een bijlage via sha256. Geeft afbeeldingen of tekst/JSON tot circa 50.000 tekens. Andere
    formaten via REST."""
    from mcp.server.fastmcp import Image

    async with _client(_resolve_key(ctx)) as client:
        try:
            resp = await client.get(f"/api/v1/attachments/{sha256}")
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise _nice_http_error(exc) from exc
    content_type = resp.headers.get("content-type", "application/octet-stream")
    base_type = content_type.split(";")[0].strip().lower()
    # Niet-afbeeldingen zijn geen `Image`: die tak maakte er `format="plain"` van
    # met tekstbytes erin (BETON-374).
    if base_type in ATTACHMENT_TEXT_TYPES:
        text = resp.content.decode("utf-8", errors="replace")
        if len(text) > ATTACHMENT_TEXT_LIMIT:
            rest = len(text) - ATTACHMENT_TEXT_LIMIT
            text = text[:ATTACHMENT_TEXT_LIMIT] + f"\n\n[afgekapt: nog {rest} tekens]"
        return text
    if not base_type.startswith("image/"):
        return (
            f"Attachment {sha256} is van het type {base_type} en kan hier niet "
            "getoond worden; haal 'm zo nodig op via "
            f"GET /api/v1/attachments/{sha256}."
        )
    # image/png → "png", image/jpeg → "jpeg"; val terug op "png" bij twijfel.
    fmt = base_type.split("/")[-1] or "png"
    return Image(data=resp.content, format=fmt)


_ATTACHMENT_BATCH_LIMIT = 8


async def get_attachments(
    ref: str,
    attachment_ids: Annotated[list[int] | None, Field(max_length=1000)] = None,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=_ATTACHMENT_BATCH_LIMIT)] = _ATTACHMENT_BATCH_LIMIT,
    ctx: Context | None = None,
):
    """Read ticket images in groups; omit IDs for ticket order. Reuse selection with next_offset. Manifest maps one-based numbers to images. Cite attachment_id."""
    from mcp.server.fastmcp import Image

    entries: list[dict] = []
    images = []
    remaining = MAX_INLINE_ATTACHMENT_BYTES
    async with _client(_resolve_key(ctx)) as client:
        attachments = await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/attachments")
        by_id = {attachment["id"]: attachment for attachment in attachments}
        selection = attachment_ids if attachment_ids is not None else [
            attachment["id"] for attachment in attachments
            if attachment["content_type"].startswith("image/")
        ]
        for attachment_id in selection[offset:offset + limit]:
            attachment = by_id.get(attachment_id)
            entry = {"number": offset + len(entries) + 1, "attachment_id": attachment_id}
            if attachment is None:
                entries.append({**entry, "status": "missing"})
                continue

            content_type = attachment["content_type"]
            entry["filename"] = attachment["filename"]
            if not content_type.startswith("image/"):
                entries.append({**entry, "status": "unsupported_type"})
                continue
            size = attachment["size"]
            if size > MAX_INLINE_ATTACHMENT_BYTES:
                entries.append({**entry, "status": "too_large"})
                continue
            if size > remaining:
                break

            path = f"/api/v1/attachments/{attachment['sha256']}"
            async with client.stream("GET", path) as response:
                if response.status_code == 404:
                    entries.append({**entry, "status": "missing"})
                    continue
                if not response.is_success:
                    await response.aread()
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        raise _nice_http_error(exc) from exc
                if response.headers.get("content-type", "").split(";")[0] != content_type:
                    entries.append({**entry, "status": "unsupported_type"})
                    continue
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > size:
                        data.clear()
                        break
                    data.extend(chunk)

            if not data or len(data) != size:
                entries.append({**entry, "status": "invalid_size"})
                continue
            remaining -= size
            images.append(Image(data=bytes(data), format=content_type.split("/")[-1]))
            # Content block zero is the manifest. Each image occupies one following block.
            entries.append({**entry, "status": "ok", "content_index": len(images)})

    end = offset + len(entries)
    manifest = {
        "ref": ref,
        "items": entries,
        "next_offset": end if end < len(selection) else None,
    }
    return [manifest, *images]


# --- P1-config-tools (BETON-146: milestones + states) ---------------------


async def list_milestones(project: str, ctx: Context | None = None) -> list[dict]:
    """Toon de milestones van een project."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{project}/milestones")


async def create_milestone(
    project: str, name: str, due_date: str | None = None, ctx: Context | None = None
) -> dict:
    """Maak een milestone met optionele einddatum (YYYY-MM-DD)."""
    body: dict = {"name": name}
    if due_date is not None:
        body["due_date"] = due_date
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/projects/{project}/milestones", json=body
        )


async def update_milestone(
    project: str,
    name: str,
    status: str | None = None,
    due_date: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Wijzig status (open of completed) of einddatum van een milestone."""
    body: dict = {}
    if status is not None:
        body["status"] = status
    if due_date is not None:
        body["due_date"] = due_date
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "PATCH", f"/api/v1/projects/{project}/milestones/{name}", json=body
        )


async def list_states(project: str, ctx: Context | None = None) -> list[dict]:
    """Lees kolomnamen, groepen, kleuren en volgorde in een project."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{project}/states")


async def create_state(
    project: str,
    name: str,
    group: str,
    color: str | None = None,
    sort_order: int | None = None,
    is_default: bool = False,
    closed: bool = False,
    blocks_work: bool = False,
    ctx: Context | None = None,
) -> dict:
    """Maak een kolom in groep backlog, unstarted, started, completed of cancelled. Presenteer eerst
    de concrete wijziging voor dit project en wacht op expliciete menselijke toestemming."""
    body: dict = {"name": name, "group": group}
    if color is not None:
        body["color"] = color
    if sort_order is not None:
        body["sort_order"] = sort_order
    if is_default:
        body["is_default"] = True
    if closed:
        body["closed"] = True
    if blocks_work:
        body["blocks_work"] = True
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/projects/{project}/states", json=body
        )


async def update_state(
    project: str,
    name: str,
    new_name: str | None = None,
    color: str | None = None,
    sort_order: int | None = None,
    blocks_work: bool | None = None,
    ctx: Context | None = None,
) -> dict:
    """Wijzig een kolom. Presenteer eerst de concrete wijziging voor dit project en wacht op
    expliciete menselijke toestemming."""
    body: dict = {}
    if new_name is not None:
        body["name"] = new_name
    if color is not None:
        body["color"] = color
    if sort_order is not None:
        body["sort_order"] = sort_order
    if blocks_work is not None:
        body["blocks_work"] = blocks_work
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "PATCH",
            f"/api/v1/projects/{project}/states/{name}",
            json=body,
        )


async def delete_state(project: str, name: str, ctx: Context | None = None) -> str:
    """Verwijder een lege kolom, behalve de laatste. Presenteer de wijziging voor dit project en
    wacht op expliciete menselijke toestemming."""
    async with _client(_resolve_key(ctx)) as client:
        await _call(client, "DELETE", f"/api/v1/projects/{project}/states/{name}")
    return f"Verwijderd: {project}/{name}"


# --- P2-config-tools (BETON-147: project-CRUD + labels + triage-toggle) ----


async def create_project(
    key: str, name: str, description: str = "", ctx: Context | None = None
) -> dict:
    """Maak een project met een unieke key van maximaal 20 tekens."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "POST",
            "/api/v1/projects",
            json={"key": key, "name": name, "description": description},
        )


async def update_project(
    key: str,
    name: str | None = None,
    description: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Wijzig naam of omschrijving van een project."""
    body: dict = {}
    if name is not None:
        body["name"] = name
    if description is not None:
        body["description"] = description
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "PATCH", f"/api/v1/projects/{key}", json=body)


async def archive_project(key: str, ctx: Context | None = None) -> str:
    """Archiveer een project. Het wordt alleen-lezen. Alleen mensen kunnen het herstellen."""
    async with _client(_resolve_key(ctx)) as client:
        await _call(client, "DELETE", f"/api/v1/projects/{key}")
    return f"Gearchiveerd: {key}"


async def restore_project(key: str, ctx: Context | None = None) -> dict:
    """Herstel een gearchiveerd project. Alleen voor mensen (BETON-482)."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/projects/{key}/restore")


async def list_labels(project: str, ctx: Context | None = None) -> list[dict]:
    """Lijst de labels van een project (naam + kleur).

    ``project`` is de project-key (bv. ``SOS``).
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{project}/labels")


async def create_label(
    project: str, name: str, color: str | None = None, ctx: Context | None = None
) -> dict:
    """Maak een projectlabel met optionele hexkleur."""
    body: dict = {"name": name}
    if color is not None:
        body["color"] = color
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/projects/{project}/labels", json=body
        )


async def delete_label(project: str, name: str, ctx: Context | None = None) -> str:
    """Verwijder een projectlabel van alle tickets."""
    async with _client(_resolve_key(ctx)) as client:
        await _call(client, "DELETE", f"/api/v1/projects/{project}/labels/{quote(name, safe='')}")
    return f"Verwijderd: {project}/{name}"


async def set_triage_enabled(
    project: str, enabled: bool, ctx: Context | None = None
) -> dict:
    """Schakel automatische triage voor nieuwe projecttickets in of uit."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "PUT",
            f"/api/v1/projects/{project}/triage",
            json={"enabled": enabled},
        )


async def backfill_triage(project: str, ctx: Context | None = None) -> dict:
    """Plan bestaande projecttickets opnieuw voor triage. Vereist ingeschakelde triage."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/projects/{project}/triage/backfill"
        )


# --- P3-session-tools (BETON-150: my-issues + inbox) ----------------------


async def get_work_queue(
    project: str, limit: Annotated[int, Field(ge=1, le=100)] = 20, ctx: Context | None = None,
    *, detail: Literal["compact", "execution", "full"] | None = None,
    previous_revision: str | None = None,
) -> dict:
    """Lees werkvolgorde en stopvoorwaarden. Kies detail voor een revisie. Pas added, changed,
    removed en order toe op de vorige ready-lijst. Vervang bij full de hele selectie.
    parallel_possible betreft alleen harde afhankelijkheden. waiting_for_subtasks geeft de
    wachtreden op coördinerende hoofdtickets."""
    params: dict[str, int | str] = {"limit": limit}
    if detail is not None:
        params["detail"] = detail
    if previous_revision is not None:
        params["previous_revision"] = previous_revision
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{project}/work-queue",
                           params=params)


async def get_next_item(
    project: str, ctx: Context | None = None, *, detail: Literal["compact", "execution", "full"] | None = None,
) -> dict:
    """Lees één kandidaat. Controleer actualiteit, toewijzing, regels en discussie vóór starten.
    Controleer werkklasse en model_for_you volgens get_work_context. Stop bij null of menselijke
    overdracht. Zie waiting_for_subtasks."""
    params: dict[str, bool | str] = {"next_only": True}
    if detail is not None:
        params["detail"] = detail
    async with _client(_resolve_key(ctx)) as client:
        result = await _call(client, "GET", f"/api/v1/projects/{project}/work-queue",
                             params=params)
        if result.get("item"):
            item = result["item"]
            if "guardrails_warning" in item:
                item.pop("project_guardrails", None)
            _test_instructions(item)
        return result


async def get_my_issues(ctx: Context | None = None) -> list[dict]:
    """Lees je openstaande tickets over projecten heen."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", "/api/v1/me/issues")


async def get_inbox(
    limit: int = 50, instructions: bool = False, ctx: Context | None = None
) -> dict:
    """Lees meldingen, nieuwste eerst. Gebruik instructions voor instructies bij meldingen."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "GET",
            "/api/v1/inbox",
            params={"limit": limit, "instructions": instructions},
        )


# --- Vraagmodule (BETON-219) ----------------------------------------------


async def ask_question(
    ref: str,
    question_md: str,
    recommended_answer: str | None,
    options: list[str] | None = None,
    ctx: Context | None = None,
) -> dict:
    """Stel één vraag aan een mens met @handle. Eén alinea, maximaal 300 tekens inclusief maximaal
    zes unieke opties. recommended_answer is een exacte optie, open advies of expliciet null.
    Toewijzing keert automatisch terug bij antwoord. Trek elders beantwoorde vragen in met
    withdraw_question."""
    payload: dict = {"body_md": question_md, "kind": "question"}
    if recommended_answer is not None:
        payload["recommended_answer"] = recommended_answer
    if options is not None:
        payload["options"] = options
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{ref}/comments", json=payload
        )


async def request_session_handoff(ref: str, question_md: str, reason: str, target: str, prompt: str, ctx: Context | None = None) -> dict:
    """Ask a human by @handle to copy a self-contained prompt to the target session. Check for an
    existing handoff first. Copying grants no execution authority."""
    payload = {"body_md": question_md, "kind": "question", "session_handoff": {"reason": reason, "target": target, "prompt": prompt}}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{ref}/comments", json=payload)


async def propose_guardrail(
    ref: str,
    guardrail_md: str = "",
    labels: list[str] | None = None,
    review_by: str | None = None,
    kind: str = "set",
    reason: str = "",
    ctx: Context | None = None,
) -> dict:
    """Stel een CONCEPT voor. Hoge drempel: alleen als een regressietest tekortschiet. Geef bij set
    guardrail_md (max 1000 tekens), bij kind="lift" een reason. Alleen mensen beslissen. Actieve
    regels blijven gelden."""
    payload: dict = {"kind": kind}
    if kind == "lift":
        payload["reason"] = reason
    else:
        payload["guardrail_md"] = guardrail_md
        if labels is not None:
            payload["scope_labels"] = labels
        if review_by:
            payload["review_by"] = review_by
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{ref}/guardrail/propose", json=payload
        )


async def withdraw_question(
    comment_id: int, reason: str, ctx: Context | None = None
) -> dict:
    """Trek een achterhaalde open vraag in en vermeld waar het antwoord staat."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "POST",
            f"/api/v1/comments/{comment_id}/withdraw",
            json={"reason": reason},
        )


async def get_open_questions(ctx: Context | None = None) -> list[dict]:
    """Lees open vragen aan jou met opties en ticketref."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", "/api/v1/questions", params={"open": "true"})


async def mute_item(ref: str, ctx: Context | None = None) -> dict:
    """Demp meldingen voor jezelf op dit ticket."""
    async with _client(_resolve_key(ctx)) as client:
        handle = (await _me(client))["handle"]
        await _call(client, "POST", f"/api/v1/items/{ref}/subscribers/{handle}/mute")
    return {"ref": ref, "handle": handle, "muted": True}


async def unmute_item(ref: str, ctx: Context | None = None) -> dict:
    """Heft het dempen van een ticket voor jezelf op (BETON-466)."""
    async with _client(_resolve_key(ctx)) as client:
        handle = (await _me(client))["handle"]
        await _call(
            client, "DELETE", f"/api/v1/items/{ref}/subscribers/{handle}/mute"
        )
    return {"ref": ref, "handle": handle, "muted": False}


async def add_label(ref: str, name: str, ctx: Context | None = None) -> dict:
    """Voeg één bestaand projectlabel toe."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{ref}/labels/{quote(name, safe='')}"
        )


async def remove_label(ref: str, name: str, ctx: Context | None = None) -> dict:
    """Verwijder één label van het ticket."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "DELETE", f"/api/v1/items/{ref}/labels/{quote(name, safe='')}"
        )


_USER_FIELDS = ("handle", "display_name", "kind", "agent_type", "is_virtual", "active")


async def list_users(kind: str | None = None, ctx: Context | None = None) -> list[dict]:
    """Zoek handles voor toewijzingen en mentions. Filter op human of agent."""
    async with _client(_resolve_key(ctx)) as client:
        users = await _call(client, "GET", "/api/v1/users")
    return [
        {k: u.get(k) for k in _USER_FIELDS}
        for u in users
        if kind is None or u.get("kind") == kind
    ]


async def upload_attachment(
    ref: str, filename: str, content_base64: str, ctx: Context | None = None
) -> dict:
    """Upload een toegestane bijlage als base64 en ontvang url en markdown."""
    # Weiger vóór het decoderen: 4 tekens base64 = 3 bytes (+ ruimte voor padding).
    if len(content_base64) > MAX_INLINE_ATTACHMENT_BYTES * 4 // 3 + 4:
        raise RuntimeError(
            f"Bijlage te groot (max {MAX_INLINE_ATTACHMENT_BYTES // (1024 * 1024)} MB)"
        )
    try:
        data = base64.b64decode(content_base64, validate=True)
    except ValueError as exc:
        raise RuntimeError("content_base64 is geen geldige base64") from exc
    async with _client(_resolve_key(ctx)) as client:
        att = await _call(
            client,
            "POST",
            f"/api/v1/items/{ref}/attachments",
            files={"file": (filename, data)},
        )
    return {**att, "markdown": f"![{att.get('filename') or filename}]({att['url']})"}


CREATE_ITEMS_MAX = 50


_REVIEW_HINT = (
    "Beoordeel de onderlinge afhankelijkheden. Leg ontbrekende relaties vast met "
    "relate_items en controleer met review_dependencies(refs=[...]). Geef voor "
    "losstaande tickets independent_reason mee en vermeld waarom ze zelfstandig zijn."
)


def _dependency_review(items: list[dict], reason: str | None) -> dict:
    refs = {item["ref"] for item in items}
    linked = set()
    for item in items:
        targets = {ref for values in item["relations"].values() for ref in values}
        targets.update(item.get("children", []))
        targets.add(item.get("parent"))
        peers = (targets & refs) - {item["ref"]}
        if peers:
            linked.update(peers)
            linked.add(item["ref"])
    pending = [] if reason else [i["ref"] for i in items if i["ref"] not in linked]
    result = {
        "dependency_review_required": bool(pending),
        "unreviewed_items": pending,
        "reviewed_refs": [i["ref"] for i in items if i["ref"] not in pending],
    }
    if pending:
        result["next_step"] = _REVIEW_HINT
    if reason:
        result["independent_reason"] = reason
    return result


async def review_dependencies(
    refs: list[str], independent_reason: str | None = None, ctx: Context | None = None,
) -> dict:
    """Controleer relaties voor 2–50 refs. Motiveer onafhankelijke taken via independent_reason."""
    if not 2 <= len(refs) <= CREATE_ITEMS_MAX:
        raise RuntimeError("Geef 2 tot 50 verschillende ticketrefs.")
    reason = _independent_reason(independent_reason)
    items = []
    async with _client(_resolve_key(ctx)) as client:
        for ref in refs:
            if len(ref) > 80 or not ref.rpartition("-")[2].isdecimal() or "-" not in ref:
                raise RuntimeError("Gebruik ticketrefs zoals SOS-42.")
            item = await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}")
            items.append({key: item[key] for key in ("ref", "parent", "children", "relations")})
    if len({item["ref"] for item in items}) != len(items):
        raise RuntimeError("Geef verschillende ticketrefs.")
    return {"items": items, **_dependency_review(items, reason)}


def _independent_reason(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 300:
        raise RuntimeError("Geef in 1 tot 300 tekens aan waarom de tickets zelfstandig zijn.")
    return value.strip()


_IMPACT_FIELDS = {
    "title", "description_md", "plan_md", "labels", "key", "parent", "blocked_by",
    "prefer_after", "relates_to", "files", "interface_version", "scope",
}


async def _preview_impact(client, project, items):
    drafts = [{k: v for k, v in spec.items() if k in _IMPACT_FIELDS} for spec in items]
    return await _call(client, "POST", f"/api/v1/projects/{project}/items/impact-preview",
                       json={"items": drafts})


async def preview_impact(project: str, items: list[dict], ctx: Context | None = None) -> dict:
    """Preview create_items drafts, optional files, scope and interface_version. Review earlier
    fixes, rules and overlap before confirming any relations. Creates nothing."""
    async with _client(_resolve_key(ctx)) as client:
        return await _preview_impact(client, project, items)


async def create_items(
    project: str, items: list[dict], ctx: Context | None = None,
    *, independent_reason: str | None = None,
) -> list[dict]:
    """Maak maximaal 50 tickets. Gebruik create_item-regels, motiveer elke werkklasse in één zin.
    Gebruik key en parent, blocked_by, relates_to, implemented_by en prefer_after voor relaties.
    Bekijk preview_impact vooraf; controleer next_step en model_for_you."""
    if len(items) > CREATE_ITEMS_MAX:
        raise RuntimeError(f"Maximaal {CREATE_ITEMS_MAX} items per call")
    reason = _independent_reason(independent_reason)
    if not items:
        return []
    results = []
    linked = any({"key", "blocked_by", "relates_to", "prefer_after", "implemented_by"} & spec.keys() for spec in items)
    async with _client(_resolve_key(ctx)) as client:
        agent = not await _is_human(client)
        # A draft error must not suppress valid rows in a non-atomic legacy batch.
        try:
            impact = await _preview_impact(client, project, items)
        except (RuntimeError, httpx.RequestError):
            impact = None
        items = [{k: v for k, v in spec.items() if k not in {"files", "scope", "interface_version"}}
                 for spec in items]
        if linked:
            created = await _call(client, "POST", f"/api/v1/projects/{project}/items/batch", json=items)
            for index, item in enumerate(created):
                if agent:
                    _creation_hints(item)
                results.append({"index": index, "ok": True, **{
                    k: item[k] for k in ("ref", "key", "parent", "relations", "next_step", "item_type", "model_for_you") if k in item
                }})
        else:
            for index, spec in enumerate(items):
                try:
                    item = await create_item(project, ctx=ctx, **spec)
                    result = {"index": index, "ok": True, "ref": item["ref"],
                              "parent": item.get("parent"), "relations": {}}
                    if item.get("item_type") == "plan":
                        result["item_type"] = "plan"
                    if "next_step" in item:
                        result["next_step"] = item["next_step"]
                    if "model_for_you" in item:
                        result["model_for_you"] = item["model_for_you"]
                except (RuntimeError, TypeError, KeyError) as exc:
                    result = {"index": index, "ok": False, "error": str(exc)}
                results.append(result)
    successful = [r for r in results if r["ok"]]
    for row in successful:
        if impact is None:
            row["impact_unavailable"] = True
        else:
            row["impact"] = impact["items"][row["index"]]
            row["impact"]["history_truncated"] = impact["history_truncated"]
    if len(successful) > 1:
        review = _dependency_review(successful, reason)
        first = successful[0]
        if agent and review.get("next_step"):
            first["next_step"] = "\n\n".join(filter(None, (first.get("next_step"), review["next_step"])))
        first.update({k: v for k, v in review.items() if k != "next_step"})
    return results


async def record_finding(
    ref: str, category: Literal["bug", "suspicion", "improvement", "design_question",
                                "preference", "performance", "limitation"],
    title: str, request_id: str, notes_md: str | None = None,
    evidence_md: str | None = None, origin: str | None = None, ctx: Context | None = None,
    *, followup_proposal: FollowupProposalIn | None = None,
    evidence_attachment_ids: EvidenceAttachmentIds | None = None,
) -> dict:
    """Record an evaluation observation on a ticket. Reuse request_id for retries.
    A human decides the follow-up."""
    body: dict[str, object] = {"category": category, "title": title, "request_id": request_id, "notes_md": notes_md,
            "evidence_md": evidence_md, "origin": origin}
    if followup_proposal is not None:
        body["followup_proposal"] = followup_proposal.model_dump()
    if evidence_attachment_ids is not None:
        body["evidence_attachment_ids"] = evidence_attachment_ids
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{quote(ref, safe='')}/evaluations", json=body)


async def list_evaluations(
    ref: str, status: Literal["open", "rejected", "linked", "converted"] | None = None,
    offset: int = 0, ctx: Context | None = None,
) -> dict:
    """Read ticket findings and decision history. Follow next_offset to the end."""
    params: dict[str, int | str] = {"offset": offset}
    if status:
        params["status"] = status
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/evaluations", params=params)


async def resume_project(
    project: str, package_id: int | None = None, since_revision: str | None = None,
    limit: int = 25, ctx: Context | None = None,
) -> dict:
    """Read current recovery points, checks, scope and next action for a project or work package.
    Verify discrepancies before continuing. This does not start work."""
    params: dict[str, int | str] = {"limit": limit}
    if package_id is not None:
        params["package_id"] = package_id
    if since_revision:
        params["since_revision"] = since_revision
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{quote(project, safe='')}/resume", params=params)


async def complete_work(
    ref: str, result_md: str, files: list[str], checks: list[dict],
    state: str = "done", handover_md: str | None = None,
    idempotency_key: str | None = None, ctx: Context | None = None, *,
    expected_revision: str | None = None,
) -> dict:
    """Atomically save evidence and request completion. Checks need name, outcome (passed, failed,
    skipped) and skip_reason if skipped. Reuse idempotency_key on retry. For human testing include
    handover_md and await approval."""
    body = {
        "result_md": result_md, "files": files, "checks": checks, "state": state,
        "handover_md": handover_md, "idempotency_key": idempotency_key,
    }
    if expected_revision is not None:
        body["expected_revision"] = expected_revision
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{quote(ref, safe='')}/complete-work", json=body)


async def record_delivery(
    request_id: str, refs: list[str], commit: str, environments: list[dict],
    ctx: Context | None = None,
) -> dict:
    """Record a commit or rollout for up to 50 refs without changing ticket state. Use environments=[]
    for a local commit with no rollout; list_deliveries reads it back. Reuse request_id for retries. Each environment needs name,
    observed commit or null, outcome, restart and health_check. Use full commits and complete_work
    check objects."""
    body = {"request_id": request_id, "refs": refs, "commit": commit, "environments": environments}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", "/api/v1/rollouts", json=body)


async def list_deliveries(
    ref: str, limit: int = 10, before_id: int | None = None, ctx: Context | None = None,
) -> dict:
    """Read commit and rollout evidence. Empty environments and skipped outcome mean no rollout was recorded.
    Pass the last rollout ID to load older entries."""
    params = {"limit": limit}
    if before_id is not None:
        params["before_id"] = before_id
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/rollouts", params=params)


async def correct_delivery_link(
    ref: str, rollout_id: int, target_ref: str, request_id: str, ctx: Context | None = None,
) -> dict:
    """Move a local commit link from ref to target_ref. Get rollout_id from list_deliveries.
    People or the original recorder can correct it within their project scopes.
    Reuse request_id when retrying the same correction."""
    body = {"target_ref": target_ref, "request_id": request_id}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{quote(ref, safe='')}/rollouts/{rollout_id}/correct-link", json=body,
        )


async def get_coordination(
    ref: str, files: list[str] | None = None, interface_version: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Read ownership and overlaps. Optional candidate paths and interface version preview a change."""
    params: dict[str, str | list[str]] = {}
    if files is not None:
        params["files"] = files
    if interface_version is not None:
        params["interface_version"] = interface_version
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/coordination", params=params)


async def set_coordination(
    ref: str, owner: str, scope: str, files: list[str], integration_status: str,
    interface_version: str | None = None, ctx: Context | None = None,
) -> dict:
    """Replace advisory delegation details and return overlaps. Assignment and dependencies stay separate."""
    body = {
        "owner": owner, "scope": scope, "files": files, "integration_status": integration_status,
        "interface_version": interface_version,
    }
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "PUT", f"/api/v1/items/{quote(ref, safe='')}/coordination", json=body)


async def list_project_decisions(
    project: str, effective_only: bool = True, limit: int = 30, offset: int = 0,
    ctx: Context | None = None,
) -> list[dict]:
    """Read decisions and topic pauses. Set effective_only=false for history. Only humans can change them."""
    params = {"effective_only": effective_only, "limit": limit, "offset": offset}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{quote(project, safe='')}/decisions", params=params)


async def get_work_package(project: str, package_id: int, ctx: Context | None = None) -> dict:
    """Read the current scope, progress and stop conditions of a human-approved work package."""
    path = f"/api/v1/projects/{quote(project, safe='')}/work-packages/{package_id}"
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", path)


async def get_model_usage(ref: str, ctx: Context | None = None) -> dict:
    """Compare original and current advice with reported usage and outcomes. Only explicit
    attribution associates a correction with a run. Missing usage is unknown."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/model-usage")


async def list_findings(limit: int = 30, offset: int = 0, ctx: Context | None = None) -> dict:
    """Read feedback grouped by explicit duplicate links, with impact and human review decisions."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", "/api/v1/feedback/findings", params={"limit": limit, "offset": offset})


async def configure_assessment(
    ref: str, criteria: str, options: list[dict], correct_option: int, ctx: Context | None = None,
) -> dict:
    """Assigned agent prepares a blind test before handover. Provide 2–8 options with text or
    attachment_id. Keep the zero-based correct_option private."""
    body = {"criteria": criteria, "options": options, "correct_option": correct_option}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{quote(ref, safe='')}/assessment", json=body)


# Keep safety-critical rules available even if the guide service is unavailable.
SERVER_INSTRUCTIONS = """Lees get_skill(name="hegemone-start-here") en relevante procedures via list_skills().
Volg recommended_skill en updated_skills, ook bij uitval.
Start via get_work_context; lees discussie, toewijzing, guardrails en freshness.
Gebruik load_memory en zo nodig get_item. Stop bij ontbrekende regels.
Bij has_plan: gebruik plan_md alleen bij plan_complete en gelijke plan_content_revision
en content_revision; anders get_plan. Herlees bij revisieverschil.
Controleer vóór uitvoering werkklasse en model_for_you; onderbouw afwijkingen.
Gebruik bij een onbeschikbaar model de bestaande overdracht.
Respecteer scope, rechten, stand_down en bevestigingen. Een melding is geen toestemming.
Geen geheimen. Alleen mensen beheren guardrails; KOLOMBEHEER, ook statusopschoning, vereist toestemming.
get_work_queue en get_next_item adviseren; backlog vereist vrijgave.
Agentwerk: plan_md en één werkklasse; blocked_by voor vereisten.
start_work gebruikt de gelezen revisie; controleer status en work_context. pause_work vereist eigenaar
en vervolg. complete_work gebruikt actuele revisie, resultaat, bestanden en verificatie; controleer
status, notitie, oplevering en testoverdracht. human_test_by vereist teststappen; stop bij human_test_pending.
Lees terug bij losse acties, conflict, nieuws, ontbrekende bevestiging of externe eis.
Schrijf met witregels.
"""
SERVER_INSTRUCTIONS += "\n" + outbound("agent_ticket_tracking", language="nl")
SERVER_INSTRUCTIONS += "\n" + outbound("human_comment_references", language="nl")


def build_server():
    """Bouw de FastMCP-server met alle memory-tools geregistreerd."""
    from .mcp_session_updates import SessionUpdatesMCP
    from .mcp_work import get_work_context, pause_work, start_work
    from mcp.server.transport_security import TransportSecuritySettings

    # DNS-rebinding-bescherming staat standaard alleen localhost als Host toe,
    # waardoor de dienst achter een LAN-IP/hostname 421 Misdirected Request geeft.
    # Dit is een LAN-only, auth-vereiste dienst (elke call heeft een geldige
    # Bearer-key nodig), dus we zetten die hostcheck uit.
    mcp = SessionUpdatesMCP(
        "Betonning memory",
        skill_request=_skill_request,
        notification_client=_client,
        notification_key=_resolve_key,
        instructions=SERVER_INSTRUCTIONS,
        session_idle_timeout=300,
        max_sessions=128,
        max_request_body_size=256 * 1024,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    for fn in (
        list_skills,
        get_skill,
        list_feedback,
        list_findings,
        submit_feedback,
        load_memory,
        list_memory_pages,
        get_memory_page,
        set_memory,
        list_projects,
        search_tickets,
        list_items,
        get_item,
        get_plan,
        get_work_context,
        start_work,
        pause_work,
        get_work_package,
        resume_project,
        record_finding,
        list_evaluations,
        preview_impact,
        list_project_decisions,
        get_model_usage,
        get_coordination,
        set_coordination,
        configure_assessment,
        complete_work,
        record_delivery,
        list_deliveries,
        correct_delivery_link,
        create_item,
        update_item,
        set_state,
        move_item,
        comment_item,
        relate_items,
        transfer_item,
        # P1-batch (BETON-146): kern-tools voor agents
        archive_item,
        unrelate_items,
        edit_comment,
        delete_comment,
        list_item_activity,
        list_item_revisions,
        list_project_activity,
        get_attachment,
        get_attachments,
        list_milestones,
        create_milestone,
        update_milestone,
        list_states,
        create_state,
        update_state,
        delete_state,
        # P2-batch (BETON-147): project-CRUD + labels + triage-toggle
        create_project,
        update_project,
        archive_project,
        restore_project,
        list_labels,
        create_label,
        delete_label,
        set_triage_enabled,
        backfill_triage,
        # P3-batch (BETON-150): session-start (my-issues + inbox)
        get_my_issues,
        get_work_queue,
        get_next_item,
        get_inbox,
        # Vraagmodule (BETON-219)
        ask_question,
        request_session_handoff,
        withdraw_question,
        get_open_questions,
        # Guardrails (BETON-420): voorstellen mag een agent; activeren en
        # opheffen is mens-only en heeft daarom bewust géén tool.
        propose_guardrail,
        # BETON-466: gaten tussen REST en MCP
        mute_item,
        unmute_item,
        add_label,
        remove_label,
        list_users,
        upload_attachment,
        create_items,
        review_dependencies,
    ):
        mcp.tool()(fn)
    return mcp
