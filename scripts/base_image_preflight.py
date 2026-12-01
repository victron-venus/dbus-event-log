#!/usr/bin/env python3
"""Reject base-image and pinned-snapshot skew before any container build starts."""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from functools import cmp_to_key
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = "Dockerfile"
INVENTORY = "docker/base-image-packages.json"
SOURCES = "docker/debian.sources"
INSTALLER = "docker/install-system-deps.py"
# The -dev packages depend on their runtime package at exactly the same version,
# so an image that already installs a newer runtime cannot accept them.
PAIRS = (("libc6", "libc6-dev"), ("zlib1g", "zlib1g-dev"))
IMAGE_REFERENCE = re.compile(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9][A-Za-z0-9._-]*")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SNAPSHOT_TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
SNAPSHOT_URL = re.compile(
    r"snapshot\.debian\.org/archive/(debian|debian-security)/([0-9]{8}T[0-9]{6}Z)/"
)
VERSION = re.compile(r"[0-9][A-Za-z0-9.+~:-]*")
FROM = re.compile(
    r"FROM\s+([^\s@]+)@(sha256:[0-9a-f]{64})(?:\s+AS\s+\w+)?", re.IGNORECASE
)
ARCHITECTURES = ("amd64", "arm64")
RELEASE_LIMIT = 4 * 1024 * 1024
INDEX_LIMIT = 64 * 1024 * 1024
RELEASE_HASH = re.compile(r"^ ([0-9a-f]{64}) +(\d+) (\S+)$", re.MULTILINE)
PACKAGE_FIELDS = ("Package", "Version")
SNAPSHOT_ARCHIVE = re.compile(
    r"https://snapshot\.debian\.org/archive/(?:debian|debian-security)/[0-9]{8}T[0-9]{6}Z"
)
Archives = list[tuple[str, tuple[str, ...], tuple[str, ...]]]


class PreflightError(ValueError):
    """The recorded preflight inputs cannot be read or trusted."""


@dataclass(frozen=True)
class Inventory:
    """Versions recorded for one base image and one pinned snapshot."""

    image: str
    digest: str
    snapshot: str
    installed: dict[str, str]
    available: dict[str, str]

    def reference(self) -> str:
        """Describe the recorded base image for diagnostics."""
        return f"{self.image}@{self.digest} with snapshot {self.snapshot}"


