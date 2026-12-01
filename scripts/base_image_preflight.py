#!/usr/bin/env python3
"""Reject base-image and pinned-snapshot skew before any container build starts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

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


def main(argv: list[str] | None = None) -> int:
    """Report the recorded pair without building an image or fetching a package."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="checkout to verify")
    arguments = parser.parse_args(argv)
    try:
        summary, problems = verify(arguments.root)
    except PreflightError as error:
        print(f"Base image preflight failed: {error}", file=sys.stderr)
        return 1
    if problems:
        print("Base image preflight failed:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print(f"Base image preflight passed: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
