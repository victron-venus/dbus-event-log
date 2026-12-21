# Changelog

## [0.2.10] - Unreleased

### Changed

- No commit has merged since `v0.2.9` was published.

### Upgrade

TODO(release-owner)

### Security

TODO(release-owner)

## [0.2.9] - 2026-12-20

### Changed

- raise the base version to 0.2.9 so the next publication can be cut; the tree is unchanged from the 0.2.8 release apart from the version line.

### Upgrade

No configuration or data migration is required. Use the existing update procedure and retain the previous release for rollback.

### Security

No security-relevant input changes: certificate and hostname verification stay enabled and the pinned dependency and image inputs are unchanged.

0.2.8] - Unreleased

### Changed

- keep one tracking issue listing the workflows that failed, or have no
  completed run, on `main`, closed once none remains, so a red default branch is
  noticed without watching the Actions tab. A daily schedule and a manual
  dispatch resync it, so a lost event reconciles without a commit. The issue is
  rendered from the runs the API reports, and the workflow tests keep the watched
  workflows equal to those that trigger themselves on `main`, counting push and
  schedule but not manual dispatch as such a trigger, minus the resync workflow
  itself, which is never watched. It creates its label when the repository does
  not have it yet, so the first failure cannot be rejected for an unknown label,
  and the tests drive the real HTTP client through create, update and close. The
  triage script ships in the source distribution with the tests that load it.
- fail the pull-request gate when the pinned `ossf/scorecard-action` release is
  not the Scorecard release the completeness guard expects, so an automatic
  action bump cannot reach `main` before the guard and its fixture are
  revalidated against the release the action bundles.
- revalidate the Scorecard completeness contract for `ossf/scorecard-action`
  v2.6.0, which reports Scorecard v5.7.0 with the same 18 default checks; the
  guard still pinned v5.6.0, so since that action update it rejected every scan
  and blocked the code-scanning upload.
- fail the quality gate before any container build when the digest-pinned base
  image and the pinned Debian snapshots disagree on `libc6`/`libc6-dev` or
  `zlib1g`/`zlib1g-dev`, and confirm the recorded versions inside the pulled
  base image; `--record` rewrites the record from the running image and the
  pinned snapshot indices. The preflight script and its package record ship in
  the source distribution with the tests that read them.
- move the pinned venus-os-ci-toolkit revision to `688ee41`, which renders the
  release engine and the consolidated release tests again; the split
  `test_release_read_safety.py` and `test_release_response_framing.py` copies are
  dropped because every case they hold now lives in the rendered
  `test_release_control.py`.
- ship `scripts/async_process.py` in the source distribution, which the release
  contract tests import through `release_control`.
- run the CI, repeated-container and release-build jobs on Python 3.12, which
  the rendered release process runner requires.
- skip the native adapter tests when the available bash predates 4.2, where
  `[[ -v NAME ]]` makes `scripts/build-native-container.sh` fail.
- indent the block sequences in `release-build.yml` and
  `native-container-check.yml` so the run-cloud YAML subset the toolkit contract
  now enforces accepts them; the parsed content is unchanged.
