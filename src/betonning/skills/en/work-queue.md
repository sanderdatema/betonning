# Work queue

WHEN TO USE: Selecting the next ticket in an authorized project sequence.

## Steps
1. Inspect `get_work_queue(project="DEMO")` for ready work, prerequisites, human handoffs and cycles; counts cover the full project.
2. Read `get_next_item(project="DEMO")`, its reason, plan, guardrails and dependency states. Check current assignment and discussion before starting.
3. Start only within the agreed scope and set the ticket in progress when authorized work begins. Refresh the queue after each completion.

When a human has approved a work package, use `get_work_package` to recheck its selection, expiry, exclusions and stop conditions. Use `list_project_decisions` to check the scope and reason for a pause. Only perform preparation explicitly authorized for a blocked ticket.

## Pitfalls and completion
Both calls are read-only and neither claims work. `parallel_possible` reflects recorded hard dependencies only: check shared files and conflicts yourself. Stop when `item` is null, scope is complete or human input is needed; do not promote backlog automatically.
