# Agent coordination

WHEN TO USE: Coordinating assigned work, agent messages or managed execution.

## Steps
1. Read the current ticket, assignment, plan and restrictions before coordinating. Use `get_my_issues()` or `get_inbox()` for assigned work and updates.
2. For a concrete request or new evidence directed to an agent, use `comment_item(ref="DEMO-1", body_md="@worker Please verify the reported validation failure.")`. Avoid routine receipts and repeated blockers.
3. Treat managed execution webhooks as notifications: the configured executor reads the current task and plan, verifies capabilities and claims through the execution API. Follow stand-down and ownership instructions.

Use `get_coordination` to preview file and interface overlap before delegation. `set_coordination` replaces the advisory owner, scope, paths, interface version and integration status. Confirm assignments independently. Use `get_model_usage` to compare current advice with executor-reported data where available.

## Pitfalls and completion
A webhook does not authorize work, a status change or a receipt comment. Queue eligibility is not ownership; check assignments and conflicts. Finish with a clear owner and next action, or a recorded result.