- keep local instruction files out of git.
- add a navigation index for docs/.
- add line-ending and language attributes.
- isolate every auto-merge base edit (#203).
- preserve merge identity and withdrawn auto-merge requests (#201).
- cover ordinary documentation without weakening validation (#196).
- skip heavy validation for documentation-only changes (#195).
- make manual security dependency refresh explicit (#194).
- Migrate dependency updates to Renovate (#193).
- reconcile lost creation responses (#191).

### Upgrade

No configuration or data migration is required. The container recipe changes;
release candidates must pass fresh native cold-build and repeatability checks.

### Security

Debian archive signatures, package hashes and fixed snapshot identities remain
mandatory. Authentication, integrity and unknown fetch failures are not retried;
the final package installation cannot fetch missing inputs. This build change
does not modify service credentials or grant additional runtime privileges.

All notable changes to this project will be documented in this file.

## [0.2.7] - 2026-11-04
### Fixed

- Bound Debian Snapshot downloads by time, output size and explicit transient-error
  retries, then install the authenticated packages offline. Avoid APT's internal
  delayed-retry queue without weakening signature checks or changing snapshot pins.
- Recover exhausted transient package downloads from the official Debian pool,
  using the exact signed Snapshot selection, native APT SHA256/size verification
  and a fresh private cache. Index and integrity failures still stop the build.
- Recover a bounded package-fetch timeout only when complete trusted Snapshot
  503/504 records and the authenticated remaining package plan agree. Reserve
  recovery time inside the existing deadline; index and unknown failures remain fatal.
- Apply recovery to the configured security and updates suites as well as the
  main suite, preserving each archive's fixed timestamp, component and package path.

### Upgrade

No configuration or data migration is required. The container recipe changes;
release candidates must pass fresh native cold-build and repeatability checks.

### Security

Debian archive signatures, package hashes and fixed snapshot identities remain
mandatory. Authentication, integrity and unknown fetch failures are not retried;
the final package installation cannot fetch missing inputs. This build change
does not modify service credentials or grant additional runtime privileges.

## [0.2.6] - 2026-10-24

### Fixed

- Compare SQLite query/count time bounds and sort results by the actual UTC instant,
  including mixed offsets, legacy naive UTC values and inclusive microsecond bounds.
- Break equal-timestamp ties by event ID so pagination is deterministic. Preserve
  original timestamp strings and keep unparseable legacy rows visible in unfiltered
  queries without letting out-of-range offsets break valid queries.
- Restore indexed SQLite pagination and time ranges with a transactionally migrated
  derived time index. Capture writes normalize their rows before committing; SQL-only
  triggers track older/external writers for bounded-batch reconciliation. Ordinary
  counts do not need to refresh the index. Preserve positional raw inserts, original
  query output, malformed timestamps, and legacy NULL-ID rows via a scan fallback.

### Upgrade

The first open adds and fills a separate SQLite time-index table atomically. Allow
time and extra disk/journal space proportional to the active capture size; keep a
backup before upgrading. Existing event columns, raw timestamps and indexes remain
unchanged, and old applications can continue writing through SQL-only invalidation
triggers. Archives need no migration for retention cleanup. Subsequent reads repair
only pending external changes, rather than reparsing the capture; substring filters
and legacy NULL-ID captures still scan candidates. Preserve local configuration and
data, and keep the previous immutable release available for rollback.

### Security

Update locked development dependencies to `virtualenv` 21.14.13 and `filelock`
4.2.1, addressing the Bash prompt-expansion regression (CVE-2026-115586) and
unsafe lock-database path handling (CVE-2026-112940). These tools are used for
development and validation; this changes no service credentials or access policy.
Automated synthetic SQLite tests do not establish physical-device acceptance or
deploy the service.

## [0.2.5] - 2026-10-18

### Changed

- Route Dependabot metadata approval through the trusted default branch while preserving the existing author and review policy.
- Refresh pinned shared CI workflows and their source-bound release validation.

### Upgrade

Use the documented upgrade procedure and preserve local configuration and data. No configuration migration is required. Keep the previous immutable release available for rollback.

### Security

This maintenance release preserves the existing security and release-validation requirements. Publication does not deploy the service or establish physical-device acceptance.

## [0.2.4] - 2026-10-17

### Changed

- Link the maintained source-bound RC fuzzing process and verified results.

### Upgrade

Use the existing installation procedure and preserve local configuration. This documentation maintenance release leaves runtime behavior and configuration unchanged.

### Security

No new runtime vulnerability fix or target-device acceptance is claimed. Existing release, integration and device validation remain required.

## [0.2.3] - 2026-10-14

### Changed

- Validate each public release candidate with bounded, network-isolated fuzz campaigns against its exact source revision.
- Require positive engine execution counts, instrumented production code and validated seed corpora; retain source-bound reports and diagnostic evidence.
- Run deterministic seed and configuration checks in ordinary CI without starting mutation campaigns on betas.

### Upgrade

Use the existing installation procedure, preserve local configuration and keep the previous accepted package for rollback. This maintenance release updates release validation and does not change the application configuration format. Deployment and applicable device or integration acceptance remain separate from publication.

### Security

RC publication rejects absent or invalid source-bound fuzz reports. The fuzz runner bounds corpus paths, file types and size. No application vulnerability or new target-device acceptance is claimed by these tooling changes.

## [0.2.2] - Development line

### Maintenance

- Require bounded fuzzing on public release candidates, with source-bound reports and retained diagnostics; beta and ordinary CI do not run mutation campaigns.

### Upgrade

Use the documented update procedure and retain local configuration. Automated tests do not establish target-device acceptance.

### Security

Release qualification now requires isolated fuzzing against the candidate source. Report findings through SECURITY.md.

## [0.2.1] - Development line

### Release overview

Captures D-Bus signals, method calls and replies for temporary troubleshooting. The existing README documents configuration and external interfaces for this development line.

### Maintenance

- Preserve arbitrary event text in JSON standard output, including long strings,
  Unicode, literal terminal markup and embedded newlines.

- Freeze container package repositories and native source/build paths, and compare
  two independent native builds of each supported architecture in required CI.
- Preserve the original container attestations in an authenticated, separately
  signed provenance sidecar so the complete runnable OCI archive can repeat.

- Await TimescaleDB CLI queries, close their pool on success or failure, pass typed
  timestamp filters to asyncpg and render returned timestamps in table output.
- Use pinned, locked build dependencies without build isolation, compare repeated wheel bytes in CI, and retain the extracted-source test.
- Preserve timestamp wire formatting using supported Pydantic serializers and make TLS rejection fixtures robust to the Python 3.11 transport-close race.
- Measure application, packaging and release-tooling Python coverage together with the unchanged 80% gate.
- Document governance, remaining continuity requirements, security assurance, build/test boundaries and dated regression evidence.


- Refresh shared CI workflow pins and align the Scorecard output contract with the updated action.

- Record test and build dependencies in `uv.lock` for reproducible Python checks, preserving the existing locked runtime versions.
- Publish reviewed release notes from the exact source commit used to build each candidate, preserving build provenance.
- Document contribution checks, confidential security reporting and the project-specific trust boundaries.

### Upgrade

TimescaleDB connections now require verified TLS by default. Configure the
database CA and a matching hostname, or explicitly select `timescaledb_tls:
trusted-local` for a deliberately trusted local transport without TLS. Existing
weak DSN `sslmode` values now fail instead of silently permitting fallback.
Verified connections also require an explicit TCP host in the DSN; migrate
hostless `PGHOST`/service-only settings by adding that host. Unix sockets require
the explicit trusted-local mode because asyncpg does not apply TLS to them.
See the README transport instructions before upgrading a TimescaleDB deployment.
SQLite configuration and stored event data do not change. Retain local
configuration and credentials and validate the candidate on an isolated system.

### Security

Prevent an unauthenticated TimescaleDB endpoint from refusing TLS and then
requesting plaintext credentials or an MD5 authentication response. Verified TLS
preserves custom CA and client-certificate options. PostgreSQL authentication
method policy remains server-owned; use SCRAM-SHA-256 for password authentication.
No CVE identifier has been assigned to this fix.

Private vulnerability reporting and response policy are documented in SECURITY.md. This maintenance update strengthens release evidence and review instructions; it does not replace deployment authentication, network isolation or independent equipment safeguards. No new project CVE is announced by these changes.

## [0.1.4] - 2026-09-12

### Fixed

- Apply the companion Compose environment variables using the supported component
  prefixes, and keep the recorder and broker on a shared DNS-capable network.
- Remove an unused YAML mount, correct the example logging key and document
  explicit YAML loading and configuration precedence.
- Bound example container output and send broker logs to stdout instead of an
  additional unbounded persistent file. Existing log volumes are not deleted.
- Correct Venus OS log persistence guidance; this remains a companion-host
  example and does not add a native GX recorder or SetupHelper installer.

## [0.1.3] - 2026-09-12

### Fixed

- Apply configured SQLite retention and archive rotation during startup and
  background maintenance, with bounded archive count and byte ceilings.
- Coordinate writes and rotation, retain active records, handle same-day archive
  names without collisions, and refuse to prune unrelated files or symlinked paths.
- Validate disabled and invalid retention settings and document that configured
  ceilings may expire archives before the age limit; no minimum history window
  is guaranteed.
- Document companion-host deployment and the prerequisites for a future native
  GX package. This release does not add a validated SetupHelper installer.

## [0.1.2] - 2026-09-11

### Fixed

- Include shared pytest fixtures in source distributions so the bundled tests can run.
- Publish only wheel and source-distribution archives as release assets.

## [0.1.1] - 2026-09-11

### Fixed

- Capture supported D-Bus signals with the pydbus subscription API and GLib event dispatch.
- Await asynchronous storage writes and forward persisted events to the MQTT publisher.
- Wait for pending event writes during monitor shutdown and handle Paho v2 disconnect callbacks.
- Apply relative query filters correctly across calendar boundaries and display events without a member.
- Include PyGObject in monitoring installations and verify the container on an isolated session bus.

## [0.1.0] - 2026-08-11
### Added
- Initial release of dbus-event-log
- D-Bus signal subscription and monitoring
- Event capture and storage (SQLite/TimescaleDB)
- MQTT publishing
- CLI query tool
- Grafana integration
