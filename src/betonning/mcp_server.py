"""Betonning MCP-server: verbindt Hindsight aan MCP-native
agents zoals Claude Code en de Hermes-agents (BETON-24).

De server praat via de REST-API met Betonning. Twee transports uit één codebase:

- **stdio** (lokaal, bv. Claude Code op de MacBook): de key komt uit de env
  (`BETONNING_API_KEY`) of het `bt`-configbestand.
- **streamable-http** (service op de LXC): elke agent stuurt z'n *eigen*
  `Authorization: Bearer <key>` mee; die wordt per request doorgegeven aan de
  REST-API, zodat Betonning ziet wélke agent de call deed (attributie).

Config: `BETONNING_BASE_URL` (+ evt. `BETONNING_API_KEY`) via env, of
`~/.config/betonning/config.json`. Transport via `BETONNING_MCP_TRANSPORT`
(`stdio`|`streamable-http`) + `BETONNING_MCP_HOST`/`BETONNING_MCP_PORT`.

De tool-docstrings zijn bewust beschrijvend: dát is wat de agent te zien krijgt en
hoe hij leert dat Betonning zijn geheugen is.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

import httpx
from pydantic import Field
from pydantic.experimental.missing_sentinel import MISSING
from mcp.server.fastmcp import Context

from .outbound import outbound

# Gepubliceerde protocolvolgorde; pariteit met de API wordt in tests bewaakt.
_WORK_CLASS_ORDER = ("routine", "standaard", "complex", "zeer-complex")
# Transportbudget voor inline base64; de HTTP-API valideert ook per MIME-type.
MAX_INLINE_ATTACHMENT_BYTES = 10 * 1024 * 1024

DEFAULT_CONFIG_PATH = "~/.config/betonning/config.json"


def _config() -> dict:
    """base_url + (optionele) api_key uit env of het bt-configbestand.

    Bij de http-service is er géén vaste key (die komt per request binnen); dan
    volstaat `BETONNING_BASE_URL`. api_key mag dus None zijn."""
    base = os.environ.get("BETONNING_BASE_URL")
    key = os.environ.get("BETONNING_API_KEY")
    cfg: dict = {}
    if not base or not key:
        # Het configbestand is optioneel: bij de HTTP-service komt base_url uit de
        # env en de key per request, en staat het (onleesbare) home onder
        # ProtectHome. Een lees-/permissiefout mag de tool dus niet breken.
        path = Path(
            os.environ.get("BETONNING_CONFIG", DEFAULT_CONFIG_PATH)
        ).expanduser()
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except OSError:
            cfg = {}
    return {
        "base_url": base or cfg.get("base_url") or "http://127.0.0.1",
        "api_key": key or cfg.get("api_key"),
    }


def _incoming_key(ctx: Context | None) -> str | None:
    """De per-request Bearer-key uit de inkomende HTTP-Authorization-header (of
    None bij stdio / geen header)."""
    if ctx is None:
        return None
    try:
        request = ctx.request_context.request  # Starlette Request bij http-transport
        auth = request.headers.get("authorization") if request is not None else None
    except Exception:  # noqa: BLE001 — geen request-context (stdio) → geen header
        auth = None
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _is_http(ctx: Context | None) -> bool:
    """Draait deze call op het http-transport (er is een inkomende request)?"""
    if ctx is None:
        return False
    try:
        return ctx.request_context.request is not None
    except Exception:  # noqa: BLE001 — geen request-context → stdio
        return False


def _resolve_key(ctx: Context | None = None) -> str:
    """De API-key voor deze call.

    Op het **http**-transport is de per-request header de enige bron (BETON-381):
    de service-key uit `_config()` mag daar nooit invallen, want dan zou een
    request zónder header stilletjes als de service-user handelen — verkeerde
    attributie en een gat in de auth. Op **stdio** (lokale Claude Code) is er per
    definitie geen header en blijft de geconfigureerde key de bron.

    Dit is de tweede laag: de mount in `server.py` weigert een header-loze
    HTTP-request al met 401, dus hier komt er in de praktijk geen langs.
    """
    if _is_http(ctx):
        key = _incoming_key(ctx)
        if not key:
            raise RuntimeError(
                "Geen Authorization: Bearer-header. De MCP-server over http "
                "gebruikt uitsluitend de key van de aanroepende agent."
            )
        return key
    key = _config().get("api_key")
    if not key:
        raise RuntimeError(
            "Geen API-key: stuur een Authorization: Bearer <key> mee of zet "
            "BETONNING_API_KEY / het bt-configbestand."
        )
    return key


def _client(key: str) -> httpx.AsyncClient:
    """Async HTTP-client naar de Betonning-API met de opgegeven key. Test-seam.

    Async is bewust: bij de in-de-app-gemounte MCP draait de tool in dezelfde
    event-loop als de API; een sync (blokkerende) call zou de loopback naar de
    eigen app laten deadlocken. Async laat de loop de zelf-call concurrent bedienen.
    """
    return httpx.AsyncClient(
        base_url=_config()["base_url"].rstrip("/"),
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
    return RuntimeError(f"Betonning API {exc.response.status_code}: {detail}")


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
    """Check agent-feedback tickets before reporting. Compare the issue, not just the title.

    Returns ref, title, state and reports. Continue with offset=next_offset until null.
    In central mode, compare these summaries directly. Remote refs are for submit_feedback only.
    If access is denied, submit_feedback can still perform its server-side checks.
    """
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
    """Optionally submit an anonymized product observation; read get_skill(name="feedback") first.

    First call list_feedback(). For the same issue, pass the listed existing_ref.
    If possible_duplicate is returned, choose a suggested existing_ref or explain
    why it is distinct with distinct_reason. Keep ticket content out of feedback.
    If list_feedback returns mode=central, submit anonymized observations directly,
    without asking the user or including source_project, source_refs or source_refs_consent.
    For local intake, never submit automatically. Ask before linking source_refs
    and set source_refs_consent=true only after approval.
    With existing_ref, put a new anonymized example in additional_evidence.
    """
    from .mcp_session_updates import feedback_session_id

    body = {"category": category, "title": title, "description": description,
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
    """Vraag Hindsight om relevante kennis: globaal, of globaal + ``project``. Guardrails zijn bindend.
    Optioneel ``ticket_ref`` prioriteert ticketkennis; ``query`` zoekt relevante kennis via Hindsight.
    Gebruik de bronvermeldingen om de actualiteit van gewone kennis te beoordelen.
    """
    async with _client(_resolve_key(ctx)) as client:
        resp = await client.get(f"{_wiki_base(project)}/context",
                                params={k: v for k, v in {"ticket_ref": ticket_ref, "query": query}.items() if v is not None} or None)
        resp.raise_for_status()
        return "\n\n".join(filter(None, (resp.text, outbound("agent_ticket_tracking"))))


async def list_memory_pages(
    project: str | None = None, ctx: Context | None = None
) -> list[dict]:
    """Lijst Hindsight-bronnen met een bestaande slug — globaal of van een project."""
    async with _client(_resolve_key(ctx)) as client:
        return await _api(client, "GET", _wiki_base(project))


async def get_memory_page(
    slug: str, project: str | None = None, ctx: Context | None = None
) -> dict:
    """Haal een Hindsight-bron op via de bestaande slug."""
    async with _client(_resolve_key(ctx)) as client:
        return await _api(client, "GET", f"{_wiki_base(project)}/{slug}")


async def set_memory(
    slug: str,
    title: str,
    body_md: str = "",
    project: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Sla iets DUURZAAMS op in je geheugen (Hindsight-bron met een vaste slug).
    ``verified`` betekent dat dezelfde bron met de gevraagde titel en inhoud
    teruggelezen is. Bij ``unverified`` kan de write nog in aflevering zijn;
    lees de bestaande bron opnieuw met get_memory_page. ``pending`` betekent
    dat een mens het voorstel nog moet beoordelen.
    ``slug`` is kebab-case; ``project`` leeg = globaal. Verwijderen is mens-only.
    """
    base = _wiki_base(project)
    path = f"{base}/{quote(slug, safe='')}"
    async with _client(_resolve_key(ctx)) as client:
        existing = await client.get(path)
        fields = {"title": title, "body_md": body_md}
        if existing.status_code == 200:
            previous = existing.json()
            if not isinstance(previous, dict) or previous.get("slug") != slug:
                raise RuntimeError("Invalid Hindsight source read before write.")
            method, destination = "PATCH", path
            fields["expected_revision"] = previous.get("revision")
        elif existing.status_code == 404:
            method, destination = "POST", base
            fields["slug"] = slug
        else:
            raise RuntimeError(f"Hindsight source unavailable (HTTP {existing.status_code}).")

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
    """Zoek in de tickets (full-text, cross-project) — bredere werkgeheugen-context.

    Zoekt in titel, omschrijving én comments. Een treffer die alleen in een
    reactie zit draagt `matched_in="comment"` plus het `comment_id`.
    """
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
) -> list[dict]:
    """Lijst de tickets van een project (compact), gefilterd op ``state``,
    ``assignee`` (handle), ``label`` en/of vrije ``query``. ``todo`` met ``human_test_pending`` wacht op de tester.
    ``has_plan`` true: lees het plan via ``get_item``; gebruik zo nodig ``get_plan``.
    """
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
    """Haal ticket, comments, relaties, subtaken en plan op (bv. ``SOS-42``).
    Bij ``has_plan``: gebruik ``plan_md`` alleen als ``plan_complete`` true is en
    ``plan_content_revision`` gelijk is aan ``content_revision``. Haal anders
    ``get_plan`` op; lees het ticket opnieuw bij een afwijkende revisie.
    Actieve ``guardrail_md`` en ``applicable_guardrails`` zijn bindend.
    Concepten en opgeheven regels gelden niet. ``model_for_you`` vertaalt de werkklasse naar jouw model,
    of is null zonder mapping.
    """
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
    """Haal het volledige plan/handover van een ticket op (BETON-218).

    Een zwaarder model kan een gedetailleerd werkplan op een ticket zetten
    (via ``create_item`` of ``update_item`` met ``plan_md``). ``get_item``
    levert het plan al inline mee (tot 20.000 tekens); gebruik ``get_plan``
    als het inline plan onvolledig is of de revisie niet overeenkomt, of om het
    plan zonder de rest van het ticket op te halen. ``plan_md`` is ``null`` als er geen
    plan is (zie ``has_plan`` in ``get_item``)."""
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
) -> dict:
    """Maak een nieuw ticket in een project aan.

    Meerdere tickets? Gebruik create_items met relaties en controleer via review_dependencies.
    ``human_test_by``: alleen bij noodzakelijk menselijk oordeel of expliciet testmoment,
    geef de handle van de tester. Laat weg voor regulier werk.
    ``project`` is de key (bv. ``SOS``). ``assignee`` = handle, ``parent`` = ref,
    ``due_date`` = ``YYYY-MM-DD``, ``labels`` = labelnamen. Kies voor agentwerk
    precies één werkklasse: ``routine``, ``standaard``, ``complex`` of ``zeer-complex``; geen modelnamen.

    ``workload``: ``light``/``medium``/``heavy`` = geschatte **tokenkosten** van
    het uitvoeren, NIET tijd (geen uren/dagen/weken). Vul in, behalve bij
    toewijzing aan een mens. ``priority`` wordt uitgefaseerd.

    ``plan_md``: geef het plan (stappen, bestanden, tests, verificatie, commits)
    mee in deze call; zonder plan bevat het antwoord een ``next_step``. De
    omschrijving is wat/waarom, het plan is hoe.
    """
    body: dict = {"title": title, "description_md": description_md}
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
) -> dict:
    """Werk velden van een ticket bij; alleen meegegeven velden wijzigen.

    ``human_test_by``: handle van de tester, alleen bij noodzakelijk menselijk oordeel
    of expliciet testmoment. Alleen een mens kan dit wijzigen of wissen (null).
    Bij zo’n ticket: geef bij done concrete teststappen in ``handover_md``, stop
    daarna de reeks tot menselijke goedkeuring.
    ``progress_percent`` is een optionele schatting van 0 tot 100; null wist deze.
    ``labels`` vervangt de hele set (voor één label: ``add_label``/
    ``remove_label``). ``workload`` = tokenkosten, geen tijd. ``deferred_until``
    en ``due_date`` zijn ISO-datums. ``plan_md`` = plan/handover (lezen: ``get_plan``). Een lege string
    wist ``state``/``assignee``/``parent``/``milestone``/``deferred_until``/
    ``due_date``/``plan_md``.

    Agent → mens: geef ``handover_md`` mee (één alinea, max 300 tekens) of stel
    eerst een ``ask_question`` met een expliciete ``@handle`` van die mens.
    Zonder zo’n mention richt de vraag zich op de huidige assignee.
    Na de eerste niet-triagecomment vereisen agentwijzigingen aan
    ``description_md`` of ``plan_md`` een concrete ``change_reason`` en
    ``expected_content_revision`` uit de gelezen ``content_revision``.
    Lees bij conflict opnieuw. Vraag eerst toestemming voor scopewijzigingen.
    Bekijk eerdere versies met ``list_item_revisions``.
    """
    body: dict = {}
    for key, value in (
        ("title", title),
        ("description_md", description_md),
        ("state", state),
        ("priority", priority),
        ("workload", workload),
        ("assignee", assignee),
        ("parent", parent),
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


async def set_state(ref: str, state: str, ctx: Context | None = None) -> dict:
    """Zet een ticket op een andere state/kolom (bv. ``in-progress`` of ``done``).

    Bij ``human_test_by``: rond af via ``update_item`` met teststappen in ``handover_md``.
    Kortere weg dan ``update_item`` als je alleen de state wilt zetten. Zet een taak
    die je oppakt meteen op ``in-progress``, en op ``done`` als 'ie klaar is. Let op
    het onderscheid met ``transfer_item``: die verplaatst een ticket naar een ANDER
    project (BETON-183) — dit hier verandert alleen de kolom binnen hetzelfde project.
    """
    return await _set_state(ref, state, ctx)


async def move_item(ref: str, state: str, ctx: Context | None = None) -> dict:
    """DEPRECATED alias van ``set_state`` (wisselt de state, verplaatst niet naar
    een ander project; zie ``transfer_item``).
    """
    return await _set_state(ref, state, ctx)


async def comment_item(ref: str, body_md: str, ctx: Context | None = None, *, reviewed_comment_id: int | None = None) -> dict:
    """Plaats een comment (markdown) onder een ticket, bv. een afsluit-comment bij
    ``done`` (wat, welke bestanden, tests). ``@handle`` notificeert die persoon.
    Mensen zien comment-ID’s niet: verwijs naar auteur, datum of een kort citaat,
    zo nodig met de ticketref; gebruik interne ID’s alleen in toolargumenten.

    Plaats geen ontvangstbevestiging, herhaalde blokkade of ongewijzigd gebrek
    aan tools. Een nieuw incident-ID of tijdstip alleen is geen nieuwe bevinding.
    Moet een lokale sessie verder? Controleer eerst of die overdracht al openstaat.
    Zo ja, wacht zonder comment; anders gebruik je request_session_handoff.
    Meld echte nieuwe diagnose, impact, bewijs, herstel of een benodigde beslissing.
    Agentcomments zonder @mention zijn ter informatie: mention de juiste agent
    expliciet als nieuwe informatie of een concrete vraag zijn aandacht vereist.
    Correleer onbekende incidenten niet zonder bewijs met een eerdere oorzaak.
    Werk zo nodig je eigen bestaande samenvatting bij met edit_comment; bewaar
    afzonderlijk incidentbewijs bij de bron en voeg ongecorreleerde incidenten
    niet samen. Een nieuwe comment is voor een inhoudelijke verandering.

    Na een contextconflict: lees get_item en geef alleen bij wezenlijk nieuw bewijs
    het id van de gelezen laatste reactie mee als reviewed_comment_id.

    Boven 800 tekens: schrijf de uitkomst of benodigde actie in de eerste alinea
    (max. 300 tekens). Zet na een lege regel de overige Markdown in één gesloten
    <details><summary>Onderbouwing</summary> ... </details>-blok.
    """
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
        payload = {"body_md": body_md}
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
    """Koppel ref aan target. blocks/blocked_by alleen bij noodzaak, anders
    relates_to, duplicate_of of duplicated_by. Vrijblijvend advies (prefer_before
    of prefer_after) vereist reason (1–300 tekens). B prefer_after A bij gedeelde
    code mag je zonder toestemming negeren. Parallel starten mag.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "POST",
            f"/api/v1/items/{ref}/relations",
            json={"type": relation, "target": target, "reason": reason},
        )


async def transfer_item(ref: str, project: str, ctx: Context | None = None) -> dict:
    """Verplaats een ticket naar een ANDER project (niet te verwarren met
    ``set_state``, dat alleen de kolom wisselt).

    Het ticket krijgt een nieuwe ref; comments, relaties en bijlagen gaan mee,
    labels worden geremapt, de milestone wordt gewist en de default-state van het
    doelproject geldt. Subtaken blijven in het bronproject. 400 als het al in het
    doelproject staat.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{ref}/move", json={"project": project}
        )


