# Delivery

WHEN TO USE: Verifying and recording completed work or a later delivery action.

## Steps
1. Verify the agreed behavior with checks appropriate to the change; record outcomes and any skipped checks with reasons.
2. Before marking done, use `comment_item(ref="DEMO-1", body_md="Implemented validation in the form. Targeted check passed; no deployment performed.")` and identify affected files and results in the actual note.
3. Once acceptance criteria and delivery are complete, use `set_state(ref="DEMO-1", state="done")`; if `human_test_by` is set, instead request done through `update_item` with concrete `handover_md` test steps and stop while `human_test_pending`.
4. Record actual commit IDs and deployment or restart outcomes on every affected ticket, including closed ones; keep closed tickets closed for delivery details alone. Read each ticket after its final update.

## Pitfalls and completion
Do not claim unrun checks or an unconfirmed deployment. Inactive unfinished work belongs in todo with its next step and owner. Report the confirmed state and any failed readback.