def read_text(path: Path) -> str:
    """Read one checked-in input, reporting a missing or unreadable file."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise PreflightError(f"{path}: {error.strerror or error}") from error


def read_dockerfile(path: Path) -> tuple[str, str]:
    """Return the single digest-pinned base image reference and its digest."""
    statements = [
        line
        for line in (part.strip() for part in read_text(path).splitlines())
        if line and line.split(None, 1)[0].upper() == "FROM"
    ]
    if len(statements) != 1:
        raise PreflightError(
            f"{path}: expected exactly one base image, found {len(statements)}"
        )
    match = FROM.fullmatch(statements[0])
    if match is None:
        raise PreflightError(
            f"{path}: pin the base image by tag and digest: {statements[0]}"
        )
    return match.group(1), match.group(2)


def read_inventory(path: Path) -> Inventory:
    """Validate the recorded base-image and snapshot package versions."""
    try:
        record = json.loads(read_text(path))
    except ValueError as error:
        raise PreflightError(f"{path}: invalid JSON ({error})") from error
    if not isinstance(record, dict) or record.get("schema") != 1:
        raise PreflightError(f"{path}: expected a schema 1 record")
    if set(record) != {"schema", "image", "digest", "snapshot", "packages"}:
        raise PreflightError(
            f"{path}: expected exactly schema, image, digest, snapshot, packages"
        )
    image, digest, snapshot = record["image"], record["digest"], record["snapshot"]
    for value, pattern, label in (
        (image, IMAGE_REFERENCE, "image"),
        (digest, DIGEST, "digest"),
        (snapshot, SNAPSHOT_TIMESTAMP, "snapshot"),
    ):
        if not isinstance(value, str) or pattern.fullmatch(value) is None:
            raise PreflightError(f"{path}: invalid {label} {value!r}")
    packages = record["packages"]
    names = {name for pair in PAIRS for name in pair}
    if not isinstance(packages, dict) or set(packages) != names:
        raise PreflightError(f"{path}: expected exactly the packages {sorted(names)}")
    installed: dict[str, str] = {}
    available: dict[str, str] = {}
    for name, entry in packages.items():
        if not isinstance(entry, dict) or not set(entry) <= {"image", "snapshot"}:
            raise PreflightError(
                f"{path}: {name} must record only image and snapshot versions"
            )
        if "snapshot" not in entry:
            raise PreflightError(f"{path}: {name} has no snapshot version")
        for source, version in entry.items():
            if not isinstance(version, str) or VERSION.fullmatch(version) is None:
                raise PreflightError(
                    f"{path}: {name} has an invalid {source} version {version!r}"
                )
        available[name] = entry["snapshot"]
        if "image" in entry:
            installed[name] = entry["image"]
    missing = [runtime for runtime, _ in PAIRS if runtime not in installed]
    if missing:
        raise PreflightError(f"{path}: no installed image version for {missing}")
    return Inventory(image, digest, snapshot, installed, available)


def read_snapshot(sources: Path, installer: Path) -> str:
    """Require the sources and the installer to pin one Debian snapshot pair."""
    pinned: list[str] = []
    for path in (sources, installer):
        entries = SNAPSHOT_URL.findall(read_text(path))
        if {archive for archive, _ in entries} != {"debian", "debian-security"}:
            raise PreflightError(
                f"{path}: expected Debian and debian-security snapshot URLs"
            )
        timestamps = {timestamp for _, timestamp in entries}
        if len(timestamps) != 1:
            raise PreflightError(
                f"{path}: snapshot timestamps disagree ({', '.join(sorted(timestamps))})"
            )
        pinned.append(timestamps.pop())
    if len(set(pinned)) != 1:
        raise PreflightError(
            f"{sources} pins {pinned[0]} but {installer} pins {pinned[1]}"
        )
    return pinned[0]


def is_digit(character: str) -> bool:
    """Accept only the ASCII digits dpkg compares numerically."""
    return character.isascii() and character.isdigit()


def order(character: str) -> int:
    """Rank one non-digit character exactly as dpkg does."""
    if not character or is_digit(character):
        return 0
    if character == "~":
        return -1
    if character.isascii() and character.isalpha():
        return ord(character)
    return ord(character) + 256


def compare_fragment(left: str, right: str) -> int:
    """Compare upstream or revision text with dpkg's alternating-run rules."""
    left_index = right_index = 0
    while left_index < len(left) or right_index < len(right):
        while (left_index < len(left) and not is_digit(left[left_index])) or (
            right_index < len(right) and not is_digit(right[right_index])
        ):
            difference = order(
                left[left_index] if left_index < len(left) else ""
            ) - order(right[right_index] if right_index < len(right) else "")
            if difference:
                return 1 if difference > 0 else -1
            left_index += 1
            right_index += 1
        while left_index < len(left) and left[left_index] == "0":
            left_index += 1
        while right_index < len(right) and right[right_index] == "0":
            right_index += 1
        first_difference = 0
        while (
            left_index < len(left)
            and right_index < len(right)
            and is_digit(left[left_index])
            and is_digit(right[right_index])
        ):
            if not first_difference:
                first_difference = ord(left[left_index]) - ord(right[right_index])
            left_index += 1
            right_index += 1
        if left_index < len(left) and is_digit(left[left_index]):
            return 1
        if right_index < len(right) and is_digit(right[right_index]):
            return -1
        if first_difference:
            return 1 if first_difference > 0 else -1
    return 0


def split_version(version: str) -> tuple[int, str, str]:
    """Split a Debian version into epoch, upstream version and revision."""
    epoch_text, separator, rest = version.partition(":")
    epoch = 0
    if separator:
        if not epoch_text.isdigit():
            raise PreflightError(f"invalid epoch in version {version!r}")
        epoch = int(epoch_text)
        version = rest
    upstream, separator, revision = version.rpartition("-")
    if not separator:
        return epoch, version, ""
    return epoch, upstream, revision


def compare_versions(left: str, right: str) -> int:
    """Return -1, 0 or 1 when left sorts before, with, or after right."""
    left_epoch, left_upstream, left_revision = split_version(left)
    right_epoch, right_upstream, right_revision = split_version(right)
    if left_epoch != right_epoch:
        return 1 if left_epoch > right_epoch else -1
    return compare_fragment(left_upstream, right_upstream) or compare_fragment(
        left_revision, right_revision
    )


def verify(root: Path) -> tuple[str, list[str]]:
    """Compare the base image, the snapshot pins and their recorded versions."""
    image, digest = read_dockerfile(root / DOCKERFILE)
    record = read_inventory(root / INVENTORY)
    snapshot = read_snapshot(root / SOURCES, root / INSTALLER)
    summary = record.reference()
    problems: list[str] = []
    if snapshot != record.snapshot:
        problems.append(
            f"{INVENTORY} records snapshot {record.snapshot} but the pinned archives use "
            f"{snapshot}; record the new snapshot's package versions"
        )
    if image != record.image:
        problems.append(
            f"{DOCKERFILE} runs {image} but {INVENTORY} records {record.image}"
        )
    if digest != record.digest:
        problems.append(
            f"{DOCKERFILE} pins {digest} but {INVENTORY} records {record.digest}; inspect the "
            "new image's libc6 and zlib1g versions, then record them with the snapshot's "
            "libc6-dev and zlib1g-dev versions"
        )
    if problems:
        return summary, problems
    for runtime, development in PAIRS:
        available = record.available[development]
        matching = record.available[runtime]
        if available != matching:
            problems.append(
                f"{development} {available} in snapshot {snapshot} depends on "
                f"{runtime} (= {available}) but the snapshot offers {matching}"
            )
            continue
        installed = record.installed[runtime]
        if compare_versions(available, installed) < 0:
            problems.append(
                f"{development} {available} depends on {runtime} (= {available}) but the base "
                f"image installs {runtime} {installed}, which APT cannot downgrade; refresh "
                "the snapshot pins or the base image"
            )
    return summary, problems