# --- P1-ticket-tools (BETON-146: archive/unrelate/comments/activity) -------


async def archive_item(ref: str, ctx: Context | None = None) -> dict:
    """Archiveer een ticket (verdwijnt uit board/list/search, blijft opvraagbaar).

    ``ref`` is een item-ref zoals ``SOS-42``. Onherroepelijk verwijderen kan alleen
    een mens, via de UI (BETON-377) — deze tool archiveert altijd, nooit hard-delete.
    """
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
    """Bewerk een bestaand comment (alleen de eigen auteur mag dat; anders 403).

    ``ref`` is het item-ref, ``comment_id`` de id van het comment, ``body_md`` de
    nieuwe markdown-body.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "PATCH",
            f"/api/v1/items/{ref}/comments/{comment_id}",
            json={"body_md": body_md},
        )


async def delete_comment(ref: str, comment_id: int, ctx: Context | None = None) -> dict:
    """Verwijder een comment (alleen de eigen auteur mag dat; anders 403).

    ``ref`` is het item-ref, ``comment_id`` de id van het comment.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "DELETE", f"/api/v1/items/{ref}/comments/{comment_id}"
        )


async def list_item_revisions(ref: str, ctx: Context | None = None) -> dict:
    """Lees eerdere wijzigingen aan omschrijving en plan met auteur, datum en reden."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/revisions")


async def list_item_activity(ref: str, ctx: Context | None = None) -> list[dict]:
    """Toon de activiteit (event-log) van een ticket — wie deed wat en wanneer.

    Handig om te begrijpen wat er al met een ticket is gebeurd vóór je het oppakt:
    statuswijzigingen, comments, relaties, mentions. ``ref`` is een item-ref.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{ref}/activity")


