# Product feedback

WHEN TO USE: Optionally reporting a useful product observation from agent work.

## Steps

Before submitting, identify any concrete source tickets that help verify the
observation. Name the refs and ask the user whether to attach them. Combine this
with any request to approve sending the feedback. Pass the approved refs in
`source_refs` with `source_refs_consent=true`. If approval is declined, send
the authorized feedback without refs. Readers only see refs they can access.
Keep source ticket content out of the report.

For the same issue, use `existing_ref`. If you have a genuinely new anonymized
example or observation, pass it as `additional_evidence` to add a comment to
that ticket. Otherwise omit the field and the report count is updated. Check
`evidence_saved` before telling the user a comment was added.

1. Feedback is voluntary. Never submit automatically or interrupt the current task; ask the user when appropriate and respect their decision. Do not report expected authorization, policy or validation denials.
2. Before reporting, call `list_feedback()`. Compare symptoms and impact even when wording differs. Follow `list_feedback(offset=next_offset)` while another page exists. If unsure, inspect a candidate via `get_item`. For the same issue pass its ref as `existing_ref` to `submit_feedback`. Do not create a second ticket or reopen closed work. For `restricted`, omit the ref and rely on server checks. Stop on `disabled`.
3. Choose `bug`, `usability`, `feature` or `instructions`. Describe only an anonymized product observation and an optional improvement. Exclude secrets, credentials, conversations, raw output, personal data and project specifics.
4. Supply a title (8–160 characters) and description (12–1,200 characters). Optional `source_project` contributes to the project count. Report an issue once per session. For example: `submit_feedback(category="bug", title="Queue view fails to load", description="The queue view returns an unexpected server error.", tool="get_work_queue")`.
5. If the result is `possible_duplicate`, compare its candidate refs and titles. To link the same issue, retry with one suggested `existing_ref`; if it is different, retry with a short `distinct_reason` (8–300 characters). For example: `submit_feedback(category="bug", title="Queue view fails to load", description="The queue view returns an unexpected server error.", existing_ref="DEMO-1")`. Never invent a candidate ref.
6. Results may be `created`, `matched`, `already_reported`, `received` or `disabled`. Treat feedback failure or disabled feedback as non-blocking and continue the original work.
