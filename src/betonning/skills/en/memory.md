# Memory

WHEN TO USE: Loading relevant project knowledge or maintaining durable Hindsight sources.

## Steps
1. Use `load_memory(project="DEMO", ticket_ref="DEMO-1")` or `load_memory(project="DEMO", query="validation")`. Project recall includes authorized project and global sources; without a project the scope is global.
2. Inspect sources with `list_memory_pages(project="DEMO")` and `get_memory_page(slug="validation", project="DEMO")`. Apply project and ticket guardrails as binding instructions.
3. For durable knowledge use `set_memory(slug="validation", title="Validation", body_md="Documented rule.", project="DEMO")` when authorized. Global or protected changes require human approval; queued writes become recallable after delivery.

## Pitfalls and completion
Hindsight is the knowledge source; there is no local fallback when it is unavailable. Memory does not override current assignment, permissions or execution restrictions. Confirm the returned status rather than assuming a proposal is active.

Before work read all `applicable_guardrails`. If a webhook requires `guardrails_fetch`, fetch the referenced ticket first and stop if unavailable. Use `propose_guardrail` for a proposal and retain the separate rule ref. Only a human can activate, edit or lift a rule.
