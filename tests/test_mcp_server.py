"""MCP-server: de (async) memory-tools tegen een in-process ASGI-app (BETON-24).

`_client` wordt gepatcht naar een httpx.AsyncClient met ASGITransport zodat de
tools tegen de echte app praten zonder netwerk of draaiende server.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from betonning import db as db_module
from betonning import mcp_server
from betonning.repo import projects as projects_repo
from betonning.repo import users as users_repo
from betonning.server import create_app


def _direct_mcp_auth(monkeypatch, get_key):
    """Supply a synthetic caller for in-process calls without an HTTP request."""
    resolve_key = mcp_server._resolve_key

    def resolve(ctx=None):
        try:
            request = ctx.request_context.request if ctx is not None else None
        except ValueError:
            request = None
        if request is None:
            ctx = _ctx_with_auth(f"Bearer {get_key()}")
        return resolve_key(ctx)

    monkeypatch.setattr(mcp_server, "_resolve_key", resolve)


@pytest.fixture
def mcp_env(tmp_path, monkeypatch):
    db_path = str(tmp_path / "mcp.db")
    db_module.init_db(db_path).close()  # migreren (ASGITransport draait geen lifespan)
    conn = db_module.connect(db_path)
    _, key = users_repo.create(
        conn, handle="person", display_name="Person", kind="human"
    )
    projects_repo.create(conn, key="SOS", name="SOS")
    conn.close()

    _direct_mcp_auth(monkeypatch, lambda: key)
    app = create_app(db_path, enable_dispatcher=False)
    app.state.mcp_test_key = key
    monkeypatch.setattr(
        mcp_server,
        "_client",
        lambda key: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {key}"},
        ),
    )
    return app


def _run(coro):
    return asyncio.run(coro)


def test_workflow_tools_share_the_ticket_and_saved_evidence(mcp_env):
    """Exercise registration, argument binding and HTTP routes as one workflow."""
    server = mcp_server.build_server()

    async def call(name, **arguments):
        response = await server.call_tool(name, arguments)
        return json.loads(response[0].text)

    async def scenario():
        names = {tool.name for tool in await server.list_tools()}
        assert {"get_work_package", "list_project_decisions", "list_findings",
                "configure_assessment", "get_model_usage"} <= names
        item = await call("create_item", project="SOS", title="Review validation", state="todo",
                          plan_md="Check the form.")
        ref = item["ref"]
        draft = {"title": "Review validation", "files": ["form.py"]}
        preview = await call("preview_impact", project="SOS", items=[draft])
        assert preview["items"][0]["index"] == 0
        compact = await call("set_state", ref=ref, state="todo", compact=True)
        assert compact["content_revision"] == item["content_revision"]
        assert "description_md" not in compact
        details = await call("set_coordination", ref=ref, owner="person", scope="Validation",
                             files=["form.py"], integration_status="pending")
        assert (await call("get_coordination", ref=ref))["coordination"] == details["coordination"]
        assert (await call("get_model_usage", ref=ref))["runs"] == []
        context = await call("get_work_context", ref=ref)
        assert context["context"]["plan"]["plan_md"] == "Check the form."
        started = await call("start_work", ref=ref, expected_revision=context["revision"])
        assert started["state"] == "in-progress"
        changed = await call("get_work_context", ref=ref, previous_revision=context["revision"])
        assert changed["context"]["item"]["state"] == "in-progress"
        paused = await call("pause_work", ref=ref, expected_revision=changed["revision"],
                            reason="Review", owner="person", next_step="Check the result")
        assert paused["state"] == "todo"
        resumed = await call("get_work_context", ref=ref)
        await call("start_work", ref=ref, expected_revision=resumed["revision"])
        evidence = await call("upload_attachment", ref=ref, filename="example.txt", content_base64="RXhhbXBsZQ==")
        proposal = {"kind": "draft", "title": "Review the layout", "description_md": "Adjust spacing.",
                    "plan_md": "Compare narrow and wide layouts."}
        finding = await call("record_finding", ref=ref, category="improvement",
                             title="Review input styling", request_id="style",
                             followup_proposal=proposal, evidence_attachment_ids=[evidence["id"]])
        assert finding["followup_proposal"] == proposal
        assert finding["evidence_attachment_ids"] == [evidence["id"]]
        pending = await call("list_evaluations", ref=ref, status="open")
        assert pending["items"] == [finding]
        check = {"name": "Validation", "outcome": "passed"}
        result = await call("complete_work", ref=ref, result_md="Checked the form.",
                            files=["form.py"], checks=[check], idempotency_key="form-1")
        assert result["item"]["state"] == "done"
        assert result["item"]["open_findings"] == {"count": 1, "refs": [finding["ref"]]}
        assert result["completion"]["checks"][0]["outcome"] == "passed"
        commit = "a" * 40
        rollout = await call("record_delivery", refs=[ref], request_id="release-1", commit=commit,
                             environments=[{"name": "test", "commit": commit, "outcome": "passed",
                                            "restart": check, "health_check": check}])
        history = await call("list_deliveries", ref=ref)
        assert history["rollouts"][0]["id"] == rollout["id"]
        local = await call("record_delivery", refs=[ref], request_id="local-1", commit=commit,
                           environments=[])
        assert local["outcome"] == "skipped" and local["environments"] == []
        assert (await call("list_deliveries", ref=ref))["rollouts"][0]["id"] == local["id"]
        detail = await call("get_item", ref=ref)
        assert detail["state"] == "done"
        assert detail["open_findings"] == result["item"]["open_findings"]
        assert detail["freshness"]["review_recommended"] is False
        brief = await call("resume_project", project="SOS")
        assert brief["next_action"] == {"kind": "review_findings", "ref": ref}
        destination = await call("create_item", project="SOS", title="Delivery follow-up", state="done")
        correction = {"ref": ref, "rollout_id": local["id"], "target_ref": destination["ref"],
                      "request_id": "fix-link"}
        assert await call("correct_delivery_link", **correction) == {"replayed": False}
        assert await call("correct_delivery_link", **correction) == {"replayed": True}
        assert [r["id"] for r in (await call("list_deliveries", ref=ref))["rollouts"]] == [rollout["id"]]
        assert (await call("list_deliveries", ref=destination["ref"]))["rollouts"][0]["id"] == local["id"]

    _run(scenario())


@pytest.mark.parametrize(("combined", "expected_calls"), [(False, 7), (True, 3)])
def test_standard_ticket_workflow_call_count(mcp_env, combined, expected_calls):
    server = mcp_server.build_server()

    async def scenario():
        async def invoke(name, **arguments):
            return (await server.call_tool(name, arguments))[0].text

        item = json.loads(await invoke(
            "create_item", project="SOS", title="Review validation", state="todo",
            plan_md="Check the form.", assignee="person",
        ))
        ref = item["ref"]
        result = "Checked the form."
        files = ["form.py"]
        checks = [{"name": "Validation", "outcome": "passed"}]
        calls = []

        async def call(name, **arguments):
            calls.append(name)
            return json.loads(await invoke(name, ref=ref, **arguments))

        if combined:
            context = await call("get_work_context")
            assert context["context"]["plan"]["plan_md"] == "Check the form."
            assert context["context"]["stop_conditions"] == []
            started = await call("start_work", expected_revision=context["revision"])
            assert started["state"] == "in-progress"
            assert started["content_revision"] == item["content_revision"]
            delta = started["work_context"]
            assert delta["context"]["item"]["state"] == started["state"]
            assert delta["revision"] != context["revision"]
            saved = await call(
                "complete_work", result_md=result, files=files, checks=checks,
                idempotency_key="form", expected_revision=delta["revision"],
            )
            assert saved["item"]["state"] == "done"
            assert saved["item"]["content_revision"] == item["content_revision"]
            assert saved["comment"]["body_md"] == result
            assert saved["completion"]["comment_id"] == saved["comment"]["id"]
            assert saved["completion"]["files"] == files
            assert saved["completion"]["checks"][0]["outcome"] == "passed"
        else:
            calls.append("load_memory")
            await server.call_tool("load_memory", {"project": "SOS", "ticket_ref": ref})
            details = await call("get_item")
            plan = await call("get_plan")
            assert plan["plan_md"] == "Check the form."
            assert details["plan_content_revision"] == plan["content_revision"]
            assert (await call("set_state", state="in-progress"))["state"] == "in-progress"
            evidence = f"{result} Checked form.py. Validation passed."
            await call("comment_item", body_md=evidence)
            await call("set_state", state="done")
            saved = await call("get_item")
            assert saved["state"] == "done"
            assert saved["content_revision"] == item["content_revision"]
            assert saved["comments"][-1]["body_md"] == evidence
        assert len(calls) == expected_calls, calls

    _run(scenario())


def _ctx_with_auth(value, **context):
    """Fake FastMCP-context met een inkomende Authorization-header."""
    request = SimpleNamespace(headers={"authorization": value} if value is not None else {})
    return SimpleNamespace(request_context=SimpleNamespace(request=request), **context)


# --- Key-resolutie (per-request passthrough) -------------------------------


def test_resolve_key_reads_incoming_bearer():
    assert mcp_server._resolve_key(_ctx_with_auth("bEaReR bt_agent_key")) == "bt_agent_key"


@pytest.mark.parametrize("ctx", [
    None,
    SimpleNamespace(request_context=SimpleNamespace(request=None)),
    _ctx_with_auth(None),
    _ctx_with_auth("Basic bt_agent_key"),
    _ctx_with_auth("Bearer "),
])
def test_resolve_key_requires_bearer_even_with_legacy_configuration(ctx, tmp_path, monkeypatch):
    legacy_config = tmp_path / "legacy.json"
    legacy_config.write_text(json.dumps({"api_key": "bt_configured"}))
    monkeypatch.setenv("BETONNING_CONFIG", str(legacy_config))
    monkeypatch.setenv("BETONNING_API_KEY", "bt_service")
    with pytest.raises(RuntimeError, match="Bearer"):
        mcp_server._resolve_key(ctx)


@pytest.mark.parametrize(("public_url", "legacy_url", "expected"), [
    ("http://example.test:9000", "http://legacy.test", "http://example.test:9000"),
    (None, "http://legacy.test", "http://legacy.test"),
    (None, None, "http://127.0.0.1"),
])
def test_client_uses_passed_key_and_server_base_url(public_url, legacy_url, expected, tmp_path, monkeypatch):
    for name, value in (("HEGEMONE_BASE_URL", public_url), ("BETONNING_BASE_URL", legacy_url)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    legacy_config = tmp_path / "legacy.json"
    legacy_config.write_text(json.dumps({"base_url": "http://ignored.test", "api_key": "bt_ignored"}))
    monkeypatch.setenv("BETONNING_CONFIG", str(legacy_config))

    client = mcp_server._client("bt_specific")
    try:
        request = client.build_request("GET", "/api/v1/me")
        assert request.headers["authorization"] == "Bearer bt_specific"
        assert str(request.url) == f"{expected}/api/v1/me"
    finally:
        _run(client.aclose())


# --- Tools -----------------------------------------------------------------


def test_set_and_load_memory_global(mcp_env):
    _run(mcp_server.set_memory("stijl", "Stijl", "wees beknopt"))
    md = _run(mcp_server.load_memory(query="stijl"))
    assert "wees beknopt" in md
    assert mcp_server.outbound("agent_ticket_tracking") in md
    assert "wees beknopt" not in _run(mcp_server.load_memory())
    assert [p["slug"] for p in _run(mcp_server.list_memory_pages())] == ["stijl"]


def test_set_memory_upserts(mcp_env):
    created = _run(mcp_server.set_memory("s", "T", "een"))
    updated = _run(mcp_server.set_memory("s", "T", "twee"))
    assert created["status"] == updated["status"] == "verified"
    assert updated["body_md"] == "twee"


def test_set_memory_stale_readback_does_not_repeat_write(monkeypatch, mcp_env):
    old = {"id": 1, "slug": "guide", "title": "Guide", "body_md": "Old", "revision": "old"}
    writes = []

    def request(req):
        assert req.url.path == "/api/v1/projects/SOS/wiki/guide"
        if req.method == "GET":
            return httpx.Response(200, json=old)
        assert req.method == "PATCH"
        writes.append(req)
        return httpx.Response(200, json={**old, "body_md": "Current", "revision": "new"})

    monkeypatch.setattr(mcp_server, "_client", lambda _: httpx.AsyncClient(
        transport=httpx.MockTransport(request), base_url="http://test"
    ))
    result = _run(mcp_server.set_memory("guide", "Guide", "Current", project="SOS"))
    assert result["status"] == "unverified"
    assert result["reason"] == "readback_mismatch"
    assert len(writes) == 1


def test_set_memory_pending_proposal_is_not_read_as_active(monkeypatch, mcp_env):
    conn = db_module.connect(mcp_env.state.db_path)
    try:
        _, key = users_repo.create(conn, handle="writer", display_name="Writer", kind="agent")
    finally:
        conn.close()
    methods = []

    async def record(request):
        methods.append(request.method)

    monkeypatch.setattr(mcp_server, "_client", lambda key: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_env), base_url="http://test",
        headers={"Authorization": f"Bearer {key}"}, event_hooks={"request": [record]},
    ))
    ctx = _ctx_with_auth(f"Bearer {key}")
    result = _run(mcp_server.set_memory("guide", "Guide", "Proposed knowledge", ctx=ctx))
    assert result["status"] == "pending"
    assert result["proposal_id"]
    assert methods == ["GET", "POST"]


def test_project_memory_merges_global(mcp_env):
    _run(mcp_server.set_memory("g", "Globaal", "voor allen"))
    _run(mcp_server.set_memory("p", "Proj", "alleen SOS", project="SOS"))
    md = _run(mcp_server.load_memory(project="SOS", query="[[global:g]] [[SOS:p]]"))
    assert "voor allen" in md and "alleen SOS" in md
    assert [p["slug"] for p in _run(mcp_server.list_memory_pages(project="SOS"))] == [
        "p"
    ]



def test_load_memory_for_ticket(mcp_env):
    ticket = _run(mcp_server.create_item(project="SOS", title="Cache"))
    _run(mcp_server.set_memory("cache", "Cache", "Knowledge", project="SOS"))
    assert "Knowledge" in _run(mcp_server.load_memory(project="SOS", ticket_ref=ticket["ref"]))
    with pytest.raises(httpx.HTTPStatusError) as error:
        _run(mcp_server.load_memory(project="SOS", ticket_ref="SOS-9999"))
    assert error.value.response.status_code == 404

def test_get_memory_page(mcp_env):
    _run(mcp_server.set_memory("weg", "Weg", "tijdelijk"))
    assert _run(mcp_server.get_memory_page("weg"))["title"] == "Weg"


def test_delete_memory_page_tool_removed(mcp_env):
    """BETON-377: verwijderen van een wiki-pagina is mens-only, geen MCP-tool meer."""
    assert not hasattr(mcp_server, "delete_memory_page")


def test_list_projects_and_search(mcp_env):
    assert [p["key"] for p in _run(mcp_server.list_projects())] == ["SOS"]
    assert isinstance(_run(mcp_server.search_tickets("iets")), list)


# --- Ticket-tools (BETON-45) -----------------------------------------------


def test_create_and_get_item(mcp_env):
    created = _run(mcp_server.create_item("SOS", "Kaart tekenen", "een `omschrijving`"))
    ref = created["ref"]
    assert ref.startswith("SOS-")
    fetched = _run(mcp_server.get_item(ref))
    assert fetched["title"] == "Kaart tekenen"
    assert fetched["comments"] == []
    assert fetched["relations"]["blocks"] == []


@pytest.mark.parametrize(("status", "header", "suffix"), [
    (429, "60", " (Retry-After: 60)"),
    (429, "Wed, 21 Oct 2015 07:28:00 GMT", " (Retry-After: Wed, 21 Oct 2015 07:28:00 GMT)"),
    (429, "Sunday, 06-Nov-94 08:49:37 GMT", " (Retry-After: Sunday, 06-Nov-94 08:49:37 GMT)"),
    (429, "Sun Nov  6 08:49:37 1994", " (Retry-After: Sun Nov  6 08:49:37 1994)"),
    (429, None, ""),
    (429, "-1", ""),
    (429, "tomorrow", ""),
    (403, "60", ""),
])
def test_mcp_error_preserves_valid_retry_after_only_for_429(status, header, suffix):
    async def scenario():
        def handler(request):
            headers = {"Retry-After": header} if header is not None else {}
            return httpx.Response(status, json={"detail": "Synthetic detail"}, headers=headers)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test") as client:
            with pytest.raises(RuntimeError) as error:
                await mcp_server._call(client, "GET", "/api/v1/items/TEST-1")
        assert str(error.value) == f"Betonning API {status}: Synthetic detail{suffix}"

    _run(scenario())


def test_get_item_unknown_ref_raises_clean_error(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.get_item("SOS-999"))
    assert "404" in str(exc.value)


def test_plan_roundtrip_via_update_and_get_plan(mcp_env):
    """BETON-218: het zware model zet een plan via update_item; get_item toont
    has_plan; sinds BETON-430 staat het plan ook inline in get_item."""
    created = _run(mcp_server.create_item("SOS", "Grote klus"))
    ref = created["ref"]
    _run(mcp_server.update_item(ref, plan_md="## Handover\n1. doe A\n2. doe B"))
    fetched = _run(mcp_server.get_item(ref))
    assert fetched["has_plan"] is True
    assert fetched["plan_md"] == "## Handover\n1. doe A\n2. doe B"
    assert fetched["plan_complete"] is True
    assert fetched["plan_content_revision"] == fetched["content_revision"]
    plan = _run(mcp_server.get_plan(ref))
    assert plan["plan_md"].startswith("## Handover")


def test_get_item_exposes_plan_revision_mismatch(mcp_env, monkeypatch):
    created = _run(mcp_server.create_item("SOS", "Plan", plan_md="Current plan"))
    original_call = mcp_server._call

    async def changed_plan(*args, **kwargs):
        result = await original_call(*args, **kwargs)
        if args[2].endswith("/plan"):
            result["content_revision"] += 1
        return result

    monkeypatch.setattr(mcp_server, "_call", changed_plan)
    fetched = _run(mcp_server.get_item(created["ref"]))
    assert fetched["plan_complete"] is True
    assert fetched["plan_content_revision"] != fetched["content_revision"]


def test_create_item_with_plan_md(mcp_env):
    """BETON-430: plan_md direct bij create_item, zonder tweede update_item."""
    created = _run(mcp_server.create_item("SOS", "Klus", plan_md="## Plan\n1. A"))
    assert created["has_plan"] is True
    plan = _run(mcp_server.get_plan(created["ref"]))
    assert plan["plan_md"] == "## Plan\n1. A"


def test_get_item_without_plan_has_no_plan_md(mcp_env):
    created = _run(mcp_server.create_item("SOS", "Kaal"))
    fetched = _run(mcp_server.get_item(created["ref"]))
    assert fetched["has_plan"] is False
    assert "plan_md" not in fetched


def test_get_item_truncates_long_plan_with_marker(mcp_env):
    limit = mcp_server.PLAN_INLINE_MAX
    long_plan = "x" * (limit + 500)
    created = _run(mcp_server.create_item("SOS", "Lang", plan_md=long_plan))
    ref = created["ref"]
    fetched = _run(mcp_server.get_item(ref))
    assert fetched["plan_complete"] is False
    assert fetched["plan_md"].startswith("x" * limit)
    assert fetched["plan_md"].count("x") == limit
    assert f'get_plan("{ref}")' in fetched["plan_md"]
    # get_plan geeft nog steeds alles
    assert _run(mcp_server.get_plan(ref))["plan_md"] == long_plan


def test_get_item_plan_at_limit_is_not_truncated(mcp_env):
    limit = mcp_server.PLAN_INLINE_MAX
    created = _run(mcp_server.create_item("SOS", "Precies", plan_md="y" * limit))
    fetched = _run(mcp_server.get_item(created["ref"]))
    assert fetched["plan_md"] == "y" * limit


@pytest.fixture
def agent_env(tmp_path, monkeypatch):
    """Als mcp_env, maar met een agent-user ('claude') als aanroeper en een
    mens ('person') ernaast; as_human()/as_agent() wisselt de aanroeper."""
    db_path = str(tmp_path / "mcp_agent.db")
    db_module.init_db(db_path).close()
    conn = db_module.connect(db_path)
    _, human_key = users_repo.create(
        conn, handle="person", display_name="Person", kind="human"
    )
    _, agent_key = users_repo.create(
        conn, handle="claude", display_name="Claude", kind="agent"
    )
    projects_repo.create(conn, key="SOS", name="SOS")
    conn.close()
    app = create_app(db_path, enable_dispatcher=False)
    current = {"key": agent_key}
    _direct_mcp_auth(monkeypatch, lambda: current["key"])
    monkeypatch.setattr(
        mcp_server,
        "_client",
        lambda key: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {key}"},
        ),
    )
    app.state.as_human = lambda: current.update(key=human_key)
    app.state.as_agent = lambda: current.update(key=agent_key)
    return app


def test_create_item_agent_without_plan_gets_next_step(agent_env):
    """BETON-430: een agent die zonder plan_md aanmaakt krijgt een herinnering."""
    item = _run(mcp_server.create_item("SOS", "Zonder plan"))
    assert 'update_item("SOS-1", plan_md=' in item["next_step"]
    assert "change_reason" in item["next_step"]


def test_create_item_agent_with_plan_gets_no_next_step(agent_env):
    item = _run(mcp_server.create_item("SOS", "Met plan", plan_md="## Plan", labels=["standaard"]))
    assert "next_step" not in item


def test_create_item_human_without_plan_gets_no_next_step(agent_env):
    agent_env.state.as_human()
    item = _run(mcp_server.create_item("SOS", "Mens zonder plan"))
    assert "next_step" not in item


def test_first_comment_on_own_planless_ticket_warns_agent(agent_env):
    ref = _run(mcp_server.create_item("SOS", "Eigen"))["ref"]
    first = _run(mcp_server.comment_item(ref, "eerste"))
    assert "plan_md" in first["warning"]
    assert "expected_content_revision" in first["warning"]
    second = _run(mcp_server.comment_item(ref, "tweede"))
    assert "warning" not in second


def test_agent_revision_after_comment(agent_env):
    ref = _run(mcp_server.create_item("SOS", "Task", plan_md="Original"))["ref"]
    _run(mcp_server.comment_item(ref, "Reviewed"))
    version = _run(mcp_server.get_item(ref))["content_revision"]
    _run(mcp_server.update_item(
        ref, plan_md="Corrected", expected_content_revision=version,
        change_reason="Correct a typo",
    ))
    latest = _run(mcp_server.list_item_revisions(ref))["revisions"][0]
    assert latest["changes"]["plan_md"] == {"from": "Original", "to": "Corrected"}
    assert latest["reason"] == "Correct a typo"


def test_first_comment_with_plan_does_not_warn(agent_env):
    ref = _run(mcp_server.create_item("SOS", "Met plan", plan_md="## P"))["ref"]
    assert "warning" not in _run(mcp_server.comment_item(ref, "eerste"))


def test_first_comment_by_human_does_not_warn(agent_env):
    ref = _run(mcp_server.create_item("SOS", "Eigen"))["ref"]
    agent_env.state.as_human()
    assert "warning" not in _run(mcp_server.comment_item(ref, "mens reageert"))


def test_first_comment_on_ticket_of_someone_else_does_not_warn(agent_env):
    agent_env.state.as_human()
    ref = _run(mcp_server.create_item("SOS", "Van person"))["ref"]
    agent_env.state.as_agent()
    assert "warning" not in _run(mcp_server.comment_item(ref, "agent reageert"))


def test_list_items_filters_by_state(mcp_env):
    _run(mcp_server.create_item("SOS", "todo-taak", state="todo"))
    _run(mcp_server.create_item("SOS", "bezig-taak", state="in-progress"))
    todos = _run(mcp_server.list_items("SOS", state="todo"))
    assert [i["title"] for i in todos] == ["todo-taak"]


def test_list_items_pagination_and_archive_match_rest(mcp_env, monkeypatch):
    from betonning.repo import items as items_repo

    conn = db_module.connect(mcp_env.state.db_path)
    project_id = projects_repo.get_by_key(conn, 'SOS')['id']
    for n in range(507):
        item = items_repo.create(conn, project_id=project_id, title=f'Task {n}')
        if n < 3:
            items_repo.archive(conn, item['id'])
    projects_repo.create(conn, key='OTHER', name='Other')
    conn.commit()
    conn.close()
    server = mcp_server.build_server()

    async def scenario():
        transport = httpx.ASGITransport(app=mcp_env)
        async with httpx.AsyncClient(transport=transport, base_url='http://test',
                                     headers={'Authorization': f'Bearer {mcp_env.state.mcp_test_key}'}) as client:
            created = await client.post('/api/v1/users', json={'handle': 'scoped', 'display_name': 'Scoped'})
            assert created.status_code == 201
            scoped_key = created.json()['api_key']
            assert (await client.patch('/api/v1/users/scoped', json={'api_key_projects': ['SOS']})).status_code == 200
            rest = await client.get('/api/v1/projects/SOS/items')
            assert rest.status_code == 200
            assert len(rest.json()) == 504
            monkeypatch.setattr(mcp_server, '_resolve_key', lambda ctx=None: scoped_key)

            async def call(**kwargs):
                result = await server.call_tool('list_items', {'project': 'SOS', **kwargs})
                return result[1]['result']

            legacy = await call()
            assert legacy == rest.json()
            assert len(await call(state='backlog', limit=10)) == 10
            for include_archived, expected in [(False, 504), (True, 507)]:
                pages = []
                while True:
                    page = await call(limit=200, offset=len(pages), archived=include_archived)
                    pages.extend(page)
                    if len(page) < 200:
                        break
                rest_all = await client.get('/api/v1/projects/SOS/items', params={'archived': str(include_archived).lower()})
                refs = [row['ref'] for row in pages]
                assert len(refs) == len(set(refs)) == expected
                assert refs == [row['ref'] for row in rest_all.json()]
            assert (await client.get('/api/v1/projects/SOS/items', params={'limit': 501})).status_code == 422
            with pytest.raises(RuntimeError, match='422'):
                await mcp_server.list_items('SOS', limit=501)
            with pytest.raises(RuntimeError, match='422'):
                await mcp_server.list_items('SOS', limit=10, offset=-1)
            with pytest.raises(RuntimeError, match='403'):
                await mcp_server.list_items('OTHER', limit=10, offset=0, archived=True)

    _run(scenario())


def test_list_items_unknown_project_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.list_items("NOPE"))
    assert "404" in str(exc.value)


def test_create_item_unknown_state_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.create_item("SOS", "x", state="onbekend"))
    assert "400" in str(exc.value)


def test_create_item_with_milestone_labels_and_due_date(mcp_env):
    # Milestone en labels moeten al bij het aanmaken bestaan (BETON-176).
    _run(mcp_server.create_milestone("SOS", "v1.0"))
    _run(mcp_server.create_label("SOS", "bug", color="#e74c3c"))
    created = _run(
        mcp_server.create_item(
            "SOS",
            "met velden",
            milestone="v1.0",
            due_date="2026-08-01",
            labels=["bug"],
        )
    )
    assert created["milestone"] == "v1.0"
    assert created["due_date"] == "2026-08-01"
    assert created["labels"] == ["bug"]


def test_update_item_changes_fields(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "oud", "beschrijving"))["ref"]
    updated = _run(mcp_server.update_item(ref, title="nieuw", priority="high"))
    assert updated["title"] == "nieuw"
    assert updated["priority"] == "high"


def test_update_item_sets_deferred_until_and_due_date(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "uitstellen"))["ref"]
    updated = _run(
        mcp_server.update_item(ref, deferred_until="2026-08-01", due_date="2026-08-15")
    )
    assert updated["deferred_until"].startswith("2026-08-01")
    assert updated["due_date"] == "2026-08-15"
    assert updated["state"] == "deferred"


def test_get_attachment_returns_image(mcp_env):
    """BETON-202: de get_attachment-tool haalt de afgeschermde serve-route op met
    de agent-Bearer en geeft de afbeelding als MCP-Image terug."""
    key = mcp_env.state.mcp_test_key
    auth = {"Authorization": f"Bearer {key}"}
    tc = TestClient(mcp_env)
    tc.post(
        "/api/v1/projects/SOS/items", json={"title": "Met screenshot"}, headers=auth
    )
    png = b"\x89PNG\r\n\x1a\n fake-screenshot"
    up = tc.post(
        "/api/v1/items/SOS-1/attachments",
        files={"file": ("shot.png", png, "image/png")},
        headers=auth,
    )
    sha = up.json()["sha256"]

    img = _run(mcp_server.get_attachment(sha))
    assert img.data == png
    assert img._format == "png"


def test_get_attachment_returns_text_for_a_log(mcp_env):
    """BETON-374: een tekst-attachment komt als tekst terug, niet als `Image`.

    De oude tak maakte er `Image(format="plain")` van met tekstbytes erin.
    """
    key = mcp_env.state.mcp_test_key
    auth = {"Authorization": f"Bearer {key}"}
    tc = TestClient(mcp_env)
    tc.post("/api/v1/projects/SOS/items", json={"title": "Met log"}, headers=auth)
    log = b"2026-09-02 12:00 INFO alles goed\n"
    up = tc.post(
        "/api/v1/items/SOS-1/attachments",
        files={"file": ("server.log", log, "application/octet-stream")},
        headers=auth,
    )
    out = _run(mcp_server.get_attachment(up.json()["sha256"]))
    assert isinstance(out, str)
    assert out == log.decode()


def test_get_attachment_truncates_long_text(mcp_env, monkeypatch):
    """Een logbestand mag 5 MB zijn; dat hoort niet ongevraagd in de context."""
    monkeypatch.setattr(mcp_server, "ATTACHMENT_TEXT_LIMIT", 10)
    key = mcp_env.state.mcp_test_key
    auth = {"Authorization": f"Bearer {key}"}
    tc = TestClient(mcp_env)
    tc.post("/api/v1/projects/SOS/items", json={"title": "Lang log"}, headers=auth)
    up = tc.post(
        "/api/v1/items/SOS-1/attachments",
        files={"file": ("groot.log", b"x" * 50, "text/plain")},
        headers=auth,
    )
    out = _run(mcp_server.get_attachment(up.json()["sha256"]))
    assert out.startswith("x" * 10)
    assert "afgekapt: nog 40 tekens" in out


def test_get_attachment_pdf_points_at_the_rest_api(mcp_env):
    """Een PDF is hier niet te lezen — zeg dat, in plaats van een kapotte Image."""
    key = mcp_env.state.mcp_test_key
    auth = {"Authorization": f"Bearer {key}"}
    tc = TestClient(mcp_env)
    tc.post("/api/v1/projects/SOS/items", json={"title": "Met pdf"}, headers=auth)
    up = tc.post(
        "/api/v1/items/SOS-1/attachments",
        files={"file": ("rapport.pdf", b"%PDF-1.7\nx\n", "application/pdf")},
        headers=auth,
    )
    out = _run(mcp_server.get_attachment(up.json()["sha256"]))
    assert isinstance(out, str)
    assert "application/pdf" in out
    assert "/api/v1/attachments/" in out


def test_update_item_unknown_ref_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.update_item("SOS-999", title="x"))
    assert "404" in str(exc.value)


def test_set_state_sets_state(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak", state="todo"))["ref"]
    moved = _run(mcp_server.set_state(ref, "in-progress"))
    assert moved["state"] == "in-progress"


def test_set_state_unknown_state_raises(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.set_state(ref, "onbekend"))
    assert "400" in str(exc.value)


def test_move_item_is_deprecated_alias_for_set_state(mcp_env):
    # BETON-183: move_item blijft bestaan (Hermes-agents gebruiken 'm al) en doet
    # exact hetzelfde als set_state.
    ref = _run(mcp_server.create_item("SOS", "taak", state="todo"))["ref"]
    moved = _run(mcp_server.move_item(ref, "in-progress"))
    assert moved["state"] == "in-progress"


def test_move_item_unknown_state_raises(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.move_item(ref, "onbekend"))
    assert "400" in str(exc.value)


def test_transfer_item_moves_to_other_project(mcp_env):
    # BETON-183/244: transfer_item wrapt REST POST /items/{ref}/move
    # (projectverplaatsing), in tegenstelling tot set_state (kolomwissel binnen
    # hetzelfde project). De move is in-place: het item behoudt zijn id en de
    # oude ref bestaat daarna niet meer.
    conn = db_module.connect(mcp_env.state.db_path)
    projects_repo.create(conn, key="BAR", name="Bar")
    conn.close()

    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    original_id = _run(mcp_server.get_item(ref))["id"]
    transferred = _run(mcp_server.transfer_item(ref, "BAR"))
    assert transferred["ref"].startswith("BAR-")
    assert transferred["id"] == original_id  # zelfde item, alleen de ref wijzigt

    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.get_item(ref))
    assert "404" in str(exc.value)


def test_comment_item_appears_in_get(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    _run(mcp_server.comment_item(ref, "klaar, tests groen"))
    fetched = _run(mcp_server.get_item(ref))
    assert [c["body_md"] for c in fetched["comments"]] == ["klaar, tests groen"]


def test_comment_item_unknown_ref_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.comment_item("SOS-999", "hoi"))
    assert "404" in str(exc.value)


def test_relate_items_creates_relation(mcp_env):
    a = _run(mcp_server.create_item("SOS", "eerst"))["ref"]
    b = _run(mcp_server.create_item("SOS", "daarna"))["ref"]
    _run(mcp_server.relate_items(a, "blocks", b))
    fetched = _run(mcp_server.get_item(a))
    assert fetched["relations"]["blocks"] == [b]


def test_relate_items_unknown_target_raises(mcp_env):
    a = _run(mcp_server.create_item("SOS", "eerst"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.relate_items(a, "blocks", "SOS-999"))
    assert "404" in str(exc.value)


# --- P1-ticket-tools (BETON-146: archive/unrelate/comments/activity) -------


def test_archive_item_soft_only(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "wegwezen"))["ref"]
    # Soft-archive: 204 No Content, archived_at wordt gezet (GET geeft het item
    # nog steeds terug, maar met archived_at ingevuld). Geen hard-delete meer via
    # deze tool (BETON-377): dat kan alleen een mens, via de UI.
    result = _run(mcp_server.archive_item(ref))
    assert result is None  # 204 = geen body
    fetched = _run(mcp_server.get_item(ref))
    assert fetched["archived_at"] is not None


def test_archive_item_no_longer_accepts_hard(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "wegwezen"))["ref"]
    with pytest.raises(TypeError):
        _run(mcp_server.archive_item(ref, hard=True))


def test_unrelate_items_removes_relation(mcp_env):
    a = _run(mcp_server.create_item("SOS", "eerst"))["ref"]
    b = _run(mcp_server.create_item("SOS", "daarna"))["ref"]
    _run(mcp_server.relate_items(a, "relates_to", b))
    assert _run(mcp_server.get_item(a))["relations"]["relates_to"] == [b]
    _run(mcp_server.unrelate_items(a, "relates_to", b))
    assert _run(mcp_server.get_item(a))["relations"]["relates_to"] == []


def test_unrelate_items_unknown_relation_raises(mcp_env):
    a = _run(mcp_server.create_item("SOS", "eerst"))["ref"]
    b = _run(mcp_server.create_item("SOS", "daarna"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.unrelate_items(a, "relates_to", b))
    assert "404" in str(exc.value)


def test_edit_comment_updates_body(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    _run(mcp_server.comment_item(ref, "origineel"))
    # API geeft comment-id in de activity, maar niet direct in de response.
    # Haal het id via get_item.
    comments = _run(mcp_server.get_item(ref))["comments"]
    cid = comments[0]["id"]
    _run(mcp_server.edit_comment(ref, cid, "bewerkt"))
    fetched = _run(mcp_server.get_item(ref))
    assert [c["body_md"] for c in fetched["comments"]] == ["bewerkt"]


def test_delete_comment_removes_it(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    _run(mcp_server.comment_item(ref, "weg"))
    cid = _run(mcp_server.get_item(ref))["comments"][0]["id"]
    _run(mcp_server.delete_comment(ref, cid))
    assert _run(mcp_server.get_item(ref))["comments"] == []


def test_list_item_activity_shows_events(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    activity = _run(mcp_server.list_item_activity(ref))
    # Minimaal het item.created-event.
    assert any(e["type"] == "item.created" for e in activity)


def test_list_item_activity_unknown_ref_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.list_item_activity("SOS-999"))
    assert "404" in str(exc.value)


def test_list_project_activity_shows_events(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "taak"))["ref"]
    activity = _run(mcp_server.list_project_activity("SOS"))
    assert [e["type"] for e in activity] == ["item.created"]
    assert activity[0]["ref"] == ref


def test_list_project_activity_since_id_filters(mcp_env):
    _run(mcp_server.create_item("SOS", "eerste"))
    first_id = _run(mcp_server.list_project_activity("SOS"))[0]["id"]
    ref2 = _run(mcp_server.create_item("SOS", "tweede"))["ref"]

    activity = _run(mcp_server.list_project_activity("SOS", since_id=first_id))
    assert [e["ref"] for e in activity] == [ref2]


def test_list_project_activity_unknown_project_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.list_project_activity("NOPE"))
    assert "404" in str(exc.value)


# --- P1-config-tools (BETON-146: milestones + states) ---------------------


def test_list_milestones_empty_then_created(mcp_env):
    assert _run(mcp_server.list_milestones("SOS")) == []
    _run(mcp_server.create_milestone("SOS", "v1.0"))
    ms = _run(mcp_server.list_milestones("SOS"))
    assert [m["name"] for m in ms] == ["v1.0"]


def test_create_milestone_with_due_date(mcp_env):
    ms = _run(mcp_server.create_milestone("SOS", "v2.0", due_date="2026-12-01"))
    assert ms["name"] == "v2.0"
    assert ms["due_date"] is not None


def test_update_milestone_completes_it(mcp_env):
    _run(mcp_server.create_milestone("SOS", "v1.0"))
    updated = _run(mcp_server.update_milestone("SOS", "v1.0", status="completed"))
    assert updated["status"] == "completed"


def test_list_states_shows_default_kanban(mcp_env):
    states = _run(mcp_server.list_states("SOS"))
    [s["name"] for s in states]
    # De default-states komen uit de migratie/create-app; minimaal backlog.
    assert len(states) > 0
    assert any(
        s["group"] in ("backlog", "unstarted", "started", "completed", "cancelled")
        for s in states
    )


def test_create_state_adds_column(mcp_env):
    created = _run(
        mcp_server.create_state("SOS", "qa", group="started", blocks_work=True)
    )
    assert created["name"] == "qa"
    assert created["group"] == "started"
    assert created["blocks_work"] is True
    states = _run(mcp_server.list_states("SOS"))
    assert "qa" in [s["name"] for s in states]


def test_update_state_changes_work_policy(mcp_env):
    updated = _run(mcp_server.update_state("SOS", "backlog", blocks_work=False))
    assert updated["blocks_work"] is False


def test_create_state_invalid_group_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.create_state("SOS", "x", group="onbekend"))
    # FastAPI-validation → 422 of 400 afhankelijk van de schema-check.
    assert ("422" in str(exc.value)) or ("400" in str(exc.value))


def test_delete_state(mcp_env):
    _run(mcp_server.create_state("SOS", "qa", group="started"))
    assert _run(mcp_server.delete_state("SOS", "qa")) == "Verwijderd: SOS/qa"
    states = _run(mcp_server.list_states("SOS"))
    assert "qa" not in [s["name"] for s in states]


def test_delete_state_unknown_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.delete_state("SOS", "bestaatniet"))
    assert "404" in str(exc.value)


# --- P2-config-tools (BETON-147: project-CRUD + labels + triage) -----------


def test_create_project_and_archive_restore(mcp_env):
    created = _run(mcp_server.create_project("SUB", "Sub-project", "een omschrijving"))
    assert created["key"] == "SUB"
    assert created["name"] == "Sub-project"
    assert created["description"] == "een omschrijving"
    # Standaard staat het project in de lijst.
    assert "SUB" in [p["key"] for p in _run(mcp_server.list_projects())]
    # Soft-archive: verdwijnt uit de default-lijst.
    assert _run(mcp_server.archive_project("SUB")) == "Gearchiveerd: SUB"
    default = [p["key"] for p in _run(mcp_server.list_projects())]
    assert "SUB" not in default
    # Restore: terug in de lijst.
    restored = _run(mcp_server.restore_project("SUB"))
    assert restored["key"] == "SUB"
    assert "SUB" in [p["key"] for p in _run(mcp_server.list_projects())]


def test_create_project_duplicate_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.create_project("SOS", "al bestaand"))
    assert "409" in str(exc.value)


def test_update_project_changes_fields(mcp_env):
    updated = _run(mcp_server.update_project("SOS", name="SOS-hernoemd"))
    assert updated["name"] == "SOS-hernoemd"


def test_archive_project_unknown_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.archive_project("NOPE"))
    assert "404" in str(exc.value)


def test_list_create_delete_label(mcp_env):
    assert {label_entry["name"] for label_entry in _run(mcp_server.list_labels("SOS"))} == {"routine", "standaard", "complex", "zeer-complex"}
    created = _run(mcp_server.create_label("SOS", "bug", color="#e74c3c"))
    assert created["name"] == "bug"
    assert created["color"] == "#e74c3c"
    labels = _run(mcp_server.list_labels("SOS"))
    assert [label_entry["name"] for label_entry in labels] == ["bug", "complex", "routine", "standaard", "zeer-complex"]
    assert _run(mcp_server.delete_label("SOS", "bug")) == "Verwijderd: SOS/bug"
    assert {label_entry["name"] for label_entry in _run(mcp_server.list_labels("SOS"))} == {"routine", "standaard", "complex", "zeer-complex"}


def test_delete_label_with_slash(mcp_env):
    """BETON-449: een `/` in de labelnaam moet verwijderbaar zijn."""
    for name in ("Kind/Bug", "Stream Deck/XL"):
        _run(mcp_server.create_label("SOS", name))
        assert _run(mcp_server.delete_label("SOS", name)) == f"Verwijderd: SOS/{name}"
    assert {label_entry["name"] for label_entry in _run(mcp_server.list_labels("SOS"))} == {"routine", "standaard", "complex", "zeer-complex"}


def test_create_label_duplicate_raises(mcp_env):
    _run(mcp_server.create_label("SOS", "dup"))
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.create_label("SOS", "dup"))
    assert "409" in str(exc.value)


def test_delete_label_unknown_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.delete_label("SOS", "bestaatniet"))
    assert "404" in str(exc.value)


def test_set_triage_enabled(mcp_env):
    project = _run(mcp_server.set_triage_enabled("SOS", True))
    assert project["triage_enabled"] is True
    off = _run(mcp_server.set_triage_enabled("SOS", False))
    assert off["triage_enabled"] is False


def test_backfill_triage_without_optin_raises(mcp_env):
    # SOS heeft triage uit (default in de test-fixture) → 400.
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.backfill_triage("SOS"))
    assert "400" in str(exc.value)


# --- P3-session-tools (BETON-150: my-issues + inbox) -----------------------


def test_get_my_issues_assigned_to_me(mcp_env):
    # De fixture-user heet 'person'. Wijs een item aan hem toe.
    _run(mcp_server.create_item("SOS", "mijn taak", state="todo", assignee="person"))
    issues = _run(mcp_server.get_my_issues())
    titles = [i["title"] for i in issues]
    assert "mijn taak" in titles


def test_get_my_issues_excludes_unassigned(mcp_env):
    # Item zonder assignee → niet in my-issues.
    _run(mcp_server.create_item("SOS", "zonder eigenaar", state="todo"))
    issues = _run(mcp_server.get_my_issues())
    assert "zonder eigenaar" not in [i["title"] for i in issues]


def test_get_inbox_returns_expected_shape(mcp_env):
    # De inbox-wrapper retourneert de volledige structuur die de API levert.
    # De reason-logica zelf (mention/assigned/comment) staat in tests/test_inbox.py;
    # hier toetsen we alleen dat de MCP-tool de API correct doorgeeft.
    inbox = _run(mcp_server.get_inbox())
    assert set(inbox.keys()) >= {"items", "unread_count", "last_seen_event_id"}
    assert isinstance(inbox["items"], list)
    assert isinstance(inbox["unread_count"], int)
    # Verse inbox (geen events die 'person' raken) → leeg en 0 ongelezen.
    assert inbox["items"] == []
    assert inbox["unread_count"] == 0


def test_get_inbox_passes_limit(mcp_env):
    # limit wordt als query-param doorgegeven; structuur blijft intact.
    inbox = _run(mcp_server.get_inbox(limit=5))
    assert "items" in inbox
    assert len(inbox["items"]) <= 5


def test_server_registers_all_tools(mcp_env):
    server = mcp_server.build_server()
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"load_memory", "set_memory", "list_memory_pages", "search_tickets"} <= names
    assert {
        "list_items",
        "get_item",
        "create_item",
        "update_item",
        "set_state",
        "move_item",
        "transfer_item",
        "comment_item",
        "relate_items",
    } <= names
    # P1-batch (BETON-146): kern-tools voor agents
    assert {
        "archive_item",
        "unrelate_items",
        "edit_comment",
        "delete_comment",
        "list_item_activity",
        "list_project_activity",
        "list_milestones",
        "create_milestone",
        "update_milestone",
        "list_states",
        "create_state",
        "update_state",
        "delete_state",
    } <= names
    # BETON-202: afbeelding-attachment ophalen (screenshots)
    assert "get_attachment" in names
    # P2-batch (BETON-147): project-CRUD + labels + triage-toggle
    assert {
        "create_project",
        "update_project",
        "archive_project",
        "restore_project",
        "list_labels",
        "create_label",
        "delete_label",
        "set_triage_enabled",
        "backfill_triage",
    } <= names
    # P3-batch (BETON-150): session-start (my-issues + inbox)
    assert {"get_my_issues", "get_inbox"} <= names
    # Vraagmodule (BETON-219)
    assert {"ask_question", "get_open_questions", "withdraw_question"} <= names
    # BETON-466
    assert {
        "mute_item",
        "unmute_item",
        "add_label",
        "remove_label",
        "list_users",
        "upload_attachment",
        "create_items",
    } <= names


# --- Vraagmodule (BETON-219) ----------------------------------------------


def test_ask_question_with_options(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Kleuren"))["ref"]
    q = _run(mcp_server.ask_question(
        ref, "Rood of blauw?", options=["rood", "blauw"], recommended_answer="rood"
    ))
    assert q["kind"] == "question"
    assert q["question_options"] == ["rood", "blauw"]
    fetched = _run(mcp_server.get_item(ref))
    assert fetched["comments"][0]["kind"] == "question"
    assert fetched["comments"][0]["recommended_answer"] == "rood"


def test_ask_free_text_question(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Open vraag"))["ref"]
    q = _run(mcp_server.ask_question(ref, "Wat denk je?", recommended_answer="Doorgaan"))
    assert q["recommended_answer"] == "Doorgaan"
    assert q["kind"] == "question"
    assert q["question_options"] is None


def test_ask_question_requires_explicit_recommendation_choice(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Vraagitem"))["ref"]
    server = mcp_server.build_server()
    tool = next(tool for tool in _run(server.list_tools()) if tool.name == "ask_question")
    assert "recommended_answer" in tool.inputSchema["required"]

    _run(server.call_tool("ask_question", {
        "ref": ref, "question_md": "Rood of blauw?", "recommended_answer": None,
    }))
    question, = _run(mcp_server.get_item(ref))["comments"]
    assert question["recommended_answer"] is None


def test_withdraw_question(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Vraagitem"))["ref"]
    q = _run(mcp_server.ask_question(ref, "Rood of blauw?", recommended_answer=None))
    out = _run(mcp_server.withdraw_question(q["id"], "antwoord kwam in de chat"))
    assert out["withdrawn_reason"] == "antwoord kwam in de chat"
    assert _run(mcp_server.get_open_questions()) == []
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.withdraw_question(q["id"], "nogmaals"))
    assert "409" in str(exc.value)


def test_get_open_questions_returns_directed(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Vraagitem"))["ref"]
    _run(mcp_server.ask_question(ref, "Rood of blauw?", recommended_answer=None))
    # person is de maker → ziet de open vraag.
    open_qs = _run(mcp_server.get_open_questions())
    assert len(open_qs) == 1
    assert open_qs[0]["item"]["ref"] == ref
    assert open_qs[0]["kind"] == "question"


def test_ask_question_bad_options_raises(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "x"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.ask_question(ref, "?", recommended_answer=None, options=["a", "a"]))
    assert "422" in str(exc.value)


def test_server_advertises_conventions_via_instructions():
    """De agent krijgt bij de MCP-handshake instructies mee (BETON-36/33): laad je
    geheugen + de kernconventies (in-progress bij oppakken, witregels)."""
    server = mcp_server.build_server()
    instr = server.instructions or ""
    assert "load_memory" in instr
    assert "in-progress" in instr
    assert "witregel" in instr
    assert "get_skill" in instr and "hegemone-start-here" in instr
    assert len(instr) <= 2000
    assert "KOLOMBEHEER" in instr
    assert "plan_content_revision" in instr and "plan_complete" in instr
    assert mcp_server.outbound("agent_ticket_tracking", language="nl") in instr
    assert "statusopschoning" in instr
    assert "blocked_by" in instr


def test_server_instructions_advertise_plan_field(monkeypatch):
    """BETON-388: het plan/handover-veld (BETON-218) wordt actief geadverteerd —
    zowel de instructie om er zelf een te zetten bij het aanmaken van een ticket,
    als de instructie om 'm op te halen vóór je aan een ticket begint."""
    server = mcp_server.build_server()
    instr = server.instructions or ""
    assert "plan_md" in instr
    assert "get_plan" in instr
    assert "has_plan" in instr


