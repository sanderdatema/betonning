# Install Betonning

For a request to **install Betonning**, follow
[Install with an AI agent](README.md#install-with-an-ai-agent). Check Docker
and Compose, identify existing containers, volumes and port listeners, and
preserve existing installations. Start an installed Docker Engine using
supported local controls. If the OS requires permission, tell the human which
step needs their input.

For a fresh installation, create the private `.env` and start the documented
Compose stack. Report the application URL and observed health and setup status
without showing secrets. The human creates the first administrator and project
in the browser. After setup, remove the setup token and verify that the
application is healthy and setup is closed. Use the development rules below
when changing source code.

For an existing Docker stack, follow the [Compose upgrade guide](COMPOSE_UPGRADE.md).
Use the [quick upgrade route](COMPOSE_UPGRADE.md#quick-route-from-stock-020) for an eligible stock 0.2.0 stack.
Confirm the old release and project before running Compose. For schema 60–86,
prepare and verify a stopped copy with the pinned transfer source before
starting the new release.

# Working on Betonning

Betonning is a FastAPI/sqlite3 application with a Svelte UI. The Python package
retains the name `betonning` for compatibility. Start with [CONTRIBUTING.md](CONTRIBUTING.md).

- Track every project change in a Betonning ticket, including small ad hoc
  edits. Before starting, use an existing ticket that covers the change or
  create one. Keep its status and notes current through completion, including
  verification and any subsequent commits or deployments.
- Use the server's introduction guide and `get_work_context` to read a task
  for starting or resuming. Use `load_memory` for targeted recall and follow
  applicable instructions maintained outside this repository.
- API routers call repository functions; repositories contain data access and
  take a connection first. Keep multi-write operations atomic.
- MCP is an HTTP client. Do not import repository or database modules there.
- Keep identifiers, API fields, enums, refs and stored content stable. UI copy
  belongs in the shared English/Dutch catalogs. Server output language and AI
  output language are separate installation settings.
- Preserve human-only actions, preview/confirmation gates, scopes, CSRF, resource
  limits, webhook signing and target validation when changing a flow.
- Use temporary fixture data for tests. Run targeted checks while implementing;
  report what actually ran. Build and inspect affected UI states when they change.
- Run local checks only to answer a concrete question about changed behavior or
  an unresolved risk. Use the smallest relevant check and stop once it is answered.
  Let GitHub CI run the broad suites and release checks; do not duplicate them
  locally as a completion ritual. Reuse passing results unless relevant changes
  or new evidence invalidate them. Inspect CI results and address failures with
  targeted checks; report pending CI honestly rather than claiming it passed.
- Never print or commit credentials, local databases, attachments, browser auth
  state or private deployment configuration. Use application APIs for live data.
- Keep source comments consistent with the surrounding module; older comments
  and docstrings may be Dutch. Write public documentation in English.
- Do not send messages, publish a release or modify external infrastructure
  without the authorization needed for that concrete action.

Agent integration instructions are in [AGENT_SETUP.md](AGENT_SETUP.md). The license
is GPL-3.0-only; preserve attribution and describe material AI assistance and
verification in reviewable changes.


## Source of truth and deployments

Make application changes in this Betonning repository. A predecessor/private
workspace may be retained for history or operational notes; do not develop a
second application copy there. Keep instance-specific SSH targets, service names,
paths and secret configuration in private profiles outside this checkout. Use
[NATIVE_DEPLOYMENT.md](NATIVE_DEPLOYMENT.md) for already configured native services.


## Public/private boundary

Follow [PUBLIC_BOUNDARY.md](PUBLIC_BOUNDARY.md) for every comment, fixture, commit,
PR and document. Use professional technical explanations. Keep personal requests,
private conversations/identities/operations and private tracker references out of
public commit messages. Use synthetic actors; preserve only intentional package
attribution, legal notices and public project links. Private notes live outside
this repository. Run the public-boundary check and inspect the complete diff/body.
A cleanup commit does not sanitize earlier reachable revisions.
