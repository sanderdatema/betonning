# Deploy to an existing native service

The primary standalone installation is Docker Compose. These tools support an
already configured single-process systemd deployment over SSH. They deploy
application releases; they do not provision hosts, users, networking or machines.
The remote host needs Python 3.12+, uv and systemd. Build the frontend locally
with the documented Node/npm versions.

Keep the host profile outside this repository. Example `deployment.json`:

```json
{
  "host": "root@host.example",
  "root": "/opt/hegemone",
  "data_dir": "/var/lib/hegemone",
  "service": "hegemone.service",
  "user": "hegemone",
  "python": "/usr/bin/python3.12",
  "health_url": "http://127.0.0.1:8000/health",
  "config_paths": ["/etc/hegemone", "/etc/systemd/system/hegemone.service"]
}
```

The existing unit must use `WorkingDirectory=/opt/hegemone/current` and start
`/opt/hegemone/current/.venv/bin/uvicorn betonning.server:app` with its existing
listener/options. Retain its non-root user, persistent data paths, hardening and
secret EnvironmentFiles. Its initial `current` symlink must identify the previous
working application so source rollback is possible. Application configuration must
come from the unit's private EnvironmentFiles; ignored checkout `.env` files are
not copied into release bundles. Preserve any required fallback settings during
this one-time operator configuration. No key should be printed or committed.

From a clean committed Betonning checkout:

```sh
# Build, upload and install a release without interrupting the running service.
uv run python tools/deploy_native.py --profile /private/location/deployment.json

# Repeat preparation idempotently, then stop/backup/switch/start the app.
uv run python tools/deploy_native.py --profile /private/location/deployment.json --activate
```

The bundle contains committed source plus the freshly built static frontend and
license notices. The remote release records its commit and archive SHA256 in
`.hegemone-release.json`. Dependencies are locked and use the specified system
Python. Releases live under `root/releases`; `root/current` switches atomically.
The tool refuses dirty source, unsafe profile/archive paths, root application
users and unexpected service configuration.

Activation stops the existing service before archiving its complete data directory
and the explicitly listed configuration paths. Older `data_dir/backups` are
excluded to avoid recursive copies. Backups are root-private under that directory;
check disk capacity and retain them according to your private operations policy.
Health and the Betonning HTML title are checked before reporting success. Verify
representative authenticated API/MCP operations and existing data separately.
Review migration compatibility before activation.

On a confirmed activation rollback the CLI reports that the previous release
link is back in place and the database was not restored. The previous service
may still fail to start if a migration changed the database. If the CLI cannot
confirm the outcome, check `current/.hegemone-release.json` and the service
journal on the host. The helper keeps previous releases and staging bundles
for inspection. A cold restore is a separate operator action.

## Cold restore of application data

1. Stop every service that can write to the data directory. Keep the failed
   copy and the pre-activation backup in separate private locations. Use the
   backup that matches the release and its encryption configuration.
2. On the destination host, check the service identity with
   `systemctl show "$service" --property=User --property=Group`. Resolve the
   configured account with `id "$service_user"` and verify its UID and the
   service group's GID locally. If the unit has no `Group=` override, use the
   account's primary group from `id -gn "$service_user"`. Confirm the account
   matches the deployment profile.
3. Before extracting anything, create the empty data directory with the
   verified service owner and group. Mode `0750` keeps it writable by the
   service owner. Set `data_dir`, `backup`, `service_user` and `service_group`
   to the verified local values and run the following from the root operator
   shell.

   ```sh
   install -d -o "$service_user" -g "$service_group" -m 0750 "$data_dir"
   (
     umask 027
     runuser -u "$service_user" -g "$service_group" -- tar -xzf - \
       -C "$data_dir" --no-same-owner --no-same-permissions \
       --strip-components=1 --wildcards 'data/*' < "$backup"
   )
   ```

   Extract only the archived `data/` contents into the prepared directory.
   Apply any matching configuration separately using the unit's original
   ownership and permissions.
