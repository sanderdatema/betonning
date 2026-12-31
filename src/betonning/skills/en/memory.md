# Memory

WHEN TO USE: Loading relevant project knowledge or maintaining durable knowledge sources, or recording a requested project note.

## Steps
1. Use `get_work_context` to start or resume a task. For deeper or standalone recall, use `load_memory(project="DEMO", ticket_ref="DEMO-1")` or `load_memory(project="DEMO", query="validation")`. Project recall includes authorized project and global sources. Without a project the scope is global.
2. Inspect sources with `list_memory_pages(project="DEMO")` and `get_memory_page(slug="validation", project="DEMO")`. Apply project and ticket guardrails as binding instructions.
3. For durable knowledge use `set_memory(slug="validation", title="Validation", body_md="Documented rule.", project="DEMO")` when authorized. Agent changes to global or protected knowledge require human approval. Approved local changes are available immediately.

When someone asks only to record a project observation and no follow-up work is needed, save it with `set_memory` in that project. For a resolved incident, record what happened, when, the affected system and the known outcome. If the note only concerns an existing ticket, add a comment there. Track follow-up work on a suitable ticket.

## Pitfalls and completion
Knowledge is stored locally. Memory does not override current assignment, permissions or execution restrictions. Check the source, scope and update date when applying recalled knowledge.

Local recall matches words in the sources. If a standalone query about a ticket returns no evidence, search with `list_items(project=..., query=...)` using the known project and a short term from the question or the original ticket wording. Read the matching ticket and relevant linked tickets to verify the current outcome. If the search still gives no match, ask for the original reference or wording.

`verified` confirms that the saved page was read back with the requested title and body. For `unverified`, use `get_memory_page` for the same scope and slug to check the stored content before considering another write. `pending` awaits human approval.

Before work read all `applicable_guardrails`. If a webhook requires `guardrails_fetch`, fetch the referenced ticket first and stop if unavailable. Use `propose_guardrail` for a proposal and retain the separate rule ref. Only a human can activate, edit or lift a rule.