def test_create_item_docstring_advertises_plan_field():
    """BETON-388/430: create_item heeft een plan_md-parameter en de docstring
    zegt dat de agent die meteen moet vullen."""
    doc = mcp_server.create_item.__doc__ or ""
    assert "plan_md" in doc
    assert "plan_md" in mcp_server.create_item.__code__.co_varnames


def test_get_item_docstring_advertises_inline_plan():
    """BETON-430: get_item meldt dat het plan inline zit en wijst voor een
    afgekapt plan naar get_plan."""
    doc = mcp_server.get_item.__doc__ or ""
    assert "has_plan" in doc
    assert "plan_md" in doc
    assert "get_plan" in doc


def test_list_items_docstring_advertises_has_plan():
    """BETON-388: list_items (de eerste blik op een project) moet de agent al
    op has_plan wijzen, vóórdat hij een ticket oppakt."""
    doc = mcp_server.list_items.__doc__ or ""
    assert "has_plan" in doc
    assert "get_plan" in doc


def test_update_item_docstring_advertises_plan_field():
    """update_item is waar plan_md daadwerkelijk gezet wordt — de docstring moet
    het planveld en de revisiecontrole uitleggen."""
    doc = mcp_server.update_item.__doc__ or ""
    assert "plan_md" in doc
    assert "get_plan" in doc


