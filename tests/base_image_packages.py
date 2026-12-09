#!/usr/bin/env python3
"""Confirm the recorded base-image package versions inside the pinned image."""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404
import sys
from pathlib import Path


class RecordError(ValueError):
    """The record cannot be compared with the running image."""


def recorded(path: Path) -> dict[str, str]:
    """Return the versions the record claims for the running image."""
    record = json.loads(path.read_text(encoding="utf-8"))
    packages = record["packages"]
    versions = {
        name: entry["image"]
        for name, entry in packages.items()
        if isinstance(entry, dict) and "image" in entry
    }
    if not versions:
        raise RecordError(f"{path}: no recorded image package versions")
    return versions


def installed(names: list[str]) -> dict[str, str]:
    """Query this image's dpkg database for the recorded packages."""
    try:
        output = subprocess.check_output(  # nosec B603, B607 - fixed argv, no shell
            ["dpkg-query", "-W", "-f=${Package} ${Version}\n", *names],
            stderr=subprocess.STDOUT,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        raise RecordError(error.output.strip()) from error
    return dict(line.split(" ", 1) for line in output.splitlines())


def main(argv: list[str] | None = None) -> int:
    """Fail when the running image and the recorded versions disagree."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    arguments = parser.parse_args(argv)
    try:
        expected = recorded(arguments.record)
        actual = installed(list(expected))
    except (OSError, ValueError, KeyError) as error:
        sys.stderr.write(f"Base image record cannot be confirmed: {error}\n")
        return 1
    if actual != expected:
        sys.stderr.write(
            f"Base image does not match the record: recorded {expected}, installed {actual}\n"
        )
        return 1
    sys.stdout.write(f"Base image matches the record: {actual}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