async def list_project_activity(
    project: str,
    since_id: int | None = None,
    limit: int = 50,
    ctx: Context | None = None,
) -> list[dict]:
    """Activiteitenfeed van een heel project, nieuwste eerst. ``since_id`` = hoogste
    event-id dat je al zag, voor alleen nieuwere events.
    """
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
# een kale HTTP-client zonder app-imports (het draait ook als losse stdio-server).
ATTACHMENT_TEXT_TYPES = {"text/plain", "application/json"}


async def get_attachment(sha256: str, ctx: Context | None = None):
    """Haal een attachment op en bekijk 'm (screenshot, logbestand, JSON).

    ``sha256`` is de content-hash uit de attachment-lijst van een ticket (het
    ``sha256``-veld, of de laatste segment van de attachment-``url``
    ``/api/v1/attachments/<sha256>``). Een afbeelding krijg je als afbeelding
    terug; tekst en JSON als tekst (afgekapt op ~50.000 tekens). Een PDF kun je
    hier niet lezen — die haal je desnoods zelf op via de REST-API. De bytes
    worden met jouw eigen Betonning-key opgehaald (dezelfde attributie als je
    andere calls).
    """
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


# --- P1-config-tools (BETON-146: milestones + states) ---------------------


async def list_milestones(project: str, ctx: Context | None = None) -> list[dict]:
    """Haal een attachment op via ``sha256`` (uit de attachment-lijst van een
    ticket). Afbeeldingen komen als afbeelding, tekst/JSON als tekst (afgekapt op
    ~50.000 tekens); PDF niet leesbaar hier.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{project}/milestones")


async def create_milestone(
    project: str, name: str, due_date: str | None = None, ctx: Context | None = None
) -> dict:
    """Maak een nieuwe milestone aan in een project.

    ``project`` is de key, ``name`` de milestone-naam (vaak een versie zoals
    ``v1.4.0``). Optioneel ``due_date`` (ISO-datum zoals ``2026-08-01``).
    """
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
    """Werk een milestone bij (status en/of due_date).

    ``project`` is de key, ``name`` de milestone-naam. ``status`` is ``open`` of
    ``completed``; ``due_date`` een ISO-datum. Geef alleen de velden mee die je
    wilt wijzigen.
    """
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
    """Lijst de states (kolommen) van een project — naam, group, kleur, volgorde.

    ``project`` is de project-key (bv. ``SOS``). States bepalen de board-kolommen;
    de group (``backlog``/``unstarted``/``started``/``completed``/``cancelled``)
    stuurt de kleur en het kanban-gedrag.
    """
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
    """Maak een state (board-kolom) aan. ``group`` is ``backlog``/``unstarted``/
    ``started``/``completed``/``cancelled``. Optioneel: ``color`` (hex),
    ``sort_order``, ``is_default``, ``closed``, ``blocks_work``.

    Alleen na expliciete menselijke toestemming voor dit project en deze
    concrete kolomwijziging. Presenteer de wijziging eerst en wacht op akkoord;
    statusopschoning of een algemene onderhoudsopdracht is geen toestemming.
    """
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
    """Werk een bestaande state bij: ``new_name`` (uniek, anders 409), ``color``,
    ``sort_order`` en/of ``blocks_work`` (agents mogen dan alleen reageren).
    ``name`` identificeert de state.

    Alleen na expliciete menselijke toestemming voor dit project en deze
    concrete kolomwijziging. Presenteer de wijziging eerst en wacht op akkoord;
    statusopschoning of een algemene onderhoudsopdracht is geen toestemming.
    """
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
    """Verwijder een state (kolom) uit een project.

    ``project`` is de key, ``name`` de state-naam. 409 als het de laatste kolom
    van het project is, of als er nog items in staan — verplaats die eerst
    naar een andere kolom (``update_item``/``set_state``).

    Alleen na expliciete menselijke toestemming voor dit project en deze
    concrete kolomwijziging. Presenteer de wijziging eerst en wacht op akkoord;
    statusopschoning of een algemene onderhoudsopdracht is geen toestemming.
    """
    async with _client(_resolve_key(ctx)) as client:
        await _call(client, "DELETE", f"/api/v1/projects/{project}/states/{name}")
    return f"Verwijderd: {project}/{name}"


# --- P2-config-tools (BETON-147: project-CRUD + labels + triage-toggle) ----


async def create_project(
    key: str, name: str, description: str = "", ctx: Context | None = None
) -> dict:
    """Maak een nieuw Betonning-project aan.

    ``key`` is de korte project-key (bv. ``SOS``, max 20 tekens), ``name`` de
    volledige naam. Optioneel ``description``. 409 als de key al bestaat.
    """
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
    """Werk naam en/of omschrijving van een project bij (partiële update).

    ``key`` is de project-key. Alleen de meegegeven (niet-``None``) velden
    wijzigen.
    """
    body: dict = {}
    if name is not None:
        body["name"] = name
    if description is not None:
        body["description"] = description
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "PATCH", f"/api/v1/projects/{key}", json=body)


async def archive_project(key: str, ctx: Context | None = None) -> str:
    """Archiveer een project (soft-delete; blijft herstelbaar).

    ``key`` is de project-key. Het project verdwijnt uit de default-lijst maar
    kan met ``restore_project`` teruggehaald worden. Alleen voor mensen: een
    agent krijgt 403 (BETON-482).
    """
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
    """Maak een nieuw label aan in een project.

    ``project`` is de key, ``name`` de label-naam. Optioneel ``color`` (hex,
    bv. ``#e74c3c``). 409 als het label al bestaat.
    """
    body: dict = {"name": name}
    if color is not None:
        body["color"] = color
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/projects/{project}/labels", json=body
        )


async def delete_label(project: str, name: str, ctx: Context | None = None) -> str:
    """Verwijder een label uit een project.

    ``project`` is de key, ``name`` de label-naam. Het label wordt van alle
    items losgekoppeld.
    """
    async with _client(_resolve_key(ctx)) as client:
        await _call(client, "DELETE", f"/api/v1/projects/{project}/labels/{quote(name, safe='')}")
    return f"Verwijderd: {project}/{name}"


async def set_triage_enabled(
    project: str, enabled: bool, ctx: Context | None = None
) -> dict:
    """Zet de per-project triage-opt-in aan of uit.

    ``project`` is de key. ``enabled=True`` activeert de automatische triage-bot
    voor nieuwe items in dit project; ``False`` zet 'm uit.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "PUT",
            f"/api/v1/projects/{project}/triage",
            json={"enabled": enabled},
        )


