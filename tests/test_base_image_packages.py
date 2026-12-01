"""A recorded base-image version must match the image the job actually runs."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "base_image_packages", ROOT / "tests/base_image_packages.py"
)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

RECORD = {
    "schema": 1,
    "image": "python:3.14-slim",
    "digest": "sha256:" + "a" * 64,
    "snapshot": "20261125T000000Z",
    "packages": {
        "libc6": {"image": "2.41-12+deb13u5", "snapshot": "2.41-12+deb13u5"},
        "libc6-dev": {"snapshot": "2.41-12+deb13u5"},
        "zlib1g": {"image": "1:1.3.dfsg+really1.3.1-1+deb13u1", "snapshot": "1:1"},
        "zlib1g-dev": {"snapshot": "1:1"},
    },
}


def write_record(tmp_path: Path, record: dict[str, Any] | None = None) -> Path:
    """Write a record file for the check to read."""
    path = tmp_path / "base-image-packages.json"
    path.write_text(json.dumps(RECORD if record is None else record), encoding="utf-8")
    return path


def test_matching_image_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Versions read from the running image confirm the record."""
    expected = {"libc6": "2.41-12+deb13u5", "zlib1g": "1:1.3.dfsg+really1.3.1-1+deb13u1"}
    with patch.object(MODULE, "installed", return_value=expected) as query:
        assert MODULE.main([str(write_record(tmp_path))]) == 0
    query.assert_called_once_with(list(expected))
    assert "matches the record" in capsys.readouterr().out


def test_other_image_versions_fail(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A stale or mistyped record is reported with both version sets."""
    installed = {"libc6": "2.41-12+deb13u4", "zlib1g": "1:1.3.dfsg+really1.3.1-1+deb13u1"}
    with patch.object(MODULE, "installed", return_value=installed):
        assert MODULE.main([str(write_record(tmp_path))]) == 1
    error = capsys.readouterr().err
    assert "does not match" in error
    assert "2.41-12+deb13u4" in error


def test_dpkg_output_is_parsed_and_reported(tmp_path: Path) -> None:
    """The real query path keeps package names and versions exact."""
    output = "libc6 2.41-12+deb13u5\nzlib1g 1:1.3.dfsg+really1.3.1-1+deb13u1\n"
    with patch.object(MODULE.subprocess, "check_output", return_value=output) as query:
        assert MODULE.main([str(write_record(tmp_path))]) == 0
    assert query.call_args.args[0] == [
        "dpkg-query",
        "-W",
        "-f=${Package} ${Version}\n",
        "libc6",
        "zlib1g",
    ]


def test_unreadable_record_or_missing_package_fails(tmp_path: Path) -> None:
    """A record without image versions, or a failed query, is reported."""
    only_snapshot = {"packages": {"libc6": {"snapshot": "2.41-12+deb13u5"}}}
    assert MODULE.main([str(write_record(tmp_path, only_snapshot))]) == 1
    failure = subprocess.CalledProcessError(1, "dpkg-query", output="no packages found")
    with patch.object(MODULE.subprocess, "check_output", side_effect=failure):
        assert MODULE.main([str(write_record(tmp_path))]) == 1
    assert MODULE.main([str(tmp_path / "absent.json")]) == 1
