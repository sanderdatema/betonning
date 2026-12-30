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

## Upgrade an older installation

For Docker installations, use the [Compose upgrade guide](https://github.com/sanderdatema/betonning/blob/v1.0.0/COMPOSE_UPGRADE.md).

Take a consistent, stopped backup of the complete application data directory
and its matching secret configuration, and retain the previous release. Fresh
databases and SQLite schemas below 60 can run the current migrations directly.
For a source from the era of the retired knowledge service, use the separate
`knowledge-transfer-v1` revision at
`549456783a56b2102d207d039d48c4ed26d69d11`. The current release requires a
verified transfer receipt in existing schemas 60–86, including installations
whose pages already reside in SQLite.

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
