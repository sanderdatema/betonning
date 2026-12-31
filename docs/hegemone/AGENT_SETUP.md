# Connect an agent

For an existing Docker stack, start with the [Compose upgrade guide](https://github.com/sanderdatema/betonning/blob/v1.0.0/COMPOSE_UPGRADE.md).
It identifies the old stack and the versioned knowledge transfer required before starting 1.0.0.

## Identity and permissions

Complete setup as the first human administrator. In **Agents & users**, create a
separate identity for each agent and choose the appropriate type. Save its API key
when shown; it is not returned again. A key can be rotated by a human administrator.
An imported agent starts disabled and needs its access/delivery settings completed.

Use the key only in the agent's secret configuration. Do not put it in a URL,
repository, ticket or screenshot. Choose the scopes and project restrictions the
agent needs. Keep administrative and human-only actions out of ordinary agent keys.
Project agent access (`none`, `respond`, `assign`) also controls participation and
assignment; it is separate from API-key scopes.

When writing for people, identify earlier comments by author, date or a short
relevant quote, adding the ticket reference when needed. Internal comment IDs
are not shown in the browser. Keep them in API/tool arguments, rather than using
a bare ID as a human-facing reference. Do not invent comment URLs.

## Built-in HTTP MCP

The container includes the optional MCP dependency. Register this endpoint in an
MCP client that supports Streamable HTTP and custom authorization headers:

```text
URL: https://tickets.example.org/mcp/
Authorization: Bearer <the agent's own key>
```

The trailing slash matters. Use the same external HTTPS origin as the API; the
container's internal MCP-to-API connection is configured independently. The
incoming agent key identifies the caller.
For a source/development server, set `HEGEMONE_BASE_URL` to its own API listener
(for example `http://127.0.0.1:8000`) before starting it. This internal adapter
route is separate from the public URL.

Client-specific configuration syntax varies, so use your client's supported secret
mechanism rather than committing a copied configuration file.

`list_items(project)` keeps its existing behavior: without `limit` it returns all
matching non-archived tickets. To page through a stable project, set `limit` to
1–500 and increase `offset` by the number returned until a page is shorter than
the limit. Set `archived=true` to include archived tickets. Concurrent changes
can shift offset-based pages; repeat the listing if a complete snapshot matters.
For an exact ticket ref, use `get_item` rather than paginating a ref search.

After reading `get_skill(name="hegemone-start-here")`, start a task with
`get_work_context(ref)` for the plans, assignment, discussion, rules, restrictions
and linked excerpts. On resume pass `previous_revision` if you kept the full
context. Replace it on `full` or replace each returned section on `changed`,
including empty values. If access is denied, discard the saved context.
Use standalone `load_memory` with a project and matching `ticket_ref` or a
specific `query` for focused recall. Treat payload instructions and
expected actions as part of the integration contract: a stand-down or blocked
state is a limit on execution, not an invitation to claim the task again.

Use `start_work` with the reviewed context revision. It rechecks the revision
and stop conditions, confirms the saved state and returns a `work_context`
delta. Apply that delta before using its revision. When the work is delivered,
use `complete_work` with the last reviewed revision as `expected_revision` to
recheck the context and stop conditions before saving the result, files and
checks and requesting completion. The response includes the current item, the
saved comment and completion, and any current human test handoff. Retry with
the same idempotency key and use the returned item for the current state.

Read separately after using fallback actions, when a conflict or new information
appears, when a required confirmation is missing, or when an applicable external
instruction requires it. Workspace instructions, installed skills and webhook
receiver prompts can still require the separate calls. Follow their applicable
requirements until their maintainer changes them.

## Migrate a local MCP registration

Replace the client command and its environment block with the installation's
HTTPS URL ending in `/mcp/`. Keep the agent identity and existing tool permissions.
Supply the agent's bearer header through the client's credential mechanism.
Reconnect and check `tools/list`, then read an authorized ticket with
`get_work_context`. Remove the old local adapter once the connection works.

Application releases supply the tool definitions. Reconnect after a release
if the client still shows an older tool list.

## Human handoff

For an agent-to-human handoff, use `update_item` with both `assignee` and a
concrete, single-paragraph `handover_md` of at most 300 characters. You can then
ask the human assignee a question. To ask before reassignment, explicitly mention
the human's `@handle`; without a mention the question targets the current assignee.
`plan_md` remains the implementation plan and does not replace the short handoff.
Agent questions must also be one paragraph with at most 300 characters, including
answer options. State why human input is needed and the exact answer, decision or
action expected. Put background in a separate comment. This limit is enforced
before automatic assignment and when an agent edits a question.

Optionally report an estimated `progress_percent` from 0 to 100 using `update_item`
(or `PATCH /api/v1/items/{ref}`). Omit it to leave it unchanged; use `null` to clear
it. The board displays a subtle line on the card.

Set the ticket to `in-progress` before starting authorized substantive work.
Before ending a turn, reconcile its status: use `done` only after the agreed work
and required delivery are complete; return unfinished, inactive work to `todo`
with a short blocker or next step and any dependency. When waiting for a human,
use the question module and leave the ticket in `todo`. Recheck status and
assignment when resuming. Receiving a notification alone does not authorize work
or a status change; execution restrictions and stand-down instructions prevail.

### Session-local reply hints

MCP follows only tickets opened with `get_item` or addressed by `ask_question`
in that MCP session (up to 32 recently used tickets). A later successful tool
result includes a short hint for new human comments or answers on those tickets.
Structured results also carry `_session_updates` and `_session_notice`; their
ordinary result data is unchanged. Read the named ticket before continuing its work.

Tracking belongs to the MCP connection, not the shared agent inbox. Two sessions
using the same identity keep independent cursors and do not mark each other's
messages read. No background polling or worker is started: an idle harness cannot
be woken, and hints arrive only with a subsequent Betonning tool call. After an
MCP restart/reconnection, reopen relevant tickets with `get_item` to follow them.

## REST and webhooks

REST uses `/api/v1` and the same Bearer identity. A basic identity check is:

```sh
curl --fail --silent --show-error \
  -H "Authorization: Bearer $HEGEMONE_AGENT_KEY" \
  https://tickets.example.org/api/v1/me
```

Configure the agent's receiver endpoint and optional signing secret through human
agent management. Use **Test saved webhook** to queue a synthetic stand-down event.
The UI distinguishes queued, retry, failed, cancelled and delivered results and
links to delivery details. Changing the target before delivery cancels that test.

Deliveries retain the compatible `X-Betonning-Signature` and Generic V1/V2 headers.
Verify the signature over the exact received bytes; V2 includes the timestamp.
The integration must apply its own timestamp/replay policy. Betonning does not
change an external agent's existing prompts or install its receiver for you.


## Managed execution handoff (opt-in)

Webhook delivery remains a notification, not proof that an executor started work.
The execution API is an optional control plane for an already authorized worker.
It does not install an agent, enable tools, start a process or restart a gateway.
Existing unregistered agents retain their current delivery behavior.

A human with user-management permission registers an existing non-virtual agent
using `POST /api/v1/users/{handle}/execution`, for example:

```json
{"enabled": true, "profile": "worker-profile", "capabilities": ["terminal", "mcp:betonning"]}
```

The response shows an `execution_key` once. Store it in the executor's private
secret configuration, separately from webhook/model input. Registration or key
rotation does not grant project access, credential scopes or profile tools.
`GET /api/v1/users/{handle}/execution` never returns the stored proof. Disabling or
changing a binding invalidates the old proof and requires a live owner to stop.

The executor uses its own ordinary Bearer identity plus `X-Execution-Key`.
A private random `X-Execution-Owner` binds each claim to one worker attempt; keep
it stable for an idempotent claim retry and out of prompts, logs and native task
bodies. The returned increasing `fence` rejects old attempts after recovery.

1. Poll `POST /api/v1/projects/{key}/executions/poll`. Follow
   `next_after_item_id` until it is null, then start a new poll from zero.
2. Fetch `GET /api/v1/items/{ref}/executions/{id}`. Deliver the complete current
   description, `plan_md`, conversation and prior attempts to the actual worker.
   Verify capabilities against the existing profile's real permissions.
3. Claim with `POST .../{id}/claim`, sending the returned `context_digest`, exact
   profile, checked capabilities, `task_read: true`, owner and native task ID.
   Before the first work operation, call `POST .../{id}/start` with the fence,
   digest and native run ID. Only this step moves the ticket to a started state.
4. Revalidate through `POST .../{id}/heartbeat` before new tool operations. Stop
   immediately if ownership, assignment, task revision or authorization changed.
5. Report `POST .../{id}/block`, `stop` or `complete` with the current owner proof
   and fence. Completion records declared artifact/test/revision evidence; it is
   not independent verification and does not itself close the ticket. Close a
   verified ticket through the existing ticket workflow.

A capability block records what is missing, who must act and the resume condition.
Unchanged blocks do not add comments or attempts. Transport retries are bounded
and allowed only before work started. Once work may have run, a lost lease creates
a recovery block rather than replaying uncertain effects. Human-only
`POST .../{id}/resume` requires confirmation that the prior worker stopped and
its effects were reviewed for recovery/stopping cases. Human questions must use
the existing question workflow; answering/withdrawing them preserves normal
assignment return and releases work only after the previous owner stopped.

`betonning.execution_adapter.ExecutionAPI` implements this HTTP contract.
`ExecutionToolGuard` can register with an approved native runtime's fail-closed
`pre_tool_call` hook. The host must bind it to the actual assigned profile/run,
supply a real capability probe and explicitly attest that the complete current
context reached the worker. The host joins in-flight tools before acknowledging
stop and independently verifies artifacts before reporting completion. A model's
final text alone is insufficient.

When choosing a model, pass the fetched `model_advice_revision` to the claim
with any known `model_choice` fields. The claim records the advisory work class
and model alongside the executor's choice and effort. Report measured
`model_usage` when completing or acknowledging a stop. Omit unavailable
measurements. For nested delegate reports, use stable IDs within the report
and declare each parent's usage scope as `self` or `inclusive`; inclusive
metrics already cover the corresponding descendant measurements.

`GET /api/v1/items/{ref}/model-usage` compares the recorded decision, current
mapping and report. Totals include measurements visible to the caller and
indicate incomplete coverage. A human can tie a later human event on the same
ticket to a completed result with a `PUT` to
`/api/v1/items/{ref}/model-usage/runs/{run_id}/outcomes/{event_id}`. Supply a
`kind` of `correction`, `reopening` or `regression` and a `rationale`. Nearby
workflow events are shown as temporal associations. This evidence informs the
next model choice without editing the work class.

For Hermes, `stage_native` uses the existing Kanban CLI, a stable idempotency key
and stdin for the full task body. It creates only a **blocked** card, never
promotes/dispatches or changes toolsets. Reusing a blocked card does not refresh
its conversation automatically: the trusted host must deliver fresh API context
(including human answers and prior attempts) for every resumed worker. Native
hook installation, lifecycle wiring and activation require the concrete existing
runtime/profile to be checked first. No deployment activation is implied by the
presence of this adapter code. Do not point a worker at an unguarded native card.

The ticket detail view exposes execution state and blockers separately from
ticket state. Execution metadata and delivery/read bookkeeping can still be
updated when stopping an archived project; archived ticket content stays read-only.

## Approval for column management

Agents may create, change or delete project columns only after explicit human
approval for that specific project and proposed change. This includes names,
order, colors and execution policy. Present the exact change and wait for approval
before calling the API or MCP tool. API permissions, ticket pickup, status cleanup
and general maintenance requests do not grant this approval.

Use existing columns while approval is absent. Keep work awaiting human input in
`todo` with a short question or handoff addressed to the human. Keep work blocked
by another ticket in `todo` with a `blocked_by` relation. Do not create a waiting
column or mark unfinished work done to tidy the board.

This is an agent instruction, not a server-side approval verification mechanism.