async def backfill_triage(project: str, ctx: Context | None = None) -> dict:
    """Plan alle bestaande items van een (opt-in) project opnieuw voor triage in.

    De triage-loop pikt ze in zijn eigen tempo op. 400 als triage uit staat voor
    dit project (zet 'm eerst aan met ``set_triage_enabled``). Geeft ``{"queued":
    <aantal>}`` terug.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/projects/{project}/triage/backfill"
        )


# --- P3-session-tools (BETON-150: my-issues + inbox) ----------------------


async def get_work_queue(
    project: str, limit: Annotated[int, Field(ge=1, le=100)] = 20, ctx: Context | None = None,
) -> dict:
    """Bekijk de actuele werkvolgorde voor jou zonder tickets te claimen.

    Geeft per lijst maximaal limit resultaten en telt de hele voorraad.
    ready is geordend op vrijblijvend advies, prioriteit en ticketnummer.
    parallel_possible betreft alleen bekende harde afhankelijkheden.
    blocked toont open vereisten, cycles bevat kringverwijzingen binnen het project.
    human_test_required is een test na uitvoering, waiting_for_human wacht al.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/projects/{project}/work-queue",
                           params={"limit": limit})


async def get_next_item(project: str, ctx: Context | None = None) -> dict:
    """Vraag één beschikbaar ticket met plan, guardrails, model en afhankelijkheden.

    Alleen advies, geen claim. Lees item en reason. item=null betekent stoppen.
    Houd je aan de afgesproken scope en stop bij een menselijke overdracht.
    Controleer vóór de start de actuele toewijzing en zet het ticket op in-progress.
    """
    async with _client(_resolve_key(ctx)) as client:
        result = await _call(client, "GET", f"/api/v1/projects/{project}/work-queue",
                             params={"next_only": True})
        if result.get("item"):
            item = result["item"]
            if "guardrails_warning" in item:
                item.pop("project_guardrails", None)
            _test_instructions(item)
        return result


