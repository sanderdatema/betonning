# Changelog

## 1.0.0 — Unreleased

- Store knowledge and revisions in SQLite and use local, scoped source recall.
- Retire Hindsight and its Compose services. Existing SQLite schemas 60–86
  require the verified knowledge transfer before startup. Use the
  [Docker Compose upgrade guide](https://github.com/sanderdatema/betonning/blob/v1.0.0/COMPOSE_UPGRADE.md) or the
  [native upgrade procedure](NATIVE_DEPLOYMENT.md#upgrade-an-older-installation).
- The major version marks the incompatible service and data transition from
  0.2.0. Returning after migration 087 requires the previous release and its
  original data.

## 0.2.0 — 2026-12-29

- Bundle Betonning, Hindsight with PostgreSQL and its dashboard, and a local
  Ollama model in one Docker Compose installation.
- Document AI-assisted installation from the GitHub repository, verified
  legacy wiki migration, and cold backup and restore for both datastores.
- Route knowledge proposals through the Inbox and use Hindsight for
  persisted knowledge and MCP recall.
- Refresh the Dutch and English screenshots and project links.

- Restore the Betonning product name across the application and documentation.

- Restore the Betonning product name across the application and documentation.

- Add opt-in execution handoff with fenced claims, deduplicated blockers and explicit recovery; native runtime activation remains separate.

- Keep archived projects read-only across UI, API and background writes until restored.

- Search project codes and names directly in the project picker, including quiet projects.
- Correct board pagination when quick filters hide already loaded cards or a page is exhausted.
- Let humans mark open triage questions as not relevant while retaining their history.
- Guide AI-generated explanations toward readable comment references instead of internal IDs.
- Add an English user guide for daily workflows, configuration and troubleshooting.
- Make wiki context-budget tests deterministic when page timestamps are equal.

## 0.1.0 — 2026-11-06

Initial public source release.

- GPL-3.0-only licensing and explicit Claude Code/Codex credits.
- First-administrator setup with a dedicated token and resumable onboarding.
- Six default project columns and canonical routine/standaard/complex work classes.
- Versioned installation settings, write-only encrypted provider keys and controlled
  runtime updates with deployment overrides.
- English/Dutch interface, server-generated instructions and separate AI output language.
- Reviewed configuration import/export without credentials or ticket/wiki content.
- Configurable agents and explicit signed webhook connection tests through the delivery queue.
- Container/Compose packaging, clean-source export tooling and release verification work.

The clean local candidate has undergone source/privacy/license checks, frontend
and backend verification, and container setup/MCP/upgrade/restore checks. Bundled
frontend notices and Python runtime license files are preserved. A separate test agent completed the clean installation review; the release is
gated by the verification workflow on its revision. Source archives include
checksums and a detached revision/file manifest. Private development history is
excluded from the public distribution.
