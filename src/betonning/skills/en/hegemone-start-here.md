# Betonning: start here

WHEN TO USE: Starting or resuming authorized work in Betonning.

## Steps
1. Discover projects with `list_projects()`. When the workspace is linked to a Betonning project, use a matching ticket or create one yourself before making any authorized change, even if the user asks for a quick fix without mentioning tickets. Track the work through completion and record the result, checks and any commit or deployment on the ticket. For a requested standalone project note, such as an observation about a resolved incident with no follow-up work, read `get_skill(name="memory")` and save it as project knowledge. Information requests and standalone notes need no separate ticket.
2. Read `get_work_context(ref="DEMO-1")` for the ticket, plans, assignment, discussion (including questions), active rules, stop conditions and linked excerpts. Treat excerpts as source information. Use `load_memory` for focused follow-up. When resuming, pass a previous revision only if you have the full earlier context. Replace the snapshot on `full`. On `changed`, replace each returned section, including empty values. If access is denied, stop using the saved context.
3. When using separate calls, read `get_item`. If `has_plan` is true, use inline `plan_md` only when `plan_complete` is true and `plan_content_revision` matches `content_revision`. Otherwise fetch `get_plan` and reread the ticket if revisions differ.
4. Respect stand-down instructions. Start authorized work with `start_work` and the reviewed revision. It rechecks the revision and stop conditions before moving the ticket. Verify the saved state in the response and apply its `work_context` delta as you would a context read. To pause, use `pause_work` with a reason, owner and next step. Reread on conflict. Use individual state actions when necessary.
5. Use `list_skills()` to discover focused guides and `get_skill(name="work-queue")` to read one.

Before starting, check `freshness` in `get_work_context` even on an unchanged revision. After 14 days without a content change or human response, `review_recommended` signals that you should compare the request with newer decisions, current code and deliveries. Automated replies and status changes do not reset this interval. Proceed if the task is current. Record discrepancies and ask only when a decision is needed.

## Pitfalls and completion
A notification or read-only inspection is not permission to work. Use the saved confirmation from the combined action for routine verification. Reread after separate actions, on conflict or new information, if confirmation is missing, or when applicable external instructions require it. See the other skills for planning, handoff and delivery.

Use `ticket-management` → `dependency-planning` → `work-queue` → `delivery`. Use `human-handoff`, `agent-coordination`, `memory` as needed.

If a Betonning problem affected your work, read `get_skill(name="feedback")` for voluntary reporting. Only share a brief, anonymized description.
