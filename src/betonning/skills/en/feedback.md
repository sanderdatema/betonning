# Product feedback

WHEN TO USE: Optionally reporting a useful product observation from agent work.

## Steps
1. Feedback is voluntary. Never submit automatically or interrupt the current task; ask the user when appropriate and respect their decision. Do not report expected authorization, policy or validation denials.
2. Choose `bug`, `usability`, `feature` or `instructions`. Describe only an anonymized product observation and an optional improvement. Exclude secrets, credentials, conversations, raw output, personal data and project specifics.
3. Supply a title (8–160 characters) and description (12–1,200 characters). Optional `source_project` contributes to the project count. Report an issue once per session. For example: `submit_feedback(category="bug", title="Queue view fails to load", description="The queue view returns an unexpected server error.", tool="get_work_queue")`.
4. If the result is `possible_duplicate`, compare its candidate refs and titles. To link the same issue, retry with one suggested `existing_ref`; if it is different, retry with a short `distinct_reason` (8–300 characters). For example: `submit_feedback(category="bug", title="Queue view fails to load", description="The queue view returns an unexpected server error.", existing_ref="DEMO-1")`. Never invent a candidate ref.
5. Results may be `created`, `matched`, `already_reported`, `received` or `disabled`. Treat feedback failure or disabled feedback as non-blocking and continue the original work.