def test_mcp_mounted_in_app(tmp_path):
    # De MCP wordt in de Betonning-app gemount op /mcp/ (BETON-24). Eén lifespan-run
    # → session-manager draait; het endpoint bestaat (GET → geen 404).
    db_path = str(tmp_path / "mount.db")
    db_module.init_db(db_path).close()
    app = create_app(db_path, enable_dispatcher=False, enable_mcp=True)
    with TestClient(app) as c:
        assert c.get("/mcp/").status_code != 404  # gemount


# --- Bearer-poort op de mount (BETON-381) ----------------------------------


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def mounted(tmp_path):
    """App met een echte MCP-mount + één geldige key."""
    db_path = str(tmp_path / "gate.db")
    db_module.init_db(db_path).close()
    conn = db_module.connect(db_path)
    _, key = users_repo.create(
        conn, handle="claude", display_name="Claude", kind="agent", agent_type="coding"
    )
    conn.close()
    app = create_app(db_path, enable_dispatcher=False, enable_mcp=True)
    return app, key


def test_mcp_initialize_without_bearer_is_401(mounted):
    app, _ = mounted
    with TestClient(app) as c:
        r = c.post("/mcp/", json=INITIALIZE, headers=MCP_HEADERS)
        assert r.status_code == 401
        assert r.json()["detail"] == "Ontbrekende API-key"


