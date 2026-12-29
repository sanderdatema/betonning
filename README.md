# Betonning

Betonning is a self-hosted Kanban and ticket system for people and AI agents.
It combines projects, task progress, a knowledge wiki, MCP access and optional
webhook integrations. Version 0.1.0 is the initial public release.

## Built with AI assistance, with checks you can inspect

Betonning is developed with assistance from **Claude Code**
and **OpenAI Codex** for design, implementation, testing and documentation.

Security audits have been performed during development, and findings have led to
code changes and regression tests. Checks performed include authentication and
authorization tests, session and CSRF checks, webhook/SSRF validation, upload and
resource-limit tests, MCP/SSE revocation tests, dependency audits, secret scanning,
frontend tests, production builds and browser tests against isolated installations.
The test code is part of the source distribution, so these checks can be inspected
and repeated.

Verification is specific to a revision. A separate test agent has exercised a
fresh installation from the source archive, following this README with synthetic
data. Published releases are gated by the [verification workflow](https://github.com/sanderdatema/betonning/actions/workflows/hegemone.yml),
including backend/frontend tests, dependency checks and container setup/MCP/restore/upgrade.
See [release verification](RELEASE_VERIFICATION.md) and [security](SECURITY.md)
for the observed scope and reporting guidance. Passing checks reduce risk; they do
not establish that the application is free of vulnerabilities.

## License

GNU General Public License v3.0 only (`GPL-3.0-only`). See the accompanying
`LICENSE` file for the full terms. The public repository destination is
[github.com/sanderdatema/betonning](https://github.com/sanderdatema/betonning).

## Source downloads

Use a Git checkout for development and publication checks. Release source archives
omit `.git`; download `SOURCE_MANIFEST.json` and `SHA256SUMS` from the same release
to verify the archive, its revision/tree identity and per-file hashes. Git archive
PAX metadata also records the source revision. Neither the application nor its
container installation requires Git metadata.

## Local container installation

Requirements: Docker Engine with the Compose plugin and enough available memory
and disk for the application, Hindsight's bundled PostgreSQL, and the local model.
The stack starts Betonning, Hindsight (API and dashboard), Ollama, and a one-shot
model initializer. It needs internet access on first startup to download the
Qwen3 4B instruct model (about 2.5 GB); no cloud AI key is required. The model
runs on CPU. The browser setup flow supports English and Dutch. English is the
default, and Dutch can be selected in the app.

### Install with an AI agent

From a fresh local session, ask Codex or another local agent:

> Install Betonning locally from <https://github.com/sanderdatema/betonning>.

For a local installation, check that Docker Engine is installed and running,
then inspect container
and volume names, Compose project labels, and ports 8000 and 9999. If Docker is
installed but stopped, start it using supported local controls and report if
the OS requires permission. If Docker is missing, explain the prerequisite.
Preserve any existing `.env`, installation or data and report what you found. Resume with an existing `.env` only when the same
agent can confirm it created the file during this fresh-install attempt and the
containers and volumes belong to it. Do not print any secret values.

Before writing anything, verify the local Docker tools and state:

```sh
docker info --format '{{.ServerVersion}}'
docker compose version
docker ps -a --format '{{.Names}} {{.Label "com.docker.compose.project"}} {{.Status}}'
docker volume ls --format '{{.Name}} {{.Label "com.docker.compose.project"}}'
curl --silent --show-error --output /dev/null --write-out 'App health: HTTP %{http_code}\n' http://localhost:8000/health || true
curl --silent --show-error --output /dev/null --write-out 'Dashboard: HTTP %{http_code}\n' http://localhost:9999/dashboard || true
```

Only after confirming this is a fresh installation and `.env` does not exist,
generate independent 256-bit secrets and replace the exact empty placeholders
from `.env.example`. The exclusive file creation and private umask protect a
fresh `.env`; secret values are never printed:

```sh
(
  set +x
  set -eu
  umask 077
  if [ -e .env ] || [ -L .env ]; then
    printf '%s\n' '.env already exists; no changes made.' >&2
    exit 1
  fi
  set -C
  media_secret=$(openssl rand -hex 32)
  setup_token=$(openssl rand -hex 32)
  HEGEMONE_MEDIA_SECRET="$media_secret" HEGEMONE_SETUP_TOKEN="$setup_token" python3 - <<'PY'
import os
from pathlib import Path

lines = Path('.env.example').read_text(encoding='utf-8').splitlines()
for name in ('HEGEMONE_MEDIA_SECRET', 'HEGEMONE_SETUP_TOKEN'):
    matches = [i for i, line in enumerate(lines) if line == f'{name}=']
    if len(matches) != 1:
        raise SystemExit('Expected one empty secret placeholder in .env.example.')
    lines[matches[0]] = f"{name}={os.environ[name]}"
with Path('.env').open('x', encoding='utf-8') as env_file:
    env_file.write('\n'.join(lines) + '\n')
PY
  unset media_secret setup_token
)
```

With the generated `.env` in place, start the stack. Check health and whether
setup still requires the first human administrator:

```sh
docker compose up -d --build --wait --wait-timeout 900
curl --silent --show-error --fail --output /dev/null --write-out 'Application health: HTTP %{http_code}\n' http://localhost:8000/health
curl --silent --show-error --fail http://localhost:8000/api/v1/setup
```

The human should open `.env` locally and enter `HEGEMONE_SETUP_TOKEN` directly
into the browser setup form. The agent must not read or repeat the value in its
output. The human creates the first administrator and project. After the human
confirms the administrator exists, remove the setup token without displaying
`.env`, run `docker compose up -d`, and check health and setup status again:

```sh
python3 -c 'from pathlib import Path; p = Path(".env"); p.write_text("\n".join(line for line in p.read_text().splitlines() if not line.startswith("HEGEMONE_SETUP_TOKEN=")) + "\n")'
docker compose up -d
curl --silent --show-error --fail --output /dev/null --write-out 'Application health: HTTP %{http_code}\n' http://localhost:8000/health
curl --silent --show-error --fail http://localhost:8000/api/v1/setup
```

For connecting an agent after installation, see [Agent setup](AGENT_SETUP.md).
For hardware and platform targets, see [Support and compatibility](SUPPORT.md).

### Manual installation

1. Copy `.env.example` to `.env`.
2. Generate two independent random values in your password manager, at least
   32 ASCII characters each. Set `HEGEMONE_MEDIA_SECRET` and
   `HEGEMONE_SETUP_TOKEN`. Never commit this file or send the values in URLs.
3. Start the complete stack and wait up to 15 minutes for readiness (the first
   run includes the model download): `docker compose up -d --build --wait
   --wait-timeout 900`.
4. Open `http://localhost:8000`. Enter your setup token and create the first
   administrator. Save the displayed login key in your password manager.
5. Create the first project. Configure agents now or continue without them.
6. Remove `HEGEMONE_SETUP_TOKEN` from `.env`, then run `docker compose up -d`.

The application is available at `http://localhost:8000`. Hindsight's dashboard
is available at `http://localhost:9999/dashboard`; its API is internal to the
Compose network. Both browser-facing ports bind to loopback by default. For
remote access to Betonning, place the application behind your own HTTPS reverse
proxy and forward the original host and scheme. Keep the Hindsight dashboard local.
Set `HEGEMONE_PUBLIC_URL` to the URL users will open when you need a deployment override. This configuration does not
provision a public host, domain or network route.

The application runs as an unprivileged user and stores its SQLite database and
attachments in a named volume. Hindsight stores its PostgreSQL data and Ollama
stores downloaded models in separate named volumes. Do not use `docker compose
down -v` unless you intend to delete all application, memory, and model data.
Run a single application worker; background work and rate limits assume one
process.

## Configuration and integrations

The browser wizard uses a dedicated setup token, not public registration.
An existing human user permanently closes first setup, including a disabled user.
Further users and agents are managed after sign-in through the application.
API keys are shown once; the browser uses an HttpOnly session and does not persist
your key in local storage.

AI triage and wiki compilation are off by default. Configure users, agent types,
model mappings and webhook delivery settings deliberately before enabling them.
No Hermes endpoint is assumed by the container configuration.
In **Agents & users**, human administrators can test an active agent's saved
webhook. This queues one synthetic stand-down event through the normal signed
delivery pipeline. The UI reports pending/retry/success/failure separately;
refreshing status does not send another test. Changing or disabling the target
before delivery cancels the test. Tickets and wiki content are never included.
Server-generated webhook instructions and Telegram text follow the saved
installation language, or the `HEGEMONE_LANGUAGE=en|nl` deployment override.
Browser notifications follow the browser language. Existing content and protocol
markers are kept. The AI output language is configured separately and defaults to `en`; use saved installation settings or the
`HEGEMONE_AI_LANGUAGE=en|nl` deployment override to choose it.
This installation setting is independent of the browser language and does not
translate existing tickets, wiki pages or chat history. To retain Dutch for both server messages and AI output when upgrading, choose
`nl` for both settings or set `HEGEMONE_LANGUAGE=nl` and
`HEGEMONE_AI_LANGUAGE=nl` as deployment overrides. Unsupported values prevent startup.
External webhook agents manage their own output language.
The browser translates recognized API error codes while retaining original error
details. Unrecognized provider messages remain in their original language. Server-generated
chat status and command-validation messages follow the installation language;
existing conversation content is preserved.
Open **More actions → Installation settings** as a human administrator to manage
installation defaults, AI providers and background-work opt-ins. The versioned API
is `/api/v1/settings/installation`. Deployment overrides are shown as managed
values. Save changes before testing a provider; the test sends only short synthetic
text and does not send tickets or wiki content.
Use **Import and export** in the same panel to download a version 1 configuration
file or review an import. Applying an import requires a separate confirmation.
Files omit credentials, delivery URLs and ticket/wiki content. Existing keys and
delivery endpoints are kept; newly imported agents start disabled. A preview
expires after ten minutes and must be regenerated if relevant settings change.

Saved provider keys are encrypted and are never returned. Back up the persistent
`HEGEMONE_SETTINGS_SECRET`, or the media secret used as its fallback, alongside
your database backup. Changing this secret requires re-encrypting saved keys.
Provider and worker changes take effect without a process restart. Optional
variables in `.env.example` are commented out so they do not mask saved settings.

Application runtime settings accept `HEGEMONE_*` names. Existing `BETONNING_*`
settings remain a compatibility fallback; an explicitly set new name takes
precedence. An empty new provider key disables that provider rather than silently
using an old key. Compose and `.env.example` use the public names throughout.
The Python import package and out-of-band Plane migration tooling retain their
historical names for compatibility. Connect agents to the built-in HTTP MCP
endpoint as described in [Agent setup](AGENT_SETUP.md).

### Project decisions and topic pauses

Use the authenticated REST API at `/api/v1/projects/{key}/decisions`.
`GET` lists effective decisions and active pauses. Use `effective_only=false`
to include superseded records and resumes. The list supports `limit` and `offset`.

A human can use `POST` to record a `decision` with its `source`, `reason` and
`scope`. The scope is `{"kind":"project"}` or
`{"kind":"label","label":"Interface"}`. Use `supersedes` with the previous
decision ID to replace a decision of the same kind and scope.

Record a `pause` with a label scope and a `resume_condition`. The queue shows the
reason and condition for each active pause matching a ticket's current labels,
including tickets created after the pause. To resume, submit `kind: "resume"`,
the pause ID in `supersedes`, `condition_met: true`, the source and a reason
explaining how the condition was met. Other matching pauses still apply.

## Health and operation

`docker compose ps` shows service state and health. Check `http://localhost:8000/health`
for application startup and migrations, `http://localhost:9999/dashboard` for
the Hindsight operator UI, and `docker compose logs hegemone hindsight ollama
ollama-init` for startup or model-download failures. The Hindsight API is not
published on the host. If initialization is still in progress, allow the first
model download to finish before diagnosing the application.

For a consistent backup, pause writes and stop both services before archiving
their data volumes. Use the same pinned Hindsight image for backup and restore
so its `tar` utility and file ownership match the database volume:

```sh
docker compose stop hegemone hindsight
docker compose run --rm --no-deps -T --entrypoint tar hegemone -C /data -cf - . > hegemone-backup.tar
docker compose run --rm --no-deps -T --entrypoint tar hindsight -C /home/hindsight/.pg0 -cf - . > hindsight-backup.tar
docker compose up -d --wait --wait-timeout 900
```

Store both archives and persistent runtime secret configuration in a private
backup location. Restore only to empty data volumes in a separate replacement
installation. The example uses a new Compose project, `hegemone-restore`, with
its `.env` and the same encryption material configured. Choose a free
`HEGEMONE_PORT` and `HINDSIGHT_DASHBOARD_PORT` on the same host:

```sh
docker compose -p hegemone-restore create hegemone
docker compose -p hegemone-restore run --rm --no-deps -T --entrypoint tar hegemone -C /data -xf - --no-same-owner < hegemone-backup.tar
docker compose -p hegemone-restore create hindsight
docker compose -p hegemone-restore run --rm --no-deps -T --entrypoint tar hindsight -C /home/hindsight/.pg0 -xf - --no-same-owner < hindsight-backup.tar
docker compose -p hegemone-restore up -d --wait --wait-timeout 900
```

Each helper runs under the service's own volume identity and creates restored
files under that identity. Do not extract over an existing running database or
a directory with stale WAL files. Ollama and Hindsight's model caches can be
downloaded again; they are not needed to restore application records or memory.
Never upload a production backup to public CI.

For an existing Docker installation with a legacy wiki, pause writes and take
a stopped backup of the old application volume and its secret configuration.
Start this release using the same Compose project and data volume. Keep writes
paused while migrating. The upgraded application can export the original pages
and revisions from that volume before finalizing their move to Hindsight.

Export an unrestricted administrator credential as `BETONNING_API_KEY` in the
operator shell. It needs read, admin, and memory write scope on all projects.
Run the packaged tool in the application container:

```sh
docker compose exec -e BETONNING_API_KEY -T hegemone python /app/tools/migrate_wiki.py export --source http://127.0.0.1:8000 /data/wiki-migration-snapshot.json
(umask 077; docker compose exec -T hegemone cat /data/wiki-migration-snapshot.json > /path/to/private/wiki-snapshot.json)
docker compose exec -T hegemone python /app/tools/migrate_wiki.py import /data/wiki-migration-snapshot.json
docker compose exec -T hegemone python /app/tools/migrate_wiki.py verify /data/wiki-migration-snapshot.json
docker compose exec -e BETONNING_API_KEY -T hegemone python /app/tools/migrate_wiki.py finalize --source http://127.0.0.1:8000 /data/wiki-migration-snapshot.json
docker compose exec -T hegemone rm /data/wiki-migration-snapshot.json
```

Choose a new snapshot file in a private directory outside the checkout. Retain
the verified snapshot and old volume backup. Check that the knowledge is
readable before resuming writes. A fresh installation can skip this procedure.

Focused tests cover schema-51 data preservation and stopped-directory restore.
The local Linux/arm64 container smoke also verified fresh setup, non-root volume
writes, authenticated MCP, encrypted-provider-key restore, attachments/wiki/comments
and a schema-51 upgrade using synthetic fixtures. These are point-in-time checks;
the verification workflow repeats these automated gates for the release revision.
The separate installation review is recorded in [RELEASE_VERIFICATION.md](RELEASE_VERIFICATION.md).

Before upgrades, back up and retain the previous image. Build the new source,
then run `docker compose up -d` and check health and sign-in. Database migrations
run on startup. A rollback across an incompatible migration requires restoring
the matching backup, not merely starting an old image.

## Development and current release gates

Backend: Python 3.12+, `uv sync --extra mcp`, then `uv run pytest`.
Frontend: `cd ui`, `npm ci`, `npm test`, `npm run build`.
Run targeted checks during development. Release candidates additionally require
the full verification workflow and an independent installation review. The public
repository contains a new source history; private development history is excluded.

## Project documentation

- [User guide](USER_GUIDE.md): everyday workflows, questions, wiki, agents and troubleshooting.

- [Agent setup](AGENT_SETUP.md): identities, permissions, MCP, REST and webhooks.
- [Contributing](CONTRIBUTING.md): development workflow, review and AI assistance.
- [Support and compatibility](SUPPORT.md): targets, verified scope and limitations.
- [Changelog](CHANGELOG.md): prepared changes and release status.
- [Security](SECURITY.md): verification scope and vulnerability reporting.
- [Release verification](RELEASE_VERIFICATION.md): observed installation checks and release gates.

Third-party licenses and copyright notices are preserved in [THIRD_PARTY.md](THIRD_PARTY.md) and [FRONTEND_LICENSES.txt](FRONTEND_LICENSES.txt).

## Screenshots

The project board and knowledge proposal review, using fictional tickets and people.

![Project board with tickets assigned to people and agents](screenshots/board-en.png)

[Project board in Dutch](screenshots/board-nl.png)

![A knowledge proposal awaiting approval in the Inbox](screenshots/knowledge-en.png)

For an existing systemd installation, see [native release deployment](NATIVE_DEPLOYMENT.md). Host profiles and secrets stay outside the repository.
