# Memory

WHEN TO USE: Loading relevant project knowledge or maintaining durable Hindsight sources.

## Steps
1. Use `load_memory(project="DEMO", ticket_ref="DEMO-1")` or `load_memory(project="DEMO", query="validation")`. Project recall includes authorized project and global sources; without a project the scope is global.
2. Inspect sources with `list_memory_pages(project="DEMO")` and `get_memory_page(slug="validation", project="DEMO")`. Apply project and ticket guardrails as binding instructions.
3. For durable knowledge use `set_memory(slug="validation", title="Validation", body_md="Documented rule.", project="DEMO")` when authorized. Global or protected changes require human approval; queued writes become recallable after delivery.

## Pitfalls and completion
Hindsight is the knowledge source; there is no local fallback when it is unavailable. Memory does not override current assignment, permissions or execution restrictions. Check the source, scope and any update date when applying recalled knowledge. A stale recall notice signals that the underlying source changed. The text shown comes from the current source.

`verified` confirms that the saved page was read back with the requested title and body. For `unverified`, use `get_memory_page` for the same scope and slug to check delivery before considering another write. `pending` awaits human approval.

Before work read all `applicable_guardrails`. If a webhook requires `guardrails_fetch`, fetch the referenced ticket first and stop if unavailable. Use `propose_guardrail` for a proposal and retain the separate rule ref. Only a human can activate, edit or lift a rule.
