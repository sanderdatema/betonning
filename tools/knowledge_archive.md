# Private knowledge archive

Run the one-time archiver against the source release, with its original
`wiki-migration/export` route and an authorized [Hindsight 1.3.0 API](https://github.com/hindsightai/hindsight/blob/v1.3.0/hindsight-docs/static/openapi.json). The tool
only makes GET requests. It uses the same unrestricted Betonning read
credential as `migrate_wiki.py export`. Supply the Hindsight credential through
`HEGEMONE_HINDSIGHT_API_KEY`. Use HTTPS or a loopback tunnel for each origin.

```sh
uv run python tools/archive_knowledge.py export \
  /private/example-archive --source https://app.example.org \
  --provider https://memory.example.org --policy /private/example-policy.json \
  --local-evidence /private/example-delivery.json
uv run python tools/archive_knowledge.py verify /private/example-archive
```

Choose an empty directory outside Git. The tool creates it with owner-only
access and refuses an existing directory accessible to other users. Treat the
archive and the private inputs as sensitive. The two origin URLs, credentials,
HTTP error bodies and document text are kept out of the manifest and CLI output.
Run a separate export for each installation and provider tenant. Keep that
tenant's credential and scope review with the corresponding private evidence.
For an installation without a provider, omit `--provider`, use an empty bank
list, and record provider absence in the delivery evidence.

## Source and authorization policy

Create the policy privately using stable installation and tenant labels. List
only banks whose tenant, project ownership and access have been independently
verified. Bank names alone do not prove ownership. If the application has
managed records, include a current managed document as an anchor. The archiver
checks that the credential returns the same scoped document, reconstructed
body and metadata. For an external-only provider, verify tenant identity and
prove the credential cannot read a known excluded source before collecting
data. An unlisted bank is accounted for by ID and its contents are skipped.

```json
{
  "installation": "demo",
  "tenant": "fixture",
  "banks": [
    {
      "family": "memory_bank",
      "id": "hegemone-project-10",
      "scope": "project",
      "project_id": 10,
      "anchor": "page-1"
    }
  ],
  "approve": [["memory_bank", "hegemone-project-10", "document", "external-source"]],
  "exclude": [["betonning", "", "page", "12", "deleted"]]
}
```

Use scope `global`, `global_history`, `project` or `project_history`. Global
scopes use a null project ID. The other bank family is `knowledge_bank`. An
approval records that a specific provider source and its dependencies are
currently permitted and its origin has been checked. An exclusion uses the
same record key followed by `deleted` or `access_revoked`. Supply applicable
deletions and access decisions from the source owners before each run. Include
provider keys for any external representation, plus dependent records whose
source links the API cannot expose. Never use an older snapshot as a data source.
Keep earlier archives under the installation's separate deletion and retention
procedure. Changing the policy on resume discards staged payloads.

A companion evidence file records the authorized operator's quiet-window and
local delivery check. The legacy wiki-export route cannot see orphan outbox
deletes, all ticket delivery generations or proposals that the human API cannot
enumerate. Supply counts from an authorized application or operational check.
Keep its underlying evidence separately and retain the same evidence ID for
the same quiet window. The tool validates the file's shape and installation
and reads it in both passes. The assertion is operator-provided.

```json
{
  "installation": "demo",
  "sources_quiesced": true,
  "provider_absent": false,
  "evidence_id": "fixture-baseline",
  "counts": {"wiki_outbox": 0, "ticket_deliveries": 0, "pending_proposals": 0}
}
```

Count outstanding and failed work. An absent, invalid or nonempty proof blocks
readiness. For known pending proposals the tool also reads the existing
human-authorized proposal routes and reconciles the count before saving any
proposal text for review. Truncated, forbidden or archived proposals the
existing API cannot read remain explicit coverage gaps.

## Reading and transferring

Open `manifest.json` offline and filter `records` by `scope`, `project_id`,
`record_type` or `source_key`. The latter contains bank family, bank ID, source
kind and original ID. The installation and tenant at the root qualify all keys
and references. Compare `collections` with the expected source inventory.
Per-scope counts include the disposition of each observed record. A failed
scope has an error entry and cannot be inferred empty. `errors.json` repeats
the manifest's fixed error codes without HTTP bodies.

Follow each entry's `files` paths under `payloads/`. Markdown is exact UTF-8
body text, JSON holds associated metadata, and BIN holds original file or
attachment bytes. `review/` has the same owner-only access as the rest of the
archive and must stay outside any automatic import. `manifest.sha256` hashes
the exact UTF-8 manifest bytes, and per-file SHA-256 digests cover the exact
payload bytes. The record digest is independent of page size. The full
manifest also records the page counts observed during the scans. JSON emitted by this format uses sorted keys, two-space
indentation and a terminal LF. The digest checks detect changes and missing
files. Preserve the manifest digest separately when provenance of the archive
itself must be independently established.

- A Betonning `page` or `revision` with disposition `original` is eligible for
  lossless transfer after source authorization, parent and digest checks in
  the recovery workflow. Recreate an existing wiki migration row from its
  JSON, adding `body_md` decoded directly from its Markdown bytes. Retain the
  manifest scope and project in its outer entry, with `history: true` only for
  revisions. The linked provider record records the origin and retains
  provider-side metadata. With a provider present, only exact agreement of the
  two representations makes a row eligible. A provider-free installation uses
  its local bulk response and requires evidence that no provider was configured.
- Provider originals, unique evidence and unapproved review items remain
  separate. Evidence retains source IDs, time metadata when supplied and
  available history event metadata. Older provider observation/model text
  may contain deleted evidence and is omitted. Document events do not prove
  availability of historical source bytes. Available original managed
  revision bodies are exported separately in full.
- Rebuild chunks, passages and ordinary unedited facts from authorized
  originals. Rebuild ticket snapshots from current authorized tickets and
  comments. Archived ticket copies are accounted for by ID without copying
  their text. Missing or inaccessible upstream originals block readiness.
  An unapproved or unverifiable source remains in review, where a body is
  kept only within the authorized bank and when available policy and source
  links allow it.

Resume an interrupted run by repeating the command with the same directory.
The tool rereads the source and reuses a staged payload only when its byte
digest matches the fresh record. It discards stale payloads and recomputes
coverage and digests in a second pass. Quiesce source writes and delivery for
final use because two equal reads are evidence of stability rather than a
transactional snapshot of two independent APIs. Some upstream detail
responses return an entire file, page tree or provider history without
pagination. Size the host for the largest such response.

A source change between passes discards staged payloads and leaves a diagnostic
in `errors.json`. An unchanged but incomplete read leaves an unsealed directory,
with any safe staged records described in `progress.json`. A stable archive
can be sealed with status `blocked` when it contains review items or delivery
issues. A sealed archive is immutable to this exporter. Use a new directory
after resolving a sealed archive's issues. Offline verification and export
return 0 for `verified`, 2 for `blocked`, and 1 for an incomplete or invalid
archive. Export interrupted by the operator returns 130.
