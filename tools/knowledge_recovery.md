# Knowledge recovery rehearsal

Use a disposable installation and synthetic data. Keep the source, provider,
and target copy isolated. This tool opens only a private workspace containing
a stopped target named `trial.sqlite3`, uses loopback HTTP for read-only
source verification, and has no deployment or provider-write operation.

1. Reconcile deliveries on the disposable legacy source with its normal wiki
   and ticket workers. Include orphan deletes, moved or reopened tickets,
   failed deliveries and pending proposals. Resolve pending proposals through
   the existing human review flow. Wait for provider operations to settle.
2. Pause writers on the app and the provider, including dashboard edits and
   delivery workers, and keep the sources readable. Create a fresh archive
   using [the archive tool](knowledge_archive.md). Its inventory and quiet
   window evidence must describe this same freeze. Place a consistent copy of
   the source database at `source.sqlite3` in an owner-only workspace outside
   Git. Run `uv run python tools/serve_knowledge_archive.py /private/source`
   with the matching legacy provider configuration when needed. This dedicated
   copy migrates to the transfer schema on startup, binds to loopback, serves
   GET/HEAD and starts no delivery or AI workers. With the source reader
   stopped, make a consistent copy for `trial.sqlite3` if it needs the schema
   update. Restart only the archive source reader and point the export and
   recovery source URLs to it. Keep the untouched backup and the archive
   outside the target.
3. Save an owner-only `review.json` in the workspace with the independently
   verified installation label, provider tenant, and final manifest SHA-256.
   The final check also requires the source read credential to be valid on
   the copied installation. Use a disposable credential in
   `HEGEMONE_TRIAL_API_KEY` and, when needed, the fixture provider credential
   in `HEGEMONE_TRIAL_PROVIDER_KEY`. Use the source and provider ports for this
   fixture. The workspace must have mode 0700 and the DB and review file mode
   0600. The evidence and policy passed at recovery must match the final archive.

```json
{
  "installation": "demo",
  "tenant": "fixture",
  "manifest_sha256": "<64 lowercase hexadecimal characters>",
  "writers_paused": true,
  "reviews": []
}
```

Record one decision for each manifest record with disposition `review`, using
its full `source_key`, an `action`, and a nonempty `reason`. Use `archive` for
a provider-only record that stays in the corresponding restricted archive.
Use `keep_local` for a managed metadata conflict if the original bytes match
the existing SQLite body or its compacted digest. A human can select
`accept_dashboard` for a changed current page. Supply its
`previous_body_sha256` and keep the provider representation privately. The
previous digest must match an archived revision of the same page. This uses
the approved body under the existing local metadata and preserves the
original revision IDs and authors. If prior bytes are unavailable, resolve
the exception at the source with verified backups and export again.

Missing originals, unresolved reviews, changed scopes, mismatched slugs or
IDs, outstanding deliveries and inaccessible sources block activation.
Resolve a slug collision explicitly in the source or use a fresh copy. A
removed source that still exists in the target also requires reconciliation
before retrying. The workflow never imports ticket snapshots or turns
derived material into rules. The private report associates eligible ticket
copies with current ticket references and accounts for ineligible copies
without importing their text.

```sh
uv run python tools/recover_knowledge.py /private/trial rehearse /private/fixture-archive \
  --source http://127.0.0.1:8081 --provider http://127.0.0.1:8082 \
  --policy /private/policy.json --local-evidence /private/evidence.json
uv run python tools/recover_knowledge.py /private/trial activate /private/fixture-archive \
  --source http://127.0.0.1:8081 --provider http://127.0.0.1:8082 \
  --policy /private/policy.json --local-evidence /private/evidence.json
```

Omit `--provider` for a provider-free source with absence evidence. The
rehearsal rolls back the database transaction. Review
`recovery-report.json` privately with the archive before activation. Activation
uses the same validation, including a fresh comparison of project scope,
source records, dispositions and digests under the target write lock. Hydration,
the storage mode and the transfer record commit together. Retrying a completed
activation reconstructs the report from the transaction record. An interrupted
transaction leaves the previous mode and source rows. The final cross-service
read depends on an actual writer freeze. The CLI checks the operator assertion
and rereads the source but has no control over either source's dashboard or
writers.

## Return exercise

Start the activated copy with Hindsight disabled. Use the normal app reads to
compare page identities, links, authors, protection, scoped access and revision
bodies. Stop the application before each mode change.

```sh
uv run python tools/recover_knowledge.py /private/trial return-offline
uv run python tools/recover_knowledge.py /private/trial resume-local
```

The first command restores the legacy storage mode for an offline read
exercise and retains the hydrated bodies. The copy refuses to start in this
phase with Hindsight configured. Inspect the pages before releasing any test
writers. The second command selects local storage again. Repeat after a
fictional local edit to check that the new body and history survive both
switches. Both commands keep the same database and require no provider.
Remote writes and legacy provider recall are outside this exercise. Returning
authority to an upstream provider after local writes would require a separately
reviewed reverse transfer.