def read_archives(sources: Path) -> Archives:
    """Return each pinned archive with the suites and components it serves."""
    archives: Archives = []
    for stanza in read_text(sources).split("\n\n"):
        fields: dict[str, list[str]] = {}
        for line in stanza.splitlines():
            if line.startswith("#") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            fields[key.strip().lower()] = value.split()
        if not fields:
            continue
        uris = [uri.rstrip("/") for uri in fields.get("uris", [])]
        suites = tuple(fields.get("suites", []))
        components = tuple(fields.get("components", []))
        if len(uris) != 1 or SNAPSHOT_ARCHIVE.fullmatch(uris[0]) is None:
            raise PreflightError(
                f"{sources}: expected one Debian snapshot URI per stanza"
            )
        if not suites or not components:
            raise PreflightError(
                f"{sources}: expected suites and components for {uris[0]}"
            )
        archives.append((uris[0], suites, components))
    if len(archives) != 2:
        raise PreflightError(
            f"{sources}: expected Debian and debian-security snapshots"
        )
    return archives


def fetch(url: str, limit: int) -> bytes:
    """Read one bounded document from the pinned snapshots."""
    try:
        # Only https://snapshot.debian.org URLs built from the pins reach here.
        with urllib.request.urlopen(url, timeout=60) as response:
            body: bytes = response.read(limit + 1)
    except OSError as error:
        raise PreflightError(f"{url}: {error}") from error
    if len(body) > limit:
        raise PreflightError(f"{url}: exceeds {limit} bytes")
    return body


def parse_versions(index: bytes, label: str) -> dict[str, set[str]]:
    """Collect the recorded packages' versions from one Packages index."""
    try:
        text = lzma.decompress(index).decode("utf-8")
    except (lzma.LZMAError, UnicodeDecodeError) as error:
        raise PreflightError(f"{label}: unreadable package index ({error})") from error
    found: dict[str, set[str]] = {name: set() for pair in PAIRS for name in pair}
    for stanza in text.split("\n\n"):
        fields = {
            key: value.strip()
            for key, _, value in (line.partition(":") for line in stanza.splitlines())
            if key in PACKAGE_FIELDS
        }
        name = fields.get("Package", "")
        version = fields.get("Version", "")
        if name in found and version:
            found[name].add(version)
    return found


def index_versions(
    archive: str, suite: str, component: str, architecture: str
) -> dict[str, set[str]]:
    """Read one index, checked against the hashes the snapshot publishes for it."""
    release = fetch(f"{archive}/dists/{suite}/InRelease", RELEASE_LIMIT)
    path = f"{component}/binary-{architecture}/Packages.xz"
    published = {
        name: (digest, int(size))
        for digest, size, name in RELEASE_HASH.findall(
            release.decode("utf-8", "replace")
        )
    }
    if path not in published:
        raise PreflightError(f"{archive}/dists/{suite}/InRelease lists no {path}")
    digest, size = published[path]
    index = fetch(f"{archive}/dists/{suite}/{path}", INDEX_LIMIT)
    if len(index) != size or hashlib.sha256(index).hexdigest() != digest:
        raise PreflightError(
            f"{path} in {suite} does not match its published InRelease hashes"
        )
    return parse_versions(index, f"{suite} {architecture}")


def highest(found: dict[str, set[str]], snapshot: str) -> dict[str, str]:
    """Choose the version APT would install for every recorded package."""
    chosen: dict[str, str] = {}
    for name, versions in found.items():
        if not versions:
            raise PreflightError(f"snapshot {snapshot} offers no {name}")
        chosen[name] = max(versions, key=cmp_to_key(compare_versions))
        if len(versions) > 1:
            print(
                f"{name}: snapshot {snapshot} offers {', '.join(sorted(versions))}; "
                f"recording {chosen[name]}"
            )
    return chosen