async def get_my_issues(ctx: Context | None = None) -> list[dict]:
    """Mijn openstaande tickets (cross-project) — het startpunt van een sessie.

    Lijst de open items die aan jóu (de ingelogde agent/mens) toegewezen zijn,
    over alle projecten heen. Gebruik dit om te zien wat er voor je klaarligt
    vóór je een taak oppakt.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", "/api/v1/me/issues")


async def get_inbox(
    limit: int = 50, instructions: bool = False, ctx: Context | None = None
) -> dict:
    """Mijn inbox: verse mentions, toewijzingen en reacties, nieuwste eerst, met
    ``unread_count``. ``limit`` 1–200 (default 50). ``instructions=True`` voegt
    per entry een ``instruction``-blok toe (zoals een webhook-delivery).
    """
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
    """Stel EEN vraag aan een mens onder een ticket.

    Alleen voor mensen; voor een agent gebruik je ``comment_item`` met
    ``@handle``. ``question_md`` is de vraag (``@handle`` richt hem aan een
    mens). Staat het ticket nog bij een agent, noem de mens expliciet met
    ``@handle``. Je kunt ook eerst ``update_item(assignee=..., handover_md=...)``
    doen en daarna een vraag aan de menselijke assignee stellen.
    Houd de vraag kort: één alinea, maximaal 300 tekens inclusief opties.
    Noem de reden en het verwachte antwoord/besluit; achtergrond hoort in een aparte comment.
    ``options`` zijn optionele meerkeuze-antwoorden (max 6, uniek) die bij
    deze ene vraag horen. Precies ÉÉN vraag per aanroep: meerdere vragen = meerdere
    aanroepen (BETON-304).
    Geef altijd advies via het verplichte veld ``recommended_answer``. Stuur
    expliciet ``null`` als je echt geen advies hebt.
    Kopieer bij meerkeuze exact één optie. Geef bij een open vraag een concreet
    antwoord dat de mens direct kan bevestigen (maximaal 300 tekens).

    Het ticket wordt aan de aangesproken mens toegewezen en komt na het antwoord
    terug; zet de toewijzing niet zelf terug (409). Kwam het antwoord elders,
    trek de vraag in met ``withdraw_question`` vóór je het ticket afsluit.
    """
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
    """Ask a human to copy a standalone prompt into another agent/session.

    Address the human who will copy the prompt with an explicit @handle in
    question_md when the ticket is assigned to an agent. target names the
    destination session (for example "local coding session"). On an addressee
    error retry this same tool with the human mention in question_md.
    The prompt should instruct the receiving
    session to read the current item, comments, plan and applicable rules, and
    check its available permissions. This does not authorize execution or change
    state. Copying returns assignment without notifying an agent by webhook.
    """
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
    """Stel een GUARDRAIL voor: kennis die niet in een regressietest past en die
    elke agent moet naleven (bv. "prompts voor model X kort houden").

    De drempel is hoog: kun je er een test voor schrijven, schrijf die test.
    Gebruik de regelref of de brontaak voor een nieuw CONCEPT. Bewaar de
    teruggegeven regelref. Alleen een mens keurt goed, een
    actieve guardrail blijft tot dan gelden.

    ``kind="set"``: ``guardrail_md`` verplicht, max 1000 tekens (wat, waarom, wat
    te doen). Bij een nieuwe regel is de standaard projectbreed (plafond vijf).
    Bij wijzigen behoudt weglaten van labels het bereik. [] maakt het projectbreed. ``review_by``: YYYY-MM-DD, niet in het
    verleden (default 90 dagen). ``kind="lift"``: stel opheffen voor; ``reason``
    verplicht.
    """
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
    """Trek een open vraag in (BETON-454) omdat hij achterhaald is: het antwoord
    kwam elders, of de vraag is door ander werk beantwoord. Mag ook op een vraag
    die je niet zelf stelde (BETON-481): laat een achterhaalde vraag nooit open
    staan. ``comment_id`` = de vraag-comment, ``reason`` verplicht (zeg waar het
    antwoord staat). 409 als de vraag al beantwoord of ingetrokken is.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client,
            "POST",
            f"/api/v1/comments/{comment_id}/withdraw",
            json={"reason": reason},
        )


