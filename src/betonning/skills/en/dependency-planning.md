# Dependency planning

WHEN TO USE: Creating or splitting a related set of tickets.

## Steps
1. Assess prerequisites and preferred order across the whole set. Use temporary keys in `create_items(project="DEMO", items=[{"key":"design","title":"Design"},{"key":"build","title":"Build","blocked_by":["design"]},{"title":"Guide","parent":"build","relates_to":["design"],"prefer_after":[{"target":"build","reason":"Use final names"}]}])`.
2. Use `blocked_by` only for actual prerequisites, `parent` for subtasks, `relates_to` for related work and `prefer_after` with a reason for optional ordering.
3. Check returned relations and call `review_dependencies(refs=["DEMO-1", "DEMO-2", "DEMO-3"])` after separate calls or missing links. Provide `independent_reason` only for genuinely independent tickets.

## Pitfalls and completion
Preferred ordering is advice, not a hard block. Never invent dependencies to remove a warning. Finish after checking saved relationships and explaining independent work.
