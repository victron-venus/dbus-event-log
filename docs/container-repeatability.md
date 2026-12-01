# Container repeatability

The release image uses the digest-pinned Python 3.14 Debian trixie base in the
Dockerfile and immutable Debian and Debian-security snapshots in
`docker/debian.sources`. Debian archive signatures and package hashes remain
required. `Check-Valid-Until: no` is scoped to those historic snapshots; it does
not disable signature verification. The installed package/version/architecture
inventory is retained inside each image at
`/usr/share/dbus-event-log-debian-packages.txt`.

`docker/install-system-deps.py` downloads the authenticated package set before
installing it with `--no-download`. It disables APT's internal retry queue and
allows at most three fresh fetch processes for explicit temporary transport
errors (including Snapshot HTTP 503 and recognized OpenSSL connection resets).
Unknown errors, signature/hash failures, missing packages and failures of the
offline installation stop the build. A package-command timeout can enter the
same bounded recovery only when complete 503/504 package-error records match the
authenticated package plan; index timeouts and incomplete diagnostics remain
fatal. See [Debian package transport](quality-and-build.md#debian-package-transport-during-container-builds)
for the exact recovery conditions.
The complete operation has a 12-minute budget, each command a four-minute budget,
and each command's captured output a 2 MiB limit; interrupted process groups are
terminated. The APT version and failure diagnostics are retained in CI output.
This avoids the affected internal retry path described in
[Debian bug #1111554](https://bugs.debian.org/1111554); it does not establish that
every out-of-memory build has that cause. No package checks or snapshot pins are
relaxed. A changed recipe still requires the cold-build acceptance below.

`scripts/base_image_preflight.py` runs in the quality gate ahead of the
container jobs and fails when the digest-pinned image and the pinned snapshots
cannot be installed together. `docker/base-image-packages.json` records the
image's installed `libc6`/`zlib1g` versions and the snapshot's
`libc6-dev`/`zlib1g-dev` versions; the check compares that record with the
Dockerfile `FROM` line and the timestamps in `docker/debian.sources` and
`docker/install-system-deps.py`. Because each `-dev` package depends on its
runtime package at exactly one version, a snapshot older than the image stops
the gate with the APT conflict instead of a failed image build. Refreshing either
pin takes one command: `python3 scripts/base_image_preflight.py --record` runs
the pinned image variants for their `libc6`/`zlib1g` versions, reads the pinned
snapshot's `Packages` indices for all four packages (every pinned suite, amd64
and arm64, checked against the hashes in each `InRelease`), and rewrites the
record. It needs Docker and network access, checks each architecture on its own,
refuses a snapshot whose `-dev` package cannot satisfy that architecture's image
or whose amd64 and arm64 versions disagree, and its diff is reviewed like any
other pin change.
Without `--record` the preflight reads only checked-in files and never builds or
fetches.

The native compiler-flags job re-reads the same record inside the pulled image
with `dpkg-query`, so a record that disagrees with the real image fails there
rather than passing every check silently.

The maintainer must review the snapshots and base digest for security updates,
refresh them when updates are needed, and run the normal dependency/security and
native build gates. Pinning is a reproducibility input, not a claim that old
packages remain secure. Update both archive timestamps in a reviewed PR and
inspect the package inventory diff; urgent security fixes use the same reviewed
release process without waiting for a routine refresh.

The Dockerfile frontend, Buildx and BuildKit are pinned. Release builds use the
source commit timestamp as `SOURCE_DATE_EPOCH`, normalize exporter timestamps,
and build hash-verified pycairo/PyGObject sources in stable source and Meson
working directories. Compiler/linker build arguments remain supported. These
build settings do not persist compiler variables in the runtime environment.

`container-repeatability.yml` creates two independent native builders per
architecture, without a shared build cache. Each builder uses the shipping
`build-native-container.sh`, loads that same build result and runs the real
non-root D-Bus smoke test with networking disabled. Each round assembles both
architectures using the shipping package adapter. Only after validating the
original provenance graph does the final job compare the SHA-256 and size of the
**complete runnable OCI tar**. A mismatch fails the required quality gate.

Execution timestamps and other truthful per-build attestations are preserved
unchanged in `dbus-event-log-container.provenance.json`, which is mandatory in the
signed release inventory. The native receipt additionally binds the tested image
config to the input archive. See [detached provenance](detached-provenance.md).
The sidecar is not expected to be byte-identical across separate builds. No SLSA
certification or host runtime hardening is inferred from this format.

A changed recipe requires new passing cold-build evidence and a new RC. Old
records establish their recorded source only. Acceptance of the actual RC and
stable promotion follow [RELEASING.md](../RELEASING.md).