4. Set `database` to the restored SQLite path and inspect both owners and modes
   with `stat -c '%u:%g %a %n' "$data_dir" "$database"`. Check that they match
   the service UID and GID. Use `runuser` with that identity to verify it
   can traverse and write the data directory and read and write the database.
   Start the matching release only after those checks pass. Confirm health
   and representative data before reopening writes.

## Standalone guardrail cutover

Deploy migration 070 together with the standalone management, delivery, review
and client changes. Before activation, use the application API to record each
project's active, lifted and archived rules, pending proposals, scopes, review
dates and matching task refs. Include archived projects. Pause writes, stop all
service instances sharing the data directory and retain a consistent backup of
that directory and its matching configuration. Keep the previous release.

On startup each task with a rule or pending proposal gets one new guardrail ref
in its project. Pending triage review questions move to the rule with their
original IDs. Completed reviews and discussion stay on the source task. An archived
task's rule stays archived. Archiving a source task after conversion leaves its
standalone rule in effect. Before reopening writes, compare counts, text, review
markers, proposals and matching tasks by origin ref against the inventory. Check
that each applicable rule appears once and that concepts remain inactive.

If conversion fails, stop the service and resolve any reported scope or origin
conflict before retrying. An interrupted transaction rolls back on close, and
replaying a committed conversion skips converted tasks. If validation fails
after commit, keep writes paused, stop any automatically restarted service and
preserve the failed data for diagnosis. Restore the complete pre-cutover backup
with its matching configuration and previous release, then verify health and
the original inventory before reopening access. A source-only rollback cannot
restore task-attached rules.

## Upgrade an older installation

For Docker installations, use the [Compose upgrade guide](COMPOSE_UPGRADE.md).

Take a consistent, stopped backup of the complete application data directory
and its matching secret configuration, and retain the previous release. Fresh
databases and SQLite schemas below 60 can run the current migrations directly.
For a source from the era of the retired knowledge service, use the separate
`knowledge-transfer-v1` revision at
`549456783a56b2102d207d039d48c4ed26d69d11`. The current release requires a
verified transfer receipt in existing schemas 60–86, including installations
whose pages already reside in SQLite.

If the legacy release used schema 84 for the coordination-ticket column,
prepare the stopped, owner-only `source.sqlite3` copy before starting the
pinned source reader. Run the bridge from the candidate checkout:

```sh
uv run python tools/prepare_knowledge_source.py /private/source/source.sqlite3
```

The bridge applies the other historical schema-84 migration on that copy
when needed. It preserves the coordination column and the original source.
The pinned reader and recovery checks still have to complete the transfer
before the candidate can start on that data.


1. Open a separate checkout with `git worktree add --detach /private/knowledge-transfer-v1
   549456783a56b2102d207d039d48c4ed26d69d11`, or unpack the matching source
   archive. Run `uv sync --locked --extra mcp` there. Use this checkout's
   `tools/knowledge_archive.md` and `tools/knowledge_recovery.md`.
2. Work from consistent copies in private directories, with source and target
   at separate paths. Reconcile pending writes and proposals on the matching
   legacy installation, then freeze its writers. Keep any external originals
   and evidence readable with the matching configuration. On the source copy,
   use the transfer revision's `tools/serve_knowledge_archive.py` to apply
   schema 86 as needed and serve loopback-only archive reads without starting
   integration workers. Make a consistent stopped target copy at schema 86
   and verify all authorized source scopes and dispositions. Use the
   provider-absence procedure only if you verified that no external source
   or pending delivery belongs to the installation.
3. Export with the pinned archive tool, review the private report, and run
   `rehearse` and `activate` from the pinned recovery tool on the stopped
   target named `trial.sqlite3`. Preserve the source backup, manifest,
   recovery report, and any restricted archive outside the application. The
   offline return exercise belongs to the transfer revision. Run `resume-local`
   there after the exercise so the receipt again records local activation.
4. With all writers still stopped, use the verified target database together
   with the matching attachments and configuration on an isolated replacement
   installation. Before opening writes, check page bodies, revisions,
   protections, scopes, linked sources and project memory. Start the current
   release only with the verified copy. Use the matching stopped backup and
   previous release if you need to return after the schema upgrade.

