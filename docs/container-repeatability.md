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

`scripts/base_image_preflight.py` runs first in the quality gate, before any
container build, and fails when the digest-pinned image and the pinned snapshots
cannot be installed together. It compares `docker/base-image-packages.json`,
which records the image's installed `libc6` and `zlib1g` versions with the
snapshot's `libc6-dev` and `zlib1g-dev` versions, against the Dockerfile `FROM`
line and the timestamps in `docker/debian.sources` and
`docker/install-system-deps.py`. `libc6-dev` and `zlib1g-dev` depend on their
runtime package at exactly the same version, so a snapshot whose `-dev` package
is older than the image's runtime package stops the gate with the APT conflict
instead of a failed image build. Any base-image digest or snapshot refresh
requires updating that record: read the image's versions with
`docker run --rm <image> dpkg-query -W -f='${Package} ${Version}\n' libc6 zlib1g`
and the snapshot's `libc6-dev`/`zlib1g-dev` versions from its signed
`dists/trixie/main/binary-amd64/Packages` index, then rerun the preflight. The
check reads only checked-in files; it never builds, pulls or fetches anything.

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