def test_mcp_initialize_with_unknown_key_is_401(mounted):
    app, _ = mounted
    with TestClient(app) as c:
        r = c.post(
            "/mcp/",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": "Bearer bt_bestaat_niet"},
        )
        assert r.status_code == 401
        assert r.json()["detail"] == "Ongeldige API-key"


def test_mcp_get_without_bearer_is_401(mounted):
    """Ook de SSE-kant van het transport zit achter de poort."""
    app, _ = mounted
    with TestClient(app) as c:
        assert c.get("/mcp/").status_code == 401


def test_mcp_initialize_with_valid_key_passes_the_gate(mounted):
    app, key = mounted
    with TestClient(app) as c:
        r = c.post(
            "/mcp/",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {key}"},
        )
        # De poort laat door; wat de MCP-laag er verder van vindt is niet wat
        # deze test bewaakt.
        assert r.status_code != 401
        assert r.status_code == 200
        assert r.headers.get("mcp-session-id")


# --- Guardrails (BETON-420) ------------------------------------------------


def test_get_item_docstring_advertises_guardrails():
    """Een guardrail is bindend; de agent moet 'm herkennen in de respons."""
    doc = mcp_server.get_item.__doc__ or ""
    assert "guardrail_md" in doc
    assert "applicable_guardrails" in doc
    assert "bindend" in doc.lower()


