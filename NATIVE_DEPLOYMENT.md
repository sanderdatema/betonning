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

If activation fails, the tool switches back to the previous source and restarts
the service. It does not overwrite live data or undo schema migrations. Review
migration compatibility before deployment; any database restore is a separate,
deliberate operation using the matching backup. Previous releases and staging
bundles are retained for operator inspection; prune them deliberately as needed.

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

## Hindsight on the application host

Hindsight is required for agent memory. Finish the verified source transfer before
switching from a release with local wiki content. Unmigrated text remains
available to the migration tool only. Use the official Control Plane to manage
knowledge. The ticket application does not provide a knowledge browser.

Run the Hindsight API and its official Control Plane as separate services on the
application host. Bind both to loopback. The Control Plane is an operator interface
with access to all banks. Operators can forward its port over their authenticated
SSH connection and open `http://localhost:9999/dashboard`. Keep the API token and
model credentials in private service configuration. Betonning uses
`HEGEMONE_HINDSIGHT_URL=http://127.0.0.1:8888` and supports a server-side
`HEGEMONE_HINDSIGHT_API_KEY`.

Start the Control Plane with the same release as the API, for example:

```sh
npx @vectorize-io/hindsight-control-plane@1.3.0 --hostname 127.0.0.1 --port 9999 --api-url http://127.0.0.1:8888
```

Use the application to edit or remove migrated source documents so the review
history, permissions and links stay consistent. Budget disk space for both
datastores, the migration snapshot and backups. Back up the Hindsight database
alongside Betonning's application data. See the upstream service and database
requirements in the [Hindsight installation guide](https://hindsight.vectorize.io/developer/installation).

### Transfer and recovery

1. Export to a new private file outside the checkout with
   `python tools/migrate_wiki.py export --source <application-origin> <snapshot>`.
   The snapshot includes complete original text, metadata, revisions and a digest.
   An unrestricted read credential is required to include archived projects.
2. Set the loopback Hindsight URL for the transfer process. Run
   `python tools/migrate_wiki.py import <snapshot>`; a retry reuses originals
   that already match. Run `verify <snapshot>` to compare the stored originals.
3. Pause wiki writes for the final export and comparison. Enable the Hindsight
   URL on the application service. Run `finalize --source <application-origin>
   <snapshot>` with an unrestricted administrative credential with memory write
   access. This verifies the server's copy before clearing local bodies. Keep
   the verified snapshot and service backups.
4. Before switching back, pause writes, drain pending deliveries and export a
   fresh snapshot from the current application. Run `rehydrate --source
   <application-origin> <fresh-snapshot>` while Hindsight is still available.
   Verify the restored content before removing the service setting. Recover
   an unavailable source service from its matching backup first.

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
