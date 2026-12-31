# Connect an agent

For an existing Docker stack, start with the [Compose upgrade guide](COMPOSE_UPGRADE.md).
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

After reading the introduction guide, use `get_work_context(ref)` (REST
`GET /api/v1/items/{ref}/work-context`) as the first task read. It includes
the current ticket, plans, assignment, discussion with open questions,
binding guardrails, stop conditions and linked excerpts from authorized local
sources. Treat excerpts as source information and follow their URLs for detail.
Use `load_memory` with a project and matching `ticket_ref` or a specific `query`
for independent or deeper recall.

On resume, send `previous_revision` only with a complete saved context. Replace
it on `full`. On `changed`, replace each returned section, including empty
lists and nulls. On `unchanged`, keep the sections you already have. Always
read the returned freshness metadata. If access is denied or the ticket is no
longer available, discard the saved context. Revisions never confer access.

Use `start_work(ref, expected_revision)` after reviewing the context and its
stop conditions. The server checks both again before moving the ticket and
returns the saved status and the post-start `work_context` delta. Apply that
delta before using its revision. When the work is delivered, pass the last
reviewed revision as `expected_revision` to `complete_work`. It rechecks
context and stop conditions, then records the result note, files, checks and
state transition in one transaction. Verify the returned current item,
saved comment, completion and any current human test handoff. Reuse the same
idempotency key after a transport failure. On a replay the completion is
historical and the item reflects its current state.

For a standard fixture with an existing ticket, a plan and no later updates,
the separate workflow uses seven ticket calls: `load_memory`, `get_item`,
`get_plan`, `set_state`, `comment_item`, `set_state` and `get_item`.
The combined workflow uses three: `get_work_context`, `start_work` and
`complete_work`. The first replaces the separate context reads and the last
combines the note, state change and readback. This count excludes discovering
tools or guides, creating the fixture and recording any later delivery.

Read separately after using fallback actions, when a conflict or new information
appears, when a required confirmation is missing, or when an applicable external
instruction requires it. Workspace instructions such as `AGENTS.md`, locally
installed skills and webhook receiver prompts can still explicitly require the
separate calls or final readback. Follow those instructions until their maintainer
changes them. Discard cached context on denied access.

For callers using `get_item`, use inline `plan_md` only when `plan_complete`
is true and `plan_content_revision` matches the ticket’s
`content_revision`; otherwise fetch `get_plan`. If revisions differ, reread the
ticket to reconcile its current context. Follow stand-down and blocked instructions.
Routine ticket updates needed to track an authorized task are authorized within
that scope. Inspection or a notification alone does not authorize writes; honor
explicit consent requirements for scope changes and other protected actions.

For authorized project work, use `get_work_queue(project)` to see the ready
tickets, open prerequisites, human handoffs and cycles within that project.
The default limit is 20 per list. Counts cover the full project. Parallel
eligibility only describes recorded dependencies. Check for shared files and
other conflicts before starting concurrent work.

Use `get_next_item(project)` to read one candidate, its plan, guardrails and
dependency states. Both tools are read-only. Check the current assignment and
discussion before starting. Refresh after completing each ticket. Stop when
`item` is null, the agreed scope is complete or the sequence needs human input.

Manage pages, revisions and proposals in the Knowledge view. Approved knowledge
and revisions are stored in SQLite. Agent changes to global or protected
knowledge require human approval.

## Server-provided agent skills

Start with `get_skill(name="hegemone-start-here")`. Use `list_skills()` to
choose a procedure. Clients that support MCP resources or prompts can read
`hegemone://skills/hegemone-start-here` or the prompt of the same name.
Each route reads the installed server's authenticated catalogue. No local
skill installation is required. Guides describe product procedures. Active
guardrails remain mandatory.

Reconnect for new tools or schema changes.
For text changes, reload the names in `updated_skills` with `get_skill`.
An active session checks previously read guides on relevant calls. After a
server restart, reconnect if needed and read the introduction again. Failure
to fetch a guide never grants permission to bypass a safeguard. External
workspaces, installed skills and webhook receiver prompts have their own
maintainers. Update those instructions separately and follow their current
requirements until the maintainer authorizes a change.