def test_load_memory_docstring_advertises_guardrails():
    doc = mcp_server.load_memory.__doc__ or ""
    assert "guardrail" in doc.lower()
    assert "bindend" in doc.lower()


def test_propose_guardrail_tool_is_registered_with_the_threshold(mcp_env):
    server = mcp_server.build_server()
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert "propose_guardrail" in names

    doc = mcp_server.propose_guardrail.__doc__ or ""
    assert "regressietest" in doc
    assert "drempel" in doc.lower()
    # BETON-422: het is een CONCEPT, en de tool kan ook een opheffing voorstellen.
    assert "CONCEPT" in doc
    assert "kind=\"lift\"" in doc
    # Goedkeuren en opheffen zijn mens-only: daar is bewust géén tool voor.
    assert {"set_guardrail", "lift_guardrail", "approve_guardrail"} & names == set()


def test_propose_guardrail_places_a_concept(mcp_env):
    """BETON-422: geen vraag-comment meer; het concept staat op het ticket en
    bindt niets."""
    ref = _run(mcp_server.create_item("SOS", "Prompt-ding"))["ref"]
    item = _run(mcp_server.propose_guardrail(ref, "Houd prompts voor model X kort."))
    assert item["guardrail_proposal"]["kind"] == "set"
    assert item["guardrail_proposal"]["guardrail_md"] == "Houd prompts voor model X kort."
    assert item["has_guardrail"] is False
    fresh = _run(mcp_server.get_item(ref))
    assert fresh["guardrail_md"] is None
    assert fresh["comments"] == []


