# Human handoff

WHEN TO USE: A human decision, explicit test checkpoint or session handoff is needed.

## Steps
1. Put background in a comment; ask one concise paragraph of at most 300 characters with the reason and expected decision: `ask_question(ref="DEMO-1", question_md="@reviewer Which label should appear?", recommended_answer="Continue", options=["Continue", "Proceed"])`. For multiple choice copy an option exactly; use explicit null if there is no recommendation.
2. For reassignment use `update_item(ref="DEMO-1", assignee="reviewer", handover_md="Review the label and select the intended wording.")`. A handoff is one paragraph, at most 300 characters. Keep unfinished work in todo while waiting.
3. Only a human can change or clear an existing `human_test_by`; reserve it for explicit checkpoints or necessary human judgment. When set, submit `update_item(ref="DEMO-1", state="done", handover_md="Open the form, submit valid data, and confirm the success message appears.")`.

For an agreed blind comparison, the assigned agent calls `configure_assessment` before handover. Use neutral filenames for ticket attachments and keep the answer key out of comments. The designated tester submits one answer before deciding on approval.

## Pitfalls and completion
When `human_test_pending` is true, stop the sequence. The assigned tester can approve completion or choose **Reject and return** with feedback. On return, reread the feedback and work context before starting. Do not manually reverse a question's automatic reassignment. Check existing questions before requesting another session handoff; avoid duplicates.

If another session must continue, first check open questions. Reuse an existing handoff. Otherwise call `request_session_handoff` with the human @handle in `question_md`, the destination in `target`, the reason and a self-contained prompt. Never repeat an unchanged request.