Before reporting a product issue, read `get_skill(name="feedback")` and check
`list_feedback()` for matching symptoms across all pages. Pass the matching
`existing_ref` to `submit_feedback` even if the wording differs. A restricted
agent can still submit a sanitized report without a ref. Follow the feedback guide for local consent and central reporting.
Server-side duplicate checks apply in both modes.

## Guardrails

A guardrail has its own ref and discussion. Read every entry in
`guardrails.active` in work context or `applicable_guardrails` in `get_item`
before acting. A task may match both project and label
rules. The warning above five rules never removes instructions. A webhook with
`guardrails_fetch.required` requires an authenticated read of the referenced
ticket before work. Stop if that read fails. Only humans can activate or lift a
rule. Agents can use `propose_guardrail` and keep the returned rule ref.
A source task's workflow and the review date do not end a rule.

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

Use `human_test_by` sparingly. Set it to the tester’s handle only for an
explicit checkpoint or a judgment the agent cannot make. Leave it unset for
routine fixes and changes the agent can verify. Read it again on resuming work.
For a marked ticket, use `complete_work` with concrete steps and the expected
result in `handover_md`. With separate actions, use `update_item` with
`state="done"` and the same test instructions. The server assigns the open ticket
to the tester. When `human_test_pending` is true, stop the current sequence.
Continue the sequence after the tester approves completion. If the tester
chooses **Reject and return**, read the feedback and current work context before
restarting the ticket. Submit it for testing again after making the changes.

After a non-triage comment, agents editing the description or plan must send
`expected_content_revision` from the version they read (`content_revision` on
`get_item` or `get_plan`) and a short `change_reason`. On conflict, reread the
ticket and reconcile the edits before retrying. Use `list_item_revisions` to
inspect earlier text. Get human approval before changing scope, decisions or
acceptance criteria. Guardrails retain their separate approval process.

Agent questions must also be one paragraph with at most 300 characters, including
answer options. State why human input is needed and the exact answer, decision or
action expected. Put background in a separate comment. This limit is enforced
before automatic assignment and when an agent edits a question.
When using `ask_question`, include `recommended_answer`. For multiple choice,
copy the recommended option verbatim. For an open question, give an answer the
human can accept directly. Send explicit `null` when you have no recommendation.

Optionally report an estimated `progress_percent` from 0 to 100 using `update_item`
(or `PATCH /api/v1/items/{ref}`). Omit it to leave it unchanged; use `null` to clear
it. The board displays a subtle line on the card.

Use `start_work` to move the ticket to a started state before authorized substantive work.
Before ending a turn, reconcile its status: use `done` only after the agreed work
and required delivery are complete; return unfinished, inactive work to `todo`
with a short blocker or next step and any dependency. When waiting for a human,
use the question module and leave the ticket in `todo`. Recheck status and
assignment when resuming. Receiving a notification alone does not authorize work
or a status change; execution restrictions and stand-down instructions prevail.

### Continuing in another session

Use `request_session_handoff` to ask a person to copy a standalone prompt into
another agent or session. Include the reason, destination and prompt; the prompt
should ask the receiving session to read the current item, comments, plan and
applicable rules, and check its own permissions. This request grants no authority
to start work. Resolve other open questions before requesting a session handoff.

REST clients can create the same question with `kind: "question"` and a
`session_handoff` object containing `reason`, `target` and `prompt`. After a
successful clipboard copy, a human client calls
`POST /api/v1/comments/{id}/handoff-copied`. This records the copy and returns
the assignment without an execution wakeup or webhook; retries are idempotent.
It does not confirm that the prompt was pasted or that work started.

### Session-local reply hints

MCP follows only tickets opened with `get_item` or `get_next_item` or addressed by `ask_question` or `request_session_handoff`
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
When a managed execution blocks or acknowledges a stop, a ticket in the `started`
state group returns to the first nonblocking `unstarted` state in project order.
Custom column names and tickets already in other state groups are preserved.
Archived tickets and projects retain their immutable ticket content while the
execution can still record a stop or recovery block.
A recovery block also returns the ticket to this queue, but still requires human
recovery before another worker can claim it. A stop request keeps its current
state until acknowledged. If the project has no eligible queue state, stopping
and recovery still take effect and record an `execution.queue_state_missing`
event; restore an eligible project state before resuming work.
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