Keep the old service, volumes and backup intact during the procedure. For Compose,
use a separate project and retain the original installation's Compose file.
For a native service, prepare the replacement data directory before activating the
release. Remove the retired service configuration from the replacement app
environment. Configure **Include completed tickets in local knowledge recall**
in Installation settings or use `HEGEMONE_KNOWLEDGE_TICKET_REUSE` to carry
forward a previous environment-based ticket recall opt-in.

## Optional agent feedback

Set `HEGEMONE_FEEDBACK_PROJECT` in the application's private service environment
to the key of a local project with a work-blocking `backlog` column in the
backlog group. Restart the service. An empty value disables intake. Configure
each installation separately. The destination is never selected by the agent.

Agents with write access can submit short, sanitized product observations
through `submit_feedback`. Never include credentials, user data or transcripts.
The server rejects common sensitive patterns, but cannot recognize every
private detail. Agents without read access to the destination receive only a
receipt for accepted reports. They cannot inspect or confirm related tickets.

Normalized repeats count once per reporting agent and MCP session on a ticket.
The project count covers only reported source projects. Similar titles or
matching descriptions can trigger a candidate review for authorized readers.
The standard triage worker skips feedback in the backlog. A person can move
the ticket to a working column to release it for normal processing.

### Connect a second installation to a central inbox

Place a private `feedback-peer.json` beside each application database and restart
both services. Generate a dedicated random 32-byte secret encoded as 64 lowercase
hex characters. The receiver stores only `receive_sha256`, the lowercase SHA-256
hex digest of that ASCII string. The sender stores `send_secret` and `origin`,
the receiver's HTTPS origin without a path. Restrict these files to the service
account. Configure the feedback project on the receiver.

Agents on the sender use the ordinary feedback tools. Central mode authorizes
direct anonymized submissions. The receiver exposes tagged product feedback
summaries and accepts reports at `/api/v1/feedback/peer`. The credential applies
only to this endpoint. Source links and project identifiers stay local. The
receiver attributes reports to one relay identity and deduplicates per session.
If the inbox is unavailable, retry the same report after connectivity returns.

## Temporary unavailable response at a Caddy entrance

`deploy/Caddyfile.maintenance` is an example site snippet for an existing Caddy
reverse proxy. Integrate it into the existing site, retain that site's access
controls, proxy headers and transport settings, and validate the complete Caddy
configuration before a reload. Merge its `handle_errors` with any existing site
error handler. Set `BETONNING_UPSTREAM` to the existing upstream. Do not expose a
new listener or change the public URL. Keep a private rollback copy and use the
proxy's normal configuration reload. This example does not change any deployment.

For each incoming request, Caddy checks the upstream's existing `/health` endpoint.
Only HTTP 200 permits the original request to proceed. An unreachable or unready
upstream gets HTTP 503, `Retry-After: 30` and a short explanation, with no cached
response. Once `/health` succeeds, the next request goes through automatically.
Ordinary upstream responses, including their own errors, pass through. The check
adds one upstream request and up to three seconds for a connection and three
seconds for response headers; it tests this endpoint, not every dependency.

The proxy does not replay a request. If the connection fails after the application
received a write, a 503 cannot establish whether the write completed; inspect its
result before deciding whether to repeat it. The Python MCP client tested with
this configuration reports an HTTP 503 transport error on initialization, rather
than displaying the response body as a tool message. Client behavior and automatic
retries are not guaranteed. Existing streaming sessions may disconnect and need
to reconnect.

The response remains available during an application-process outage while Caddy,
its connection to the client and the host running it remain available. It cannot
cover an outage of that proxy host or its network path; if the proxy shares the
application's host, a whole-host outage also takes down the response. A proxy on a
separate host can cover loss of the application host as long as that proxy and its
incoming route remain healthy.

Run the focused local integration test with Caddy installed:

```sh
CADDY_BIN=/path/to/caddy uv run pytest -s tests/test_maintenance_proxy.py
```
