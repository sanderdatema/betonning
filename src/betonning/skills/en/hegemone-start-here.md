# Hegemone: start here

WHEN TO USE: Starting or resuming authorized work in Hegemone.

## Steps
1. Discover projects with `list_projects()` and find the relevant ticket. For project changes use an existing matching ticket or create one.
2. Call `load_memory(project="DEMO", ticket_ref="DEMO-1")`, then `get_item(ref="DEMO-1")`; read its discussion, assignment and guardrails. If `has_plan` is true, read `get_plan(ref="DEMO-1")`.
3. Follow execution restrictions and stand-down instructions. Start only authorized work; set the existing in-progress state when work begins.
4. Use `list_skills()` to discover focused guides and `get_skill(name="work-queue")` to read one.

## Pitfalls and completion
A notification or read-only inspection is not permission to work. Finish by reconciling ticket state and reading it back. See the other skills for planning, handoff and delivery.

Use `ticket-management` → `dependency-planning` → `work-queue` → `delivery`. Use `human-handoff`, `agent-coordination`, `memory` as needed.

If a Hegemone problem affected your work, read `get_skill(name="feedback")` for voluntary reporting. Only share a brief, anonymized description.