def snapshot_versions(archives: Archives, snapshot: str) -> dict[str, dict[str, str]]:
    """Read every pinned suite and keep, per platform, the highest version offered."""
    found: dict[str, dict[str, set[str]]] = {
        architecture: {name: set() for pair in PAIRS for name in pair}
        for architecture in ARCHITECTURES
    }
    for archive, suites, components in archives:
        for suite in suites:
            for component in components:
                for architecture in ARCHITECTURES:
                    print(f"Reading {suite} {component} {architecture} from {snapshot}")
                    versions = index_versions(archive, suite, component, architecture)
                    for name, offered in versions.items():
                        found[architecture][name] |= offered
    return {
        architecture: highest(versions, f"{snapshot} {architecture}")
        for architecture, versions in found.items()
    }


def image_versions(reference: str) -> dict[str, str]:
    """Read the pinned image's installed versions by running it once."""
    runtimes = [runtime for runtime, _ in PAIRS]
    command = [
        "docker",
        "run",
        "--rm",
        "--pull=missing",
        reference,
        "dpkg-query",
        "-W",
        "-f=${Package} ${Version}\n",
        *runtimes,
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as error:
        raise PreflightError(f"cannot run docker: {error}") from error
    if result.returncode:
        detail = result.stderr.strip() or f"docker exited with {result.returncode}"
        raise PreflightError(f"cannot read {reference} package versions: {detail}")
    versions = {
        name: version
        for name, _, version in (
            line.partition(" ") for line in result.stdout.splitlines()
        )
    }
    missing = [runtime for runtime in runtimes if runtime not in versions]
    if missing:
        raise PreflightError(f"{reference} does not install {missing}")
    return versions


def build_record(
    image: str,
    digest: str,
    snapshot: str,
    installed: dict[str, str],
    available: dict[str, str],
) -> dict[str, Any]:
    """Render the inventory document for one image and snapshot pair."""
    packages: dict[str, dict[str, str]] = {}
    for runtime, development in PAIRS:
        packages[runtime] = {
            "image": installed[runtime],
            "snapshot": available[runtime],
        }
        packages[development] = {"snapshot": available[development]}
    return {
        "schema": 1,
        "image": image,
        "digest": digest,
        "snapshot": snapshot,
        "packages": packages,
    }


def record(root: Path) -> str:
    """Rewrite the record from the pinned image and the pinned snapshot indices."""
    image, digest = read_dockerfile(root / DOCKERFILE)
    snapshot = read_snapshot(root / SOURCES, root / INSTALLER)
    archives = read_archives(root / SOURCES)
    installed = image_versions(f"{image}@{digest}")
    offered = snapshot_versions(archives, snapshot)
    for architecture, available in offered.items():
        for runtime, development in PAIRS:
            if available[development] != available[runtime]:
                raise PreflightError(
                    f"{development} {available[development]} in snapshot {snapshot} for "
                    f"{architecture} depends on {runtime} (= {available[development]}) but "
                    f"the snapshot offers {available[runtime]}; pick another snapshot"
                )
            if compare_versions(available[runtime], installed[runtime]) < 0:
                raise PreflightError(
                    f"{development} {available[runtime]} in snapshot {snapshot} for "
                    f"{architecture} is older than {runtime} {installed[runtime]} in "
                    f"{image}@{digest}; pick a newer snapshot or base image"
                )
    available = offered[ARCHITECTURES[0]]
    for architecture in ARCHITECTURES[1:]:
        disagreements = [
            f"{name} {available[name]} but {offered[architecture][name]}"
            for name in available
            if offered[architecture][name] != available[name]
        ]
        if disagreements:
            raise PreflightError(
                f"snapshot {snapshot} offers different versions on {ARCHITECTURES[0]} and "
                f"{architecture} ({'; '.join(disagreements)}); pick a snapshot that offers "
                "one version of each package for both"
            )
    document = build_record(image, digest, snapshot, installed, available)
    (root / INVENTORY).write_text(
        json.dumps(document, indent=2) + "\n", encoding="utf-8"
    )
    return Inventory(image, digest, snapshot, installed, available).reference()


def main(argv: list[str] | None = None) -> int:
    """Verify the recorded pair, or rewrite it from the pinned inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout to verify")
    parser.add_argument(
        "--record",
        action="store_true",
        help="rewrite the record from the pinned image and snapshot",
    )
    arguments = parser.parse_args(argv)
    label = "Base image record" if arguments.record else "Base image preflight"
    try:
        if arguments.record:
            summary = record(arguments.root)
            problems = verify(arguments.root)[1]
            if problems:
                print(f"{label} failed:", file=sys.stderr)
                for problem in problems:
                    print(f"- {problem}", file=sys.stderr)
                return 1
            print(f"Recorded {summary}")
            return 0
        summary, problems = verify(arguments.root)
    except PreflightError as error:
        print(f"{label} failed: {error}", file=sys.stderr)
        return 1
    if problems:
        print(f"{label} failed:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print(f"Base image preflight passed: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
