# Delivery

WHEN TO USE: Verifying and recording completed work or a later delivery action.

## Steps
1. Verify the agreed behavior with checks appropriate to the change; record outcomes and any skipped checks with reasons.
2. Once delivered, use `complete_work` where available and permitted. Include the result, files and checks. Reuse the same idempotency key on retry. For a human test, supply concrete steps in `handover_md`. Inspect the saved result and stop while `human_test_pending`.
3. With separate tools, record the result, files and checks using `comment_item` before `set_state` to done. For `human_test_by`, request done through `update_item` with `handover_md` and wait for approval.
4. Record actual commits and restart or rollout outcomes on every affected ticket. For a local commit without rollout, call `record_delivery(request_id="local-commit-1", refs=["DEMO-1"], commit="<full commit hash>", environments=[])`; this records a skipped rollout, not a deployment. Use a unique request ID and reuse it for retries. Use `record_delivery` for rollouts and `list_deliveries` to verify the commit and any environment checks. Keep closed tickets closed. Read each ticket after its final update.

Record each evaluation finding with `record_finding` and a stable request_id. Before completion, check `list_evaluations` with status open and report outstanding findings. A human decides the follow-up. Converted tickets await release in the backlog.

## Pitfalls and completion
Do not claim unrun checks or an unconfirmed deployment. Inactive unfinished work belongs in todo with its next step and owner. Report the confirmed state and any failed readback.
