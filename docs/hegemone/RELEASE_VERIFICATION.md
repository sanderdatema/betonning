# Release verification

The verification notes below describe their named releases. For current setup
and upgrade instructions, use the [README](README.md).

## 1.0.0 release candidate

Version 1.0.0 marks the incompatible removal of the Hindsight-backed runtime.
Apply the normal gates to the exact candidate and verify the Compose transition
from the public 0.2.0 release on synthetic data. Record separately the cold
Hindsight 1.3.0 API read, the refusal of an unprepared database, the prepared
startup and the cold return with matching old images and data. An HTTP provider
stub covers protocol cases only. The standalone transfer revision remains an
independent release asset.

### Publish the transfer asset with the application

Prepare the ordinary source archive, manifest and checksums from the 1.0.0
release revision. From a Git checkout containing the reviewed transfer source,
also produce the separate, unmodified asset:

```bash
transfer=549456783a56b2102d207d039d48c4ed26d69d11
git archive --format=tar --prefix=knowledge-transfer-v1/ "$transfer" | gzip -n > knowledge-transfer-v1.tar.gz
shasum -a 256 knowledge-transfer-v1.tar.gz
gzip -dc knowledge-transfer-v1.tar.gz > knowledge-transfer-v1.tar
git get-tar-commit-id < knowledge-transfer-v1.tar
```

Compare the exact SHA-256 and embedded commit with the pins in the
[Compose upgrade guide](https://github.com/sanderdatema/betonning/blob/v1.0.0/COMPOSE_UPGRADE.md#3-obtain-the-pinned-transfer-source). Run the public-boundary check in a checkout
of the transfer source and inspect the archive and license. Put the asset's
checksum in the application's detached `SHA256SUMS`. Attach the archive
(named exactly `knowledge-transfer-v1.tar.gz`) alongside the application
assets on the v1.0.0 release. Link the tagged Compose upgrade guide in the
release notes and call out the required schema 60–86 transfer. Download the
staged release assets independently, verify the checksums and commit, and
confirm that the instructions and pinned tools are present before announcing
the release. Hold publication if the exact transfer archive or the release
checks are unavailable.

## 0.2.0

A clean source archive was installed on Apple Silicon using Docker Engine in
Colima. The checks used temporary volumes and fictional data. They covered
private setup configuration, the first administrator, setup-token removal,
project retention, dashboard access, scoped Dutch and English memory through
MCP, recovery after Hindsight recreation, and restore of both datastores.
An upgrade from 0.1.0 preserved a ticket and a legacy knowledge source with
its revision through the verified migration procedure.

The GitHub workflow includes a Linux x86-64 Compose smoke test. Consult the
workflow result for the release revision.

The published 0.2.0 archive also passed the full Compose memory smoke test on
Apple Silicon with Docker Desktop 4.91.0 (Docker Engine 29.8.0, Compose 5.5.1).
The test used temporary volumes and 13.6 GiB of memory visible to Docker. It
verified first setup, the dashboard and internal service ports, scoped English
and Dutch MCP recall after Hindsight recreation, and restoration of the ticket,
attachment and memory into a separate Compose project. An initial run with
7.7 GiB timed out on the first memory source.

## 0.1.0

## Separate clean-install review

On 2026-11-06, a separate test agent used only the reviewed source archive and
its README, in a new directory and an isolated local Docker project/volume.
It used its own synthetic administrator and agent; no production data, existing
configuration or mocked author fixtures were reused. Browser checks were headless.

The review passed:

- Container build, health, non-root UID/GID 10001 and read-only root filesystem.
- English first start and Dutch switch; one-time key-save confirmation.
- Reload-resumable onboarding and first project without an AI provider.
- Six canonical columns and three canonical work classes.
- Real ticket CRUD, progress, comments, archive/restore and disposable-ticket deletion.
- Language change preserving ticket data; installation and agent management.
- Anonymous access denied and agent denied human installation settings.
- Frontend license text and inventory available.
- Real authenticated MCP initialize, tool listing and ticket retrieval.
- Setup-token removal and container recreation, preserving data, completed
  onboarding, a fresh key login and the existing browser session.

The reviewed application-source revision is
[`c987fe0`](https://github.com/sanderdatema/betonning/commit/c987fe0dc6e9132ec7cfd6bebf955b2e38eff66b).
Subsequent release edits clarify documentation and archive-checker behavior;
application/runtime code is unchanged. Archive revision metadata was independently
confirmed in the standard Git archive PAX header.

The review found no application install/runtime defect. Two distribution notes
were addressed: a detached source manifest/checksum set accompanies the release,
and the publication checker now clearly requires a Git checkout instead of
raising an archive traceback or finding an unrelated parent repository.

## Automated release gates

The [verification workflow](https://github.com/sanderdatema/betonning/actions/workflows/hegemone.yml)
runs on the release revision. It covers lint, typechecking, source/commit privacy,
locked Python/npm dependency policy, translation checks, full backend/frontend
tests, frontend build and license snapshot, Compose validation, exact Docker
context, image build and the runtime smoke test.

The smoke test covers health, preserved notices, non-root writable data, fresh
setup/onboarding, authenticated MCP/model mapping, ticket progression, encrypted
provider configuration, stopped-volume backup/restore with ownership and saved
keys/content, and a synthetic schema-51 upgrade preserving identity/access/plan.
Inspect the actual workflow result for the exact commit or release tag.

## Artifact identity and limits

The release provides source, `SHA256SUMS` and `SOURCE_MANIFEST.json`. The manifest
contains the public commit/tree identifiers, source archive hash and individual
file hashes, without local paths or private operational data. Git metadata is
not needed to install the application from an archive; source/history policy
checks are developer/publisher commands for a Git checkout.

The separate review used Linux/arm64 containers. Other release-platform coverage
comes from the named CI runner and should not be inferred to cover all systems.
Real external AI providers and third-party webhook receivers were not used in the
separate install review; those integrations require the operator's configuration.
Transport/security behavior has dedicated automated regression tests. No human
penetration test, security certification or universal platform claim is made.