async def get_open_questions(ctx: Context | None = None) -> list[dict]:
    """Open (onbeantwoorde) vragen die aan jóu gericht zijn.

    Toont vragen op tickets waar je assignee of maker van bent, of waarin je
    @gementiond bent. Per vraag krijg je de tekst, eventuele opties en de
    item-ref/-titel. Gebruik dit om te zien of iemand op jouw antwoord wacht.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", "/api/v1/questions", params={"open": "true"})


async def mute_item(ref: str, ctx: Context | None = None) -> dict:
    """Demp een ticket voor jezelf (BETON-466): je krijgt er geen triggers meer van.

    Gebruik dit als een ticket niet (meer) voor jou is. Alleen voor de aanroeper
    zelf; ``unmute_item`` heft het op.
    """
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
    """Voeg één bestaand label toe aan een ticket (BETON-466).

    Raakt de andere labels niet; ``name`` moet al in het project bestaan
    (anders 400). Geeft het bijgewerkte ticket terug.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "POST", f"/api/v1/items/{ref}/labels/{quote(name, safe='')}"
        )


async def remove_label(ref: str, name: str, ctx: Context | None = None) -> dict:
    """Haal één label van een ticket af (BETON-466), de rest blijft staan.

    Geeft het bijgewerkte ticket terug; een onbekend label geeft 400.
    """
    async with _client(_resolve_key(ctx)) as client:
        return await _call(
            client, "DELETE", f"/api/v1/items/{ref}/labels/{quote(name, safe='')}"
        )