def test_long_agent_comment_requires_summary_and_folded_details(agent_env):
    ref = _run(mcp_server.create_item("SOS", "Report", plan_md="Review"))["ref"]
    wall = "x" * 801
    with pytest.raises(RuntimeError, match="422"):
        _run(mcp_server.comment_item(ref, wall))
    assert _run(mcp_server.get_item(ref))["comments"] == []
    body = "Review complete.\n\n<details><summary>Evidence</summary>\n\n" + wall + "\n\n</details>"
    comment = _run(mcp_server.comment_item(ref, body))
    assert comment["body_md"] == body
    with pytest.raises(RuntimeError, match="422"):
        _run(mcp_server.edit_comment(ref, comment["id"], wall))


def test_human_lange_comment_geen_samenvattingshint(agent_env):
    agent_env.state.as_human()
    ref = _run(mcp_server.create_item("SOS", "Uitleg"))["ref"]
    assert "warning" not in _run(mcp_server.comment_item(ref, "x" * 900))


def test_update_item_geeft_handover_door(agent_env, monkeypatch):
    monkeypatch.setenv("HEGEMONE_LANGUAGE", "nl")
    server = mcp_server.build_server()
    tool = next(tool for tool in _run(server.list_tools()) if tool.name == "update_item")
    field = tool.inputSchema["properties"]["handover_md"]
    assert any(option.get("maxLength") == 300 for option in field.get("anyOf", [field]))
    ref = _run(mcp_server.create_item("SOS", "Test", plan_md="Plan"))["ref"]
    with pytest.raises(RuntimeError, match="handover_md"):
        _run(mcp_server.update_item(ref, assignee="person"))
    with pytest.raises(RuntimeError, match="422"):
        _run(mcp_server.update_item(ref, assignee="person", handover_md="x" * 301))
    item = _run(mcp_server.update_item(ref, assignee="person", handover_md="Wil je de knop testen?"))
    assert item["assignee"] == "person"
    assert _run(mcp_server.get_item(ref))["comments"][0]["body_md"] == "**Nodig van @person:** Wil je de knop testen?"
    question = _run(mcp_server.ask_question(ref, "Werkt de knop?", recommended_answer=None))
    assert question["kind"] == "question"


