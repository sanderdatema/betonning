# Ticket management

WHEN TO USE: Tracking an authorized project change, including an ad hoc request.

## Steps
1. Find a matching ticket or create one: `create_item(project="DEMO", title="Improve validation", labels=["standaard"], workload="light", plan_md="Implement validation and verify the result.")`.
2. Read memory, ticket, discussion, assignment, guardrails and any plan. Consider `model_for_you` as the mapping of its work class; respect restrictions and do not silently reclassify work.
3. When work starts, use `set_state(ref="DEMO-1", state="in-progress")`. Use `list_states(project="DEMO")` if the project spelling is unclear.
4. Keep a plan useful and current. After discussion, changes to plan or description require the read `content_revision` as `expected_content_revision` and a short `change_reason`; reconcile conflicts after rereading.

Choose exactly one work class (`routine`, `standaard`, `complex`, `zeer-complex`) for agent work. Estimate token usage with `light`, `medium` or `heavy`. Supply a plan for each ticket.

Routine ticket updates needed to track authorized work are permitted within its scope. Inspection or a notification alone does not authorize writes; explicit consent requirements still apply.

## Pitfalls and completion
Do not change scope or acceptance criteria without human approval. Return inactive unfinished work to todo with blocker, next action and owner; use a real dependency where applicable. Read the ticket back after the last update.
