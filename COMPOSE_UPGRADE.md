# Upgrade an existing Docker Compose installation to 1.0.0

Start here if you already have Betonning data. Version 0.2.0 runs Hindsight
1.3.0 with PostgreSQL alongside the application. In 1.0.0, SQLite stores the
approved wiki pages and revisions. Migration 087 requires a verified transfer
for existing schemas 60–86, including installations that already have local
wiki bodies. A fresh database or schema below 60 can migrate directly after
preflight and backup. A database at schema 87 or later follows the instructions
for its own release. Keep the 0.2.0 installation available for a cold return.

## Quick route from stock 0.2.0

Open a local agent session and give it this request:

> Upgrade my existing local Betonning Docker Compose 0.2.0 to 1.0.0 using
> the Quick route in COMPOSE_UPGRADE.md from the v1.0.0 GitHub release.
> Keep my existing data and a working rollback. Ask me before stopping
> the old stack or switching me to the new one.

Fresh installations can go straight to [normal setup](README.md#local-container-installation).

For the agent, this route covers the stock Compose stack with embedded
Hindsight, original schema 83 and data managed by Betonning.
Use it after the owner confirms the downtime and that Hindsight was used
only by this installation, without direct dashboard edits, imports, or
unreconciled deletions or scope changes. Inspect the sources to determine
what is present.

1. Complete [preflight](#1-identify-the-running-stack-and-agree-on-the-window)
   and the [cold backup](#2-take-a-matching-cold-backup). Leave the old
   images and volumes intact. Download and verify the 1.0.0 source and the
   [pinned transfer asset](#3-obtain-the-pinned-transfer-source).
2. Start the isolated cold Hindsight reader using the
   [copy and loopback relay below](#start-the-cold-hindsight-api).
   Use the pinned image and the existing model runtime. Stop if the real
   API cannot read the restored copy.
3. In a separate shell, privately load the matching `HEGEMONE_MEDIA_SECRET`,
   `HEGEMONE_SETTINGS_SECRET` and an unrestricted read key for the old
   installation as `BETONNING_API_KEY`. If Hindsight has its own credential, use
   `HEGEMONE_HINDSIGHT_API_KEY`. Set `NEW_DIR` to the verified 1.0.0 source,
   `TRANSFER` to the extracted and verified transfer source, `APP_COPY` to
   the extracted app backup and `WORK` to a new private path outside Git.
   Run one preparation command after the owner confirms the stock source scope:

   ```bash
   uv run --project "$TRANSFER" --locked --extra mcp python \
     "$NEW_DIR/tools/prepare_compose_020.py" --transfer "$TRANSFER" \
     --app-copy "$APP_COPY" --provider http://127.0.0.1:18888 \
     --output "$WORK" --stock-sources-confirmed
   ```

   The command checks the copied database and both APIs, then uses the pinned
   exporter and recovery verifier to prepare a stopped replacement. When
   there are zero pages and revisions, there are no wiki payloads to export
   or import. The verifier still retains the provider inventory and receipt.
   When there is wiki content, the same command takes care of the export,
   matching managed records and their revisions, rehearsal and activation.
   Keep the private output as evidence. Stop on any failure, unknown sources
   or pending work. Use the full procedure below with the owner in those cases.
4. After success, set `REPLACEMENT_DATA="$WORK/replacement"` and follow
   [start and check](#5-start-and-check-the-isolated-replacement) in a new
   Compose project, starting at its replacement commands. Check the existing
   account, settings, ticket and attachment data, plus a page and revision if
   present. Ask the owner before reopening writes or switching access.
   The [cold return](#6-return-to-the-old-release-if-needed) still uses the
   matching old images, configuration and original data.

## 1. Identify the running stack and agree on the window

Use the owner's Docker context and the exact project, Compose files in their
original order, project directory and env files. The commands below use Bash
and the stock service names. Adapt the file paths and project names to the
verified installation before running any commands.

```bash
docker context show
docker compose ls
old() {
  docker compose -p "$OLD_PROJECT" --project-directory "$OLD_DIR" \
    --env-file "$OLD_ENV" -f "$OLD_DIR/compose.yaml" "$@"
}
old config --quiet
old config --services
old config --volumes
old ps -a
app=$(old ps -q hegemone)
provider=$(old ps -q hindsight)
docker inspect --format '{{.Name}} {{.Config.Image}} {{.Image}} {{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}}; {{end}}' "$app" "$provider"
```

Record the old source commit or verified release archive, the running image
IDs, Compose project and actual mount sources. Compare the source and container
version with the owner's install record. A mutable tag such as
`hegemone:local` does not identify a build. On a stock 0.2.0 installation,
expect one container per service, application data at `/data`, Hindsight
PostgreSQL at `$HOME/.pg0` inside the Hindsight container and separate model caches. Inspect only
the application container when there is no Hindsight service. Stop if the
active revision, Docker context, database location, provider tenant or mounts
are ambiguous. A customized stack with bind mounts, external datastores or
shared volumes needs an owner-approved equivalent backup and restore plan.
Keep configuration and inventory private.

The owner approves the downtime, confirms who can write to the app and
Hindsight, and makes decisions on proposals, source rights and deletion or
access revocation. Check all projects, global scopes, archived records,
history and external originals before the freeze. Resolve failed or pending
deliveries and open proposals through the old application. If a necessary
source, exclusion or decision is unresolved, stop and keep using the old release.

## 2. Take a matching cold backup

Pause all clients and jobs that can write, including the Hindsight dashboard.
Let operations settle, record the scope and freeze, then stop the original
project. Keep its volumes and containers in place. Save the original Compose
files and all matching encryption, attachment and provider configuration in
the private backup. Preserve the actual images with local verified tags or
`docker image save` in the backup location. Keep any required model caches
available for recovery and retain the original app/provider network settings.

Example for the stock mounted volumes, using the already identified container
IDs and exact image IDs. Set `BACKUP` to a new private directory outside the
checkout. Check that the selected containers and all other writers to the
mounts have stopped before archiving.

```bash
umask 077
mkdir -m 700 "$BACKUP"
app_image=$(docker inspect --format '{{.Image}}' "$app")
provider_image=$(docker inspect --format '{{.Image}}' "$provider")
old stop
docker inspect --format '{{.Name}} {{.State.Running}} {{.State.ExitCode}}' "$app" "$provider"
docker run --rm --network none --volumes-from "$app:ro" --entrypoint tar \
  "$app_image" -C /data -cf - . > "$BACKUP/app.tar"
docker run --rm --network none --volumes-from "$provider:ro" --entrypoint /bin/sh \
  "$provider_image" -c 'exec tar -C "$HOME/.pg0" -cf - .' > "$BACKUP/hindsight.tar"
(cd "$BACKUP" && shasum -a 256 app.tar hindsight.tar > SHA256SUMS)
tar -tf "$BACKUP/app.tar"
tar -tf "$BACKUP/hindsight.tar"
```

For a provider-free installation omit the provider commands. Check that the
app archive contains `hegemone.db` and its attachments, and that the Hindsight
archive contains the expected PostgreSQL instance and `PG_VERSION`. Stop on
an unexpected exit, missing content, a failed command or an inconsistent
backup. Include any SQLite sidecars in the cold copy. On Linux, `sha256sum`
can replace `shasum -a 256`.

Extract the trusted app archive into a new private directory named by
`APP_COPY`. Read the schema from the copy. A schema 60–86 copy goes through
the transfer below. Do this before starting the candidate against any data.

```bash
mkdir -m 700 "$APP_COPY"
tar -xf "$BACKUP/app.tar" -C "$APP_COPY"
python3 - "$APP_COPY/hegemone.db" <<'PY'
import sqlite3
import sys
from pathlib import Path

path = Path(sys.argv[1]).resolve()
with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
    print("Schema:", db.execute("PRAGMA user_version").fetchone()[0])
PY
```

## 3. Obtain the pinned transfer source

On the [v1.0.0 GitHub release](https://github.com/sanderdatema/betonning/releases/tag/v1.0.0),
download the explicitly attached asset `knowledge-transfer-v1.tar.gz` and
the release's `SHA256SUMS`. GitHub also lists automatically generated source
archives for the app. Use the named transfer asset for this phase.

```bash
# From the private download directory on macOS or Linux.
printf '%s  %s\n' \
  033404570802f785073b9e2da6411b1125037b50e0cf3eccac604ea51aa12464 \
  knowledge-transfer-v1.tar.gz | shasum -a 256 -c -
gzip -dc knowledge-transfer-v1.tar.gz > knowledge-transfer-v1.tar
git get-tar-commit-id < knowledge-transfer-v1.tar
```

Check the same asset entry in the release checksums. The Git archive commit
must be `549456783a56b2102d207d039d48c4ed26d69d11`. Stop if the asset is
missing or either identity differs. Extract into a private work directory and
run `uv sync --locked --extra mcp` from the extracted transfer checkout. It
contains `tools/knowledge_archive.md` and `tools/knowledge_recovery.md`.
Review those instructions before supplying any credentials. Use the
application release separately for the Compose helper and replacement.

## 4. Read the sources and transfer onto a copy

### Start the cold Hindsight API

Use the cold backup to restore the matching Hindsight image into a disposable
Compose project with newly named volumes. An authorized read-only provider
endpoint in the same writer freeze also works if the owner has independently
verified the cold restore. Bind any reader to loopback and use the exact tenant.
The stock old stack publishes a dashboard port. The pinned archiver reads the
Hindsight data-plane API on port 8888.

For an embedded PostgreSQL cold copy, use Compose with support for the
`!reset` tag. The following override removes the provider's dependencies and published ports, and
disables its dashboard, worker and maintenance jobs. The worker setting alone
does not suspend consolidation scheduling. Use the exact matching provider runtime and
model cache. Set any additional model/runtime options required by this copy in
its private override. The example uses an internal Docker network and offline
model settings. If the stock stack needs its existing model caches to start the
reader, copy them with the same stopped-volume tar procedure. In the old
Hindsight container the cache mount is `$HOME/.cache/huggingface`; in the old
Ollama container it is `$HOME/.ollama`. Restore those archives into the new
project's corresponding empty volumes using the matching images. If Hindsight
requires Ollama, start it first with
`cold up -d --no-deps --no-build --pull never ollama` and check its configured
model with `cold exec -T ollama ollama list`. Leave `ollama-init` stopped.
If the matching runtime cannot initialize offline or the API
does not read the known current and history anchors, stop and keep the original
installation. Ask the owner for a verified cold reader. A health response,
database dump or synthetic HTTP endpoint does not establish that the real API
can export the original bytes.

```yaml
# cold-reader.yaml, used only with a new project and the old compose.yaml
services:
  hindsight:
    depends_on: !reset {}
    ports: !reset []
    environment:
      HINDSIGHT_ENABLE_CP: "false"
      HINDSIGHT_API_WORKER_ENABLED: "false"
      HINDSIGHT_API_CONSOLIDATION_RECONCILE_INTERVAL_SECONDS: "0"
      HINDSIGHT_API_MENTAL_MODEL_REFRESH_TICK_SECONDS: "0"
      HINDSIGHT_API_RETENTION_SWEEP_INTERVAL_SECONDS: "0"
      HINDSIGHT_API_OPERATION_CLEANUP_INTERVAL_SECONDS: "0"
      HINDSIGHT_API_ATTACHMENT_SWEEP_INTERVAL_SECONDS: "0"
      HF_HUB_OFFLINE: "1"
      TRANSFORMERS_OFFLINE: "1"
    healthcheck:
      test: ["CMD", "python3", "-m", "hindsight_api.http_probe", "http://127.0.0.1:8888/health", "3"]
networks:
  default:
    internal: true
```

```bash
cold() {
  docker compose -p "$COLD_PROJECT" --env-file "$COLD_ENV" \
    -f "$OLD_DIR/compose.yaml" -f "$COLD_OVERRIDE" "$@"
}
cold config --quiet
# Verify the resolved provider image still matches the recorded old image
# and verify that the resolved volume is new before creating anything.
cold config --images
cold up --no-start --no-deps --no-build --pull never hindsight
cold_cid=$(cold ps -aq hindsight)
docker inspect --format '{{.Image}} {{range .Mounts}}{{.Name}} -> {{.Destination}}; {{end}}' "$cold_cid"
# Check the image ID and confirm that the mounted data volume is the new one.
cold run --rm --no-deps --pull never -T --entrypoint /bin/sh hindsight \
  -c 'exec tar -C "$HOME/.pg0" -xf - --no-same-owner' < "$BACKUP/hindsight.tar"
cold up -d --no-deps --no-build --pull never hindsight
docker exec "$(cold ps -q hindsight)" python3 -m hindsight_api.http_probe \
  http://127.0.0.1:8888/health 3
# Run in a separate terminal with the same Docker context and shell variables.
python3 "$NEW_DIR/tools/compose_knowledge_reader.py" "$(cold ps -q hindsight)"
```

The relay on `127.0.0.1:18888` forwards GET requests to the real API inside
the verified container. Keep it open only during the reads. Other processes
on the same laptop can reach loopback. On a shared laptop, use an API credential
and obtain the owner's approval before opening the relay.

If you are following the [quick route](#quick-route-from-stock-020), return to
its preparation command now.

### Prepare a reviewed transfer

Create independent owner-only source and trial directories. Copy the SQLite
database and any cold sidecars into the source directory, renaming them to
`source.sqlite3`, `source.sqlite3-wal` and `source.sqlite3-shm` as applicable.
Point `HEGEMONE_ATTACHMENTS_DIR` at the copied attachments directory. Provide
the matching `HEGEMONE_MEDIA_SECRET` and `HEGEMONE_SETTINGS_SECRET` as used by
the old app. Set the source reader's `HEGEMONE_HINDSIGHT_URL` to the relay URL and, if required,
supply its matching provider credential. Run the pinned
`uv run python tools/serve_knowledge_archive.py "$SOURCE"`. It uses loopback
port 8081, upgrades only the source copy to schema 86 and runs no delivery
workers. Stop it, then use a consistent SQLite copy of the resulting schema
86 database for `$TRIAL/trial.sqlite3`. Preserve the source and trial as
separate paths. Restart the pinned source reader for the export.

Use the pinned archive guide to create the private policy and evidence files
from this quiet window. The owner verifies the banks, current page and
revision anchors, dispositions for deletions and revocations, all original
sources and unresolved work. Count outstanding wiki outbox, ticket deliveries
and proposals, including failed, orphaned or inaccessible entries. If the
available API cannot account for them, request an authorized operator check.
Use the provider-absence route only when absence is verified. For the
provider-free route leave the Hindsight URL unset and omit `--provider` below.

Use the existing unrestricted application read credential via
`BETONNING_API_KEY` and `HEGEMONE_TRIAL_API_KEY`, and the corresponding
provider credentials via `HEGEMONE_HINDSIGHT_API_KEY` and
`HEGEMONE_TRIAL_PROVIDER_KEY` where needed. Load them using the owner's private
workflow and keep them out of terminal transcripts and command arguments.

```bash
# From the extracted transfer source. ARCHIVE is a fresh private destination.
source_args=(--source http://127.0.0.1:8081 --provider http://127.0.0.1:18888
             --policy "$POLICY" --local-evidence "$EVIDENCE")
uv run python tools/archive_knowledge.py export "$ARCHIVE" "${source_args[@]}"
uv run python tools/archive_knowledge.py verify "$ARCHIVE"
# Save TRIAL/review.json using the independently verified manifest digest and
# the owner's review decisions as described in tools/knowledge_recovery.md.
uv run python tools/recover_knowledge.py "$TRIAL" rehearse "$ARCHIVE" "${source_args[@]}"
uv run python tools/recover_knowledge.py "$TRIAL" activate "$ARCHIVE" "${source_args[@]}"
```

The archive is a separate, current export. Retain it and its private manifest,
policy, evidence and recovery report alongside the matching cold backup.
Treat any nonzero exit, incomplete scope, missing original, unresolved review,
unreconciled deletion or outstanding delivery as a stop. Follow the pinned
review rules, resolve issues with the owner and repeat the final export in a
new directory when the sources change. Success requires a verified archive
and successful rehearsal and activation on the stopped copy.

## 5. Start and check the isolated replacement

Use a new Compose project, unused loopback port and an empty volume. Build the
verified 1.0.0 source with a distinct local image tag set in the replacement
override. Use a private env file with the same media and settings encryption
values and the intended public URL. Omit the setup token and retired Hindsight
settings. A replacement override for the stock file would look like this:

```yaml
services:
  hegemone:
    image: hegemone:local-1.0.0
```

Verify that only the new app service starts.

After stopping the transfer reader, make a complete replacement app tree from
the trusted cold app backup. For a transfer, replace the database with a
consistent copy of the activated `trial.sqlite3` named `hegemone.db` and
remove the cold backup's SQLite sidecars from the **replacement tree only**.
Use SQLite's backup API to include any committed WAL content. Keep the original app
archive and its sidecars for rollback. Carry forward attachments from the cold
backup. For a schema below 60 use the backed-up database and matching data
directly. The replacement commands are:

```bash
replacement() {
  docker compose -p "$NEW_PROJECT" --env-file "$NEW_ENV" \
    -f "$NEW_DIR/compose.yaml" -f "$NEW_OVERRIDE" "$@"
}
replacement config --quiet
replacement build hegemone
replacement up --no-start --no-deps --no-build --pull never hegemone
new_cid=$(replacement ps -aq hegemone)
docker inspect --format '{{.Image}} {{range .Mounts}}{{.Name}} -> {{.Destination}}; {{end}}' "$new_cid"
# Confirm that /data points to the new empty volume before extracting.
COPYFILE_DISABLE=1 tar -cf - -C "$REPLACEMENT_DATA" . |
  replacement run --rm --no-deps --pull never -T --entrypoint tar hegemone \
    -C /data -xf - --no-same-owner
replacement up -d --wait --no-deps --no-build --pull never hegemone
```

Confirm the running image ID, healthy `/health`, and schema 87 or the later
schema expected by the exact target release. Read the schema from a stopped
snapshot using the preflight command, then restart the verified copy. With normal authorized reads,
compare page and revision bodies and IDs, author and protection, linked
sources and attachments, project scope and a denied cross-scope read. Check
authenticated ticket and MCP project recall before reopening writes. Check with
the old Hindsight origin unavailable to the new app. Stop on any discrepancy.

## 6. Return to the old release if needed

Keep writers paused and stop the replacement. Restart the original stack with
its verified original images, configuration and untouched data, or restore
the matching app and Hindsight archives into empty volumes in a new project
using the old image and file set. The restore pattern is the same as the cold
Hindsight restore above, with `/data` and `app.tar` for the application.
Start the restored Hindsight with its matching original model/runtime
configuration; an environment used only for the read-only export is a
separate configuration. Start the old app after the old provider is ready.
Verify image IDs, independent health, and the same authenticated legacy page,
revision and attachment reads before allowing writes.

Migration 087 removes schema the old image needs. An old container can answer
`/health` on a migrated volume while its knowledge routes and delivery workers
fail. Use the complete cold return procedure. The pinned tool's `return-offline`
exercise tests hydrated bodies on the transfer revision and belongs on its own
copy. It does not roll back a 1.0.0 Compose installation. If writes have resumed
on 1.0.0, ask the owner to reconcile that delta before any return to the
older data. Keep both backups and the export until the owner clears retention.