# --- BETON-466: mute_item / unmute_item -----------------------------------


async def _subscribers(ref, key):
    async with mcp_server._client(key) as client:
        return await mcp_server._call(
            client, "GET", f"/api/v1/items/{ref}/subscribers"
        )


def _muted_handles(ref, key):
    return {s["handle"] for s in _run(_subscribers(ref, key))["subscribers"] if s["muted"]}


def test_mute_and_unmute_item_for_caller(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Lawaai"))["ref"]
    out = _run(mcp_server.mute_item(ref))
    assert out == {"ref": ref, "handle": "person", "muted": True}
    assert _muted_handles(ref, mcp_env.state.mcp_test_key) == {"person"}
    assert _run(mcp_server.unmute_item(ref))["muted"] is False
    assert _muted_handles(ref, mcp_env.state.mcp_test_key) == set()


def test_mute_item_unknown_ref_raises(mcp_env):
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.mute_item("SOS-999"))
    assert "404" in str(exc.value)


# --- BETON-466: add_label / remove_label ----------------------------------


def test_add_and_remove_single_label_keeps_others(mcp_env):
    _run(mcp_server.create_label("SOS", "bug"))
    _run(mcp_server.create_label("SOS", "area/ui"))
    ref = _run(mcp_server.create_item("SOS", "Labels", labels=["bug"]))["ref"]
    item = _run(mcp_server.add_label(ref, "area/ui"))
    assert sorted(item["labels"]) == ["area/ui", "bug"]
    item = _run(mcp_server.remove_label(ref, "area/ui"))
    assert item["labels"] == ["bug"]


def test_add_label_unknown_label_raises(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Labels"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.add_label(ref, "bestaat-niet"))
    assert "400" in str(exc.value)


# --- BETON-466: list_users ------------------------------------------------


def test_list_users_filters_kind_and_leaks_no_secrets(mcp_env, tmp_path):
    conn = db_module.connect(str(tmp_path / "mcp.db"))
    users_repo.create(
        conn,
        handle="smid",
        display_name="Smid",
        kind="agent",
        agent_type="hermes",
        webhook_url="http://10.23.45.67:9000/hook",
        webhook_secret="geheim",
    )
    conn.close()
    everyone = _run(mcp_server.list_users())
    assert {"person", "smid"} <= {u["handle"] for u in everyone}
    agents = _run(mcp_server.list_users(kind="agent"))
    assert {u["kind"] for u in agents} == {"agent"}
    assert "person" not in {u["handle"] for u in agents}
    smid = next(u for u in agents if u["handle"] == "smid")
    assert smid["agent_type"] == "hermes"
    dump = str(everyone)
    for forbidden in ("webhook_url", "10.23.45.67", "geheim", "api_key"):
        assert forbidden not in dump


# --- BETON-466: upload_attachment -----------------------------------------

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def test_upload_attachment_returns_url_and_markdown(mcp_env):
    import base64

    ref = _run(mcp_server.create_item("SOS", "Bewijs"))["ref"]
    out = _run(
        mcp_server.upload_attachment(
            ref, "scherm.png", base64.b64encode(_PNG).decode()
        )
    )
    assert out["url"].startswith("/api/v1/attachments/")
    assert out["markdown"] == f"![scherm.png]({out['url']})"
    assert out["content_type"] == "image/png"


def test_upload_attachment_too_large_rejected_before_decoding(mcp_env, monkeypatch):
    from betonning.repo import attachments as attachments_repo

    def boom(*a, **k):
        raise AssertionError("gedecodeerd")

    monkeypatch.setattr(mcp_server.base64, "b64decode", boom)
    ref = _run(mcp_server.create_item("SOS", "Bewijs"))["ref"]
    too_big = "A" * (attachments_repo.MAX_SIZE * 4 // 3 + 100)
    with pytest.raises(RuntimeError) as exc:
        _run(mcp_server.upload_attachment(ref, "groot.png", too_big))
    assert "te groot" in str(exc.value)


def test_upload_attachment_unsupported_type_raises(mcp_env):
    import base64

    ref = _run(mcp_server.create_item("SOS", "Bewijs"))["ref"]
    with pytest.raises(RuntimeError) as exc:
        _run(
            mcp_server.upload_attachment(
                ref, "x.bin", base64.b64encode(b"\x00\x01\x02").decode()
            )
        )
    assert "415" in str(exc.value)


# --- BETON-466: create_items ----------------------------------------------


def test_create_items_mixed_results_continue_after_error(mcp_env):
    results = _run(
        mcp_server.create_items(
            "SOS",
            [
                {"title": "een", "plan_md": "stappen", "workload": "light"},
                {"title": "twee", "workload": "bestaat-niet"},
                {"title": "drie", "onbekend_veld": 1},
                {"title": "vier"},
            ],
        )
    )
    assert [r["ok"] for r in results] == [True, False, False, True]
    assert results[0]["ref"] == "SOS-1"
    assert "422" in results[1]["error"]
    assert results[3]["ref"] == "SOS-2"  # de mislukte items kostten geen ref
    assert "next_step" not in results[0]


def test_create_items_rejects_more_than_fifty(mcp_env):
    with pytest.raises(RuntimeError):
        _run(mcp_server.create_items("SOS", [{"title": str(i)} for i in range(51)]))
    assert _run(mcp_server.list_items("SOS")) == []


def test_tool_definitions_stay_compact():
    """BETON-467: naam + beschrijving + schema van alle tools kosten elke
    sessie context. Stand na inkorten: 30.588 tekens; drempel = +10%. Groei je
    erboven, kort dan eerst een docstring in (werkwijze staat in de
    serverinstructies)."""
    import json

    server = mcp_server.build_server()
    tools = asyncio.run(server.list_tools())
    total = sum(
        len(
            json.dumps(
                {"name": t.name, "description": t.description, "inputSchema": t.inputSchema}
            )
        )
        for t in tools
    )
    assert total <= 33_600, total


def test_me_is_cached_per_key_with_ttl(mcp_env, monkeypatch):
    """BETON-467: create_item/comment_item doen niet elke keer GET /me."""
    mcp_server._ME_CACHE.clear()
    calls = []
    orig = mcp_server._call

    async def counting(client, method, path, **kw):
        if path == "/api/v1/me":
            calls.append(path)
        return await orig(client, method, path, **kw)

    monkeypatch.setattr(mcp_server, "_call", counting)
    _run(mcp_server.create_item("SOS", "een"))
    _run(mcp_server.create_item("SOS", "twee"))
    assert len(calls) == 1

    # na de TTL wordt opnieuw opgehaald
    key = next(iter(mcp_server._ME_CACHE))
    stamp, me = mcp_server._ME_CACHE[key]
    mcp_server._ME_CACHE[key] = (stamp - mcp_server._ME_TTL - 1, me)
    _run(mcp_server.create_item("SOS", "drie"))
    assert len(calls) == 2


@pytest.fixture
def mcp_as_agent(tmp_path, monkeypatch):
    """Zelfde als mcp_env, maar de MCP-aanroeper is een agent met gegeven handle."""
    current = {}
    _direct_mcp_auth(monkeypatch, lambda: current["key"])

    def make(handle: str, agent_type: str = "coding"):
        db_path = str(tmp_path / f"{handle}.db")
        db_module.init_db(db_path).close()
        conn = db_module.connect(db_path)
        _, key = users_repo.create(
            conn, handle=handle, display_name=handle, kind="agent", agent_type=agent_type
        )
        projects_repo.create(conn, key="SOS", name="SOS")
        conn.close()
        current["key"] = key
        app = create_app(db_path, enable_dispatcher=False)
        monkeypatch.setattr(
            mcp_server,
            "_client",
            lambda key: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"Authorization": f"Bearer {key}"},
            ),
        )
        mcp_server._ME_CACHE.clear()
        return app

    return make


def _ticket_met_klasse(cls):
    created = _run(mcp_server.create_item("SOS", "klasse-ticket", labels=[cls]))
    return created["ref"]


def test_get_item_model_for_you_claude_en_codex(mcp_as_agent):
    mcp_as_agent("claude")
    ref = _ticket_met_klasse("complex")
    assert _run(mcp_server.get_item(ref))["model_for_you"] == {
        "class": "complex", "model": "opus"}

    mcp_as_agent("codex")
    ref = _ticket_met_klasse("routine")
    assert _run(mcp_server.get_item(ref))["model_for_you"] == {
        "class": "routine", "model": "gpt-5.4-mini"}


def test_get_item_model_for_you_onbekend_harnas_is_null(mcp_as_agent):
    mcp_as_agent("smid", agent_type="hermes")
    ref = _ticket_met_klasse("complex")
    assert _run(mcp_server.get_item(ref))["model_for_you"] is None


def test_get_item_model_for_you_null_voor_mens(mcp_env):
    created = _run(mcp_server.create_item("SOS", "mens"))
    assert created["model_for_you"] is None
    assert _run(mcp_server.get_item(created["ref"]))["model_for_you"] is None


def test_agent_krijgt_hint_bij_ontbrekende_werkklasse(agent_env):
    item = _run(mcp_server.create_item("SOS", "Taak", plan_md="Plan"))
    assert "routine, standaard, complex of zeer-complex" in item["next_step"]


def test_agent_mag_geen_modellabel_aanmaken(agent_env):
    with pytest.raises(RuntimeError, match="werkklasse"):
        _run(mcp_server.create_label("SOS", "sonnet"))