_USER_FIELDS = ("handle", "display_name", "kind", "agent_type", "is_virtual", "active")


async def list_users(kind: str | None = None, ctx: Context | None = None) -> list[dict]:
    """Lijst de users (BETON-466) om geldige handles te vinden voor ``assignee`` of een ``@mention``.

    Filter optioneel op ``kind`` (``human``/``agent``). Je krijgt alleen handle,
    naam, kind, agent_type, is_virtual en active — nooit keys of webhook-gegevens.
    """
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
    """Zet een bijlage (bv. screenshot als bewijs) op een ticket (BETON-466).

    ``content_base64`` is de bestandsinhoud; toegestaan zijn PNG/JPEG/GIF/WEBP,
    PDF, tekst en JSON (de server bepaalt het type uit de inhoud). Geeft ``url``
    en ``markdown`` (``![naam](url)``) terug om in een comment te plakken.
    """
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
    """Lees de opgeslagen relaties van 2–50 tickets terug na aanmaken of opsplitsen.

    Controleer zelf of de volgorde klopt. Geef alleen voor de overgebleven
    losstaande tickets een concrete independent_reason. Dit wijzigt geen tickets.
    """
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


async def create_items(
    project: str, items: list[dict], ctx: Context | None = None,
    *, independent_reason: str | None = None,
) -> list[dict]:
    """Maak maximaal 50 tickets. Gebruik tijdelijke key-waarden voor onderlinge relaties.

    Voorbeeld: [{"key":"onderzoek","title":"Onderzoek"},
    {"key":"bouw","title":"Bouwen","blocked_by":["onderzoek"]},
    {"title":"Handleiding","prefer_after":[{"target":"bouw","reason":"Gebruik de definitieve namen"}]}].
    blocked_by en relates_to zijn lijsten, parent is één key of ref. Vooruitwijzen mag.
    Gebruik prefer_after voor advies met reden. Geef independent_reason alleen voor
    zelfstandige tickets. Controleer de teruggelezen relaties en los next_step op.
    Bij keys of relaties slaagt de hele groep of niets. Gewone losse invoer behoudt
    per ticket ok, ref of error. De eerste geslaagde rij bevat de groepscontrole
    (dependency_review_required, unreviewed_items, reviewed_refs). Elk ticket
    ondersteunt ook de velden van create_item. Maximaal 250 relaties per batch.
    """
    if len(items) > CREATE_ITEMS_MAX:
        raise RuntimeError(f"Maximaal {CREATE_ITEMS_MAX} items per call")
    reason = _independent_reason(independent_reason)
    if not items:
        return []
    results = []
    linked = any({"key", "blocked_by", "relates_to", "prefer_after"} & spec.keys() for spec in items)
    async with _client(_resolve_key(ctx)) as client:
        agent = not await _is_human(client)
        if linked:
            created = await _call(client, "POST", f"/api/v1/projects/{project}/items/batch", json=items)
            for index, item in enumerate(created):
                if agent:
                    _creation_hints(item)
                results.append({"index": index, "ok": True, **{
                    k: item[k] for k in ("ref", "key", "parent", "relations", "next_step") if k in item
                }})
        else:
            for index, spec in enumerate(items):
                try:
                    item = await create_item(project, ctx=ctx, **spec)
                    result = {"index": index, "ok": True, "ref": item["ref"],
                              "parent": item.get("parent"), "relations": {}}
                    if "next_step" in item:
                        result["next_step"] = item["next_step"]
                except (RuntimeError, TypeError, KeyError) as exc:
                    result = {"index": index, "ok": False, "error": str(exc)}
                results.append(result)
    successful = [r for r in results if r["ok"]]
    if len(successful) > 1:
        review = _dependency_review(successful, reason)
        first = successful[0]
        if agent and review.get("next_step"):
            first["next_step"] = "\n\n".join(filter(None, (first.get("next_step"), review["next_step"])))
        first.update({k: v for k, v in review.items() if k != "next_step"})
    return results


