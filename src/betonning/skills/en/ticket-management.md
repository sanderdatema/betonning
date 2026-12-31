# Ticket management

WHEN TO USE: Tracking an authorized project change, including an ad hoc request.

## Steps
1. Find a matching ticket or create one: `create_item(project="DEMO", title="Improve validation", labels=["standaard"], workload="light", plan_md="Implement validation and verify the result.")`.
2. Use `get_work_context` for the ticket, discussion, assignment, guardrails, plans and stop conditions. Use `load_memory` for deeper recall. Consider `model_for_you` as the mapping of its work class; respect restrictions and do not silently reclassify work.
3. Start authorized work with `start_work` and the reviewed context revision. Confirm the saved state in its response. Use `set_state` as a fallback and `list_states(project="DEMO")` if the project spelling is unclear.
4. Keep a plan useful and current. After discussion, changes to plan or description require the read `content_revision` as `expected_content_revision` and a short `change_reason`; reconcile conflicts after rereading.

Choose exactly one work class (`routine`, `standaard`, `complex`, `zeer-complex`) for agent work. Estimate token usage with `light`, `medium` or `heavy`. Supply a plan for each ticket.

Routine ticket updates needed to track authorized work are permitted within its scope. Inspection or a notification alone does not authorize writes; explicit consent requirements still apply.

## Pitfalls and completion
Do not change scope or acceptance criteria without human approval. Return inactive unfinished work to todo with blocker, next action and owner; use a real dependency where applicable. Use the confirmation and reread rules in `delivery` when finishing.