def test_update_item_progress_via_mcp(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Progress"))["ref"]
    server = mcp_server.build_server()
    tool = next(tool for tool in _run(server.list_tools()) if tool.name == "update_item")
    assert "progress_percent" in tool.inputSchema["properties"]
    _run(server.call_tool("update_item", {"ref": ref, "progress_percent": 42}))
    _run(server.call_tool("update_item", {"ref": ref, "title": "Updated"}))
    assert _run(mcp_server.get_item(ref))["progress_percent"] == 42
    _run(server.call_tool("update_item", {"ref": ref, "progress_percent": None}))
    assert _run(mcp_server.get_item(ref))["progress_percent"] is None


def test_request_session_handoff_roundtrip(mcp_env):
    ref = _run(mcp_server.create_item("SOS", "Session handoff"))["ref"]
    conn = db_module.connect(mcp_env.state.db_path)
    _, key = users_repo.create(conn, handle="worker", display_name="Worker", kind="agent")
    conn.close()
    ctx = _ctx_with_auth(f"Bearer {key}")
    q = _run(mcp_server.request_session_handoff(ref, "Please copy this prompt.", "Capability unavailable", "Other session", "Read current context and check permissions.", ctx=ctx))
    assert q["session_handoff"]["target"] == "Other session"
    assert _run(mcp_server.get_item(ref))["comments"][0]["session_handoff"]["prompt"] == "Read current context and check permissions."


def test_ordering_advice_round_trip(mcp_env):
    a = _run(mcp_server.create_item("SOS", "First"))["ref"]
    b = _run(mcp_server.create_item("SOS", "Second"))["ref"]
    _run(mcp_server.relate_items(b, "prefer_after", a, reason="  Shared component  "))
    for ref, direction, target in [(a, "prefer_before", b), (b, "prefer_after", a)]:
        item = _run(mcp_server.get_item(ref))
        assert item["relations"][direction] == [target]
        assert item["relations_detail"][direction][0]["reason"] == "Shared component"
    _run(mcp_server.unrelate_items(a, "prefer_before", b))
    assert not _run(mcp_server.get_item(b))["relations"]["prefer_after"]


def test_human_test_stops_sequence_until_approval(agent_env):
    item = _run(mcp_server.create_item(
        "SOS", "Check navigation", human_test_by="person", state="in-progress", labels=["routine"],
    ))
    ref = item["ref"]
    assert _run(mcp_server.get_item(ref))["human_test_by"] == "person"
    with pytest.raises(RuntimeError, match="handover_md"):
        _run(mcp_server.set_state(ref, "done"))
    with pytest.raises(RuntimeError, match="403"):
        _run(mcp_server.update_item(ref, human_test_by=None, state="done"))
    waiting = _run(mcp_server.update_item(
        ref, state="done", handover_md="Open Settings and check the back button.",
    ))
    assert waiting["human_test_pending"] and waiting["assignee"] == "person"
    assert waiting["state"] == "todo" and "Stop" in waiting["next_step"]
    listed = next(row for row in _run(mcp_server.list_items("SOS")) if row["ref"] == ref)
    assert listed["human_test_pending"] and listed["human_test_by"] == "person"
    assert "back button" in _run(mcp_server.get_item(ref))["comments"][0]["body_md"]
    with pytest.raises(RuntimeError, match="409"):
        _run(mcp_server.set_state(ref, "done"))
    agent_env.state.as_human()
    approved = _run(mcp_server.set_state(ref, "done"))
    assert approved["state"] == "done" and not approved["human_test_pending"]


def test_batch_links_forward_refs_and_reads_back_ordering(agent_env):
    rows = _run(mcp_server.create_items("SOS", [
        {"key": "build", "title": "Build", "blocked_by": ["research"], "parent": "root"},
        {"key": "research", "title": "Research", "relates_to": ["docs"]},
        {"key": "docs", "title": "Guide", "prefer_after": [{"target": "build", "reason": "Final names"}]},
        {"key": "root", "title": "Release"},
        {"title": "Unrelated"},
    ]))
    build, research, docs, root, other = [r["ref"] for r in rows]
    assert rows[0]["key"] == "build" and rows[0]["parent"] == root
    assert rows[0]["impact"]["recommendations"][0]["kind"] == "blocked_by"
    assert rows[0]["relations"]["blocked_by"] == [research]
    assert rows[1]["relations"]["blocks"] == [build]
    assert rows[2]["relations"]["relates_to"] == [research]
    assert rows[0]["unreviewed_items"] == [other]
    assert "plan_md" in rows[0]["next_step"] and "review_dependencies" in rows[0]["next_step"]
    saved = _run(mcp_server.get_item(docs))
    assert saved["relations_detail"]["prefer_after"][0]["reason"] == "Final names"
    refs = [build, research, docs, root, other]
    assert _run(mcp_server.review_dependencies(refs))["unreviewed_items"] == [other]
    assert _run(mcp_server.review_dependencies(refs, "Different product"))["reviewed_refs"] == refs
    _run(mcp_server.relate_items(other, "blocked_by", docs))
    assert not _run(mcp_server.review_dependencies(refs))["dependency_review_required"]


def test_batch_missing_links_and_explicit_independence(agent_env):
    items = [{"title": "Alpha"}, {"title": "Beta"}]
    rows = _run(mcp_server.create_items("SOS", items))
    assert rows[0]["dependency_review_required"]
    assert rows[0]["unreviewed_items"] == ["SOS-1", "SOS-2"]
    assert "review_dependencies" in rows[0]["next_step"]
    rows = _run(mcp_server.create_items("SOS", items, independent_reason="Separate products"))
    assert not rows[0]["dependency_review_required"]
    assert rows[0]["independent_reason"] == "Separate products"
    with pytest.raises(RuntimeError):
        _run(mcp_server.review_dependencies(["SOS-1", "SOS-2"], "  "))


def test_linked_batch_is_atomic(agent_env):
    first = {"key": "one", "title": "First"}
    for second in [
        {"key": "one"}, {"blocked_by": ["unknown"]}, {"blocked_by": ["two"]},
        {"prefer_after": [{"target": "one", "reason": " "}]},
        {"labels": ["nonexistent"]}, {"parent": "two"},
    ]:
        with pytest.raises(RuntimeError):
            _run(mcp_server.create_items("SOS", [first, {"title": "Second", "key": "two", **second}]))
    assert _run(mcp_server.list_items("SOS")) == []
    existing = _run(mcp_server.create_item("SOS", "Existing"))["ref"]
    rows = _run(mcp_server.create_items("SOS", [{"title": "New", "blocked_by": [existing]}]))
    assert rows[0]["relations"]["blocked_by"] == [existing]


def test_batch_rejects_targets_outside_key_scope(client, auth, project):
    client.post("/api/v1/projects", headers=auth, json={"key": "OTHER", "name": "Other"})
    client.post("/api/v1/projects/OTHER/items", headers=auth, json={"title": "Restricted"})
    actor = client.post("/api/v1/users", headers=auth, json={"handle": "batch", "display_name": "Batch"}).json()
    client.patch("/api/v1/users/batch", headers=auth, json={"api_key_projects": [project]})
    headers = {"Authorization": f"Bearer {actor['api_key']}"}
    result = client.post("/api/v1/projects/SOS/items/batch", headers=headers,
                         json=[{"title": "Example", "blocked_by": ["OTHER-1"]}])
    assert result.status_code == 403
    assert client.get("/api/v1/projects/SOS/items", headers=auth).json() == []


def test_create_responses_include_caller_model_recommendation(mcp_as_agent):
    mcp_as_agent("claude")
    single = _run(mcp_server.create_item("SOS", "Single", state="todo", labels=["complex"], plan_md="Plan"))
    assert single["model_for_you"] == {"class": "complex", "model": "opus"}
    plain = _run(mcp_server.create_items("SOS", [
        {"title": "Plain", "state": "todo", "labels": ["routine"], "plan_md": "Plan"},
    ]))
    assert plain[0]["model_for_you"] == {"class": "routine", "model": "sonnet"}
    linked = _run(mcp_server.create_items("SOS", [
        {"key": "first", "title": "First", "state": "todo", "labels": ["complex"], "plan_md": "Plan"},
        {"key": "second", "title": "Second", "blocked_by": ["first"], "state": "todo", "labels": ["routine"], "plan_md": "Plan"},
    ]))
    assert linked[0]["model_for_you"] == {"class": "complex", "model": "opus"}
    assert linked[1]["model_for_you"] == {"class": "routine", "model": "sonnet"}
    assert linked[1]["relations"]["blocked_by"] == [linked[0]["ref"]]
    assert "impact" in linked[0]


def test_create_model_recommendation_is_caller_specific(mcp_as_agent):
    mcp_as_agent("codex")
    item = _run(mcp_server.create_item("SOS", "Codex", labels=["routine"]))
    assert item["model_for_you"] == {"class": "routine", "model": "gpt-5.4-mini"}


def test_create_batches_accept_older_server_without_model_hint(mcp_as_agent, monkeypatch):
    mcp_as_agent("claude")
    call = mcp_server._call

    async def older_server(client, method, path, **kwargs):
        result = await call(client, method, path, **kwargs)
        if method == "POST" and path.endswith("/items"):
            result.pop("model_for_you", None)
        if method == "POST" and path.endswith("/items/batch"):
            for row in result:
                row.pop("model_for_you", None)
        return result

    monkeypatch.setattr(mcp_server, "_call", older_server)
    plain = _run(mcp_server.create_items("SOS", [{"title": "Plain", "labels": ["routine"]}]))
    linked = _run(mcp_server.create_items("SOS", [{"key": "one", "title": "Linked", "labels": ["routine"]}]))
    assert plain[0]["ok"] and "model_for_you" not in plain[0]
    assert linked[0]["ok"] and "model_for_you" not in linked[0]