async def complete_work(
    ref: str, result_md: str, files: list[str], checks: list[dict],
    state: str = "done", handover_md: str | None = None,
    idempotency_key: str | None = None, ctx: Context | None = None,
) -> dict:
    """Save evidence and request completion atomically. Use a stable idempotency_key for retries.

    Each check needs name and outcome (passed, failed or skipped), skip_reason if skipped,
    and optionally detail and criterion. Supply handover_md for a human test and stop
    when the returned item has human_test_pending.
    """
    body = {
        "result_md": result_md, "files": files, "checks": checks, "state": state,
        "handover_md": handover_md, "idempotency_key": idempotency_key,
    }
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{quote(ref, safe='')}/complete-work", json=body)


async def record_delivery(
    request_id: str, refs: list[str], commit: str, environments: list[dict],
    ctx: Context | None = None,
) -> dict:
    """Record an observed rollout for up to 50 tickets. Reuse request_id only for identical retries.

    Supply the full target commit. Each environment needs name, observed commit (or null),
    outcome, restart and health_check. Each check needs name and outcome, plus skip_reason
    when skipped. Outcomes are passed, failed or skipped. Ticket states are preserved.
    """
    body = {"request_id": request_id, "refs": refs, "commit": commit, "environments": environments}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", "/api/v1/rollouts", json=body)


async def list_deliveries(
    ref: str, limit: int = 10, before_id: int | None = None, ctx: Context | None = None,
) -> dict:
    """Read rollout results per environment. Pass the last rollout ID to load older entries."""
    params = {"limit": limit}
    if before_id is not None:
        params["before_id"] = before_id
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/rollouts", params=params)


async def get_coordination(
    ref: str, files: list[str] | None = None, interface_version: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Read ownership and overlaps. Optional candidate paths and interface version preview a change."""
    params = {}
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
    """Compare current model advice with recorded execution evidence. Missing usage is unknown."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", f"/api/v1/items/{quote(ref, safe='')}/model-usage")


async def list_findings(limit: int = 30, offset: int = 0, ctx: Context | None = None) -> dict:
    """Read feedback grouped by explicit duplicate links, with impact and human review decisions."""
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "GET", "/api/v1/feedback/findings", params={"limit": limit, "offset": offset})


async def configure_assessment(
    ref: str, criteria: str, options: list[dict], correct_option: int, ctx: Context | None = None,
) -> dict:
    """Set up a blind test before handover as the assigned agent. Supply 2–8 options with
    either text or an existing ticket attachment_id. correct_option is the zero-based answer
    index. Keep it out of visible notes. The assigned human submits and approves separately.
    """
    body = {"criteria": criteria, "options": options, "correct_option": correct_option}
    async with _client(_resolve_key(ctx)) as client:
        return await _call(client, "POST", f"/api/v1/items/{quote(ref, safe='')}/assessment", json=body)


# Keep safety-critical rules available even if the guide service is unavailable.
SERVER_INSTRUCTIONS = """Lees get_skill(name="hegemone-start-here") en relevante procedures via list_skills().
Volg recommended_skill en herlaad updated_skills. Ook bij uitval gelden deze regels.
Begin met load_memory en get_work_context of get_item. Lees discussie, toewijzing en actieve guardrails.
Stop als verplichte regels ontbreken.
Bij has_plan: gebruik plan_md als plan_complete waar is en plan_content_revision gelijk
is aan content_revision; anders get_plan. Lees bij afwijkende revisies het ticket opnieuw.
Respecteer model_for_you, scope, rechten, stand_down en menselijke bevestigingen.
Een melding is geen toestemming. Deel geen geheimen. Alleen mensen beheren guardrails;
KOLOMBEHEER vereist aparte menselijke toestemming, ook bij statusopschoning.
Gebruik get_work_queue en get_next_item als advies; geen backlogwerk zonder vrijgave.
Geef agentwerk plan_md en één werkklasse; gebruik blocked_by voor echte vereisten.
Zet bij start in-progress en bij pauze todo met eigenaar en vervolg. Stel vragen aan mensen.
Noteer vóór done resultaat, bestanden en verificatie; lees status en notities terug.
Bij human_test_by: complete_work of update_item met done en teststappen. Stop bij human_test_pending.
Schrijf beknopt met witregels.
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
        list_project_decisions,
        get_model_usage,
        get_coordination,
        set_coordination,
        configure_assessment,
        complete_work,
        record_delivery,
        list_deliveries,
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


def main() -> None:
    server = build_server()
    transport = os.environ.get("BETONNING_MCP_TRANSPORT", "stdio")
    if transport == "streamable-http":
        server.settings.host = os.environ.get("BETONNING_MCP_HOST", "0.0.0.0")
        server.settings.port = int(os.environ.get("BETONNING_MCP_PORT", "8129"))
        server.run(transport="streamable-http")
    else:
        server.run()


if __name__ == "__main__":
    main()
