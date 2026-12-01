"""Reject base-image and Debian snapshot skew before any container build runs."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/base_image_preflight.py"
SPEC = importlib.util.spec_from_file_location("base_image_preflight", SCRIPT)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
# The module defines a dataclass, which resolves its annotations through sys.modules.
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

DIGEST = "sha256:" + "a" * 64
REFERENCE = "python:3.14-slim@" + DIGEST
SNAPSHOT = "20261125T000000Z"
AVAILABLE = {
    "libc6": "2.41-12+deb13u5",
    "libc6-dev": "2.41-12+deb13u5",
    "zlib1g": "1:1.3.dfsg+really1.3.1-1+deb13u1",
    "zlib1g-dev": "1:1.3.dfsg+really1.3.1-1+deb13u1",
}
INSTALLED = {"libc6": "2.41-12+deb13u5", "zlib1g": "1:1.3.dfsg+really1.3.1-1+deb13u1"}


def packages(
    available: dict[str, str] | None = None,
    installed: dict[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """Build one recorded package block from snapshot and image versions."""
    available = dict(AVAILABLE if available is None else available)
    installed = dict(INSTALLED if installed is None else installed)
    block: dict[str, dict[str, str]] = {}
    for name, version in available.items():
        entry = {"snapshot": version}
        if name in installed:
            entry["image"] = installed[name]
        block[name] = entry
    return block


def checkout(
    tmp_path: Path,
    *,
    reference: str = "python:3.14-slim",
    digest: str = DIGEST,
    snapshot: str = SNAPSHOT,
    block: dict[str, dict[str, str]] | None = None,
) -> Path:
    """Write a minimal checkout whose pins and records a test can skew."""
    (tmp_path / "docker").mkdir(parents=True, exist_ok=True)
    (tmp_path / "Dockerfile").write_text(f"FROM {reference}@{digest}\n", encoding="utf-8")
    (tmp_path / "docker/debian.sources").write_text(
        f"URIs: https://snapshot.debian.org/archive/debian/{snapshot}/\n"
        f"URIs: https://snapshot.debian.org/archive/debian-security/{snapshot}/\n",
        encoding="utf-8",
    )
    (tmp_path / "docker/install-system-deps.py").write_text(
        f'SNAPSHOT = "https://snapshot.debian.org/archive/debian/{snapshot}/"\n'
        f'ARCHIVES = ("https://snapshot.debian.org/archive/debian-security/{snapshot}/",)\n',
        encoding="utf-8",
    )
    rewrite_record(tmp_path, packages=packages() if block is None else block)
    return tmp_path


def rewrite_record(root: Path, **changes: Any) -> None:
    """Change one field of the recorded inventory without rebuilding the checkout."""
    path = root / "docker/base-image-packages.json"
    record: dict[str, Any] = {
        "schema": 1,
        "image": "python:3.14-slim",
        "digest": DIGEST,
        "snapshot": SNAPSHOT,
        "packages": packages(),
    }
    if path.exists():
        record = json.loads(path.read_text(encoding="utf-8"))
    record.update(changes)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_repository_records_the_pinned_image_and_snapshot(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The checked-in image, snapshot pins and inventory agree today."""
    _, problems = MODULE.verify(ROOT)
    assert problems == []
    assert MODULE.main(["--root", str(ROOT)]) == 0
    assert "Base image preflight passed" in capsys.readouterr().out


def test_new_base_image_digest_fails_before_any_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Renovate digest bump fails until the recorded versions are refreshed."""
    bumped = "sha256:" + "b" * 64
    root = checkout(tmp_path, digest=bumped)
    _, problems = MODULE.verify(root)
    assert len(problems) == 1
    assert bumped in problems[0]
    assert "libc6" in problems[0]
    assert MODULE.main(["--root", str(root)]) == 1
    assert "preflight failed" in capsys.readouterr().err


def test_changed_base_image_tag_fails(tmp_path: Path) -> None:
    """Moving to another image line requires a recorded inventory for it."""
    root = checkout(tmp_path, reference="python:3.15-slim")
    _, problems = MODULE.verify(root)
    assert len(problems) == 1
    assert "Dockerfile runs python:3.15-slim" in problems[0]
    assert "records python:3.14-slim" in problems[0]


def test_snapshot_refresh_without_inventory_update_fails(tmp_path: Path) -> None:
    """Refreshing only the pinned timestamps fails with the recorded snapshot."""
    root = checkout(tmp_path)
    for name in ("docker/debian.sources", "docker/install-system-deps.py"):
        path = root / name
        path.write_text(
            path.read_text(encoding="utf-8").replace(SNAPSHOT, "20261201T000000Z"),
            encoding="utf-8",
        )
    _, problems = MODULE.verify(root)
    assert len(problems) == 1
    assert "20261125T000000Z" in problems[0]
    assert "20261201T000000Z" in problems[0]


def test_older_dev_package_than_installed_runtime_is_skew(tmp_path: Path) -> None:
    """The observed trixie regression is rejected with the APT conflict."""
    root = checkout(
        tmp_path,
        block=packages(
            available={
                **AVAILABLE,
                "libc6": "2.41-12+deb13u4",
                "libc6-dev": "2.41-12+deb13u4",
            }
        ),
    )
    _, problems = MODULE.verify(root)
    assert problems == [
        "libc6-dev 2.41-12+deb13u4 depends on libc6 (= 2.41-12+deb13u4) but the base image "
        "installs libc6 2.41-12+deb13u5, which APT cannot downgrade; refresh the snapshot "
        "pins or the base image"
    ]


def test_newer_dev_package_than_installed_runtime_is_allowed(tmp_path: Path) -> None:
    """A snapshot ahead of the image upgrades both packages together."""
    root = checkout(
        tmp_path,
        block=packages(
            available={
                **AVAILABLE,
                "libc6": "2.41-12+deb13u6",
                "libc6-dev": "2.41-12+deb13u6",
            },
            installed={**INSTALLED, "libc6": "2.41-12+deb13u5"},
        ),
    )
    _, problems = MODULE.verify(root)
    assert problems == []


def test_snapshot_dev_package_must_depend_on_its_own_version(tmp_path: Path) -> None:
    """A -dev record that cannot resolve inside the snapshot is rejected."""
    root = checkout(
        tmp_path,
        block=packages(available={**AVAILABLE, "zlib1g-dev": "1:1.3.dfsg+really1.3.1-1+b1"}),
    )
    _, problems = MODULE.verify(root)
    assert len(problems) == 1
    assert "zlib1g-dev 1:1.3.dfsg+really1.3.1-1+b1" in problems[0]
    assert "zlib1g (= 1:1.3.dfsg+really1.3.1-1+b1)" in problems[0]


def test_version_comparison_follows_dpkg_ordering() -> None:
    """Epoch, tilde, numeric run and revision order match dpkg."""
    before = [
        ("2.41-12+deb13u4", "2.41-12+deb13u5"),
        ("1.0~rc1", "1.0"),
        ("1.0", "1.0a"),
        ("1.0-1", "1.0-2"),
        ("1.0", "1.10"),
        ("1.0.0", "1.0.1"),
        ("1.3.dfsg+really1.3.1-1+b1", "1.3.dfsg+really1.3.1-1+deb13u1"),
        ("2.0", "1:0.1"),
        ("1.0", "1.0-0.1"),
    ]
    for left, right in before:
        assert MODULE.compare_versions(left, right) == -1, (left, right)
        assert MODULE.compare_versions(right, left) == 1, (right, left)
    for equal in (
        ("1.0", "1.0-0"),
        ("1:1.0", "1:1.0"),
        ("1.0", "1.00"),
        ("2.41-12+deb13u5", "2.41-12+deb13u5"),
    ):
        assert MODULE.compare_versions(*equal) == 0, equal


def test_dockerfile_requires_one_digest_pinned_base(tmp_path: Path) -> None:
    """A missing or digest-less FROM stops before any version comparison."""
    path = tmp_path / "Dockerfile"
    for content, message in (
        ("", "expected exactly one base image"),
        ("FROM python:3.14-slim\nFROM debian:trixie\n", "expected exactly one base image"),
        ("FROM python:3.14-slim\n", "pin the base image by tag and digest"),
    ):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(MODULE.PreflightError, match=message):
            MODULE.read_dockerfile(path)
    path.write_text(f"# Build stage\nFROM {REFERENCE} AS build\n", encoding="utf-8")
    assert MODULE.read_dockerfile(path) == tuple(REFERENCE.split("@"))


def test_malformed_record_is_rejected(tmp_path: Path) -> None:
    """A hand-edited record that no longer describes the pins fails loudly."""
    cases: tuple[tuple[dict[str, Any], str], ...] = (
        ({"schema": 2}, "schema 1"),
        ({"digest": "latest"}, "invalid digest"),
        ({"packages": {**packages(), "gcc": {"snapshot": "1.0"}}}, "exactly the packages"),
        ({"packages": {**packages(), "libc6": {"snapshot": "2.41-12+deb13u5"}}}, "no installed"),
        (
            {"packages": {**packages(), "zlib1g": {"image": "1.3 beta", "snapshot": "1.3"}}},
            "invalid image version",
        ),
    )
    for index, (change, message) in enumerate(cases):
        root = checkout(tmp_path / str(index))
        rewrite_record(root, **change)
        with pytest.raises(MODULE.PreflightError, match=message):
            MODULE.verify(root)
    broken = checkout(tmp_path / "json")
    (broken / "docker/base-image-packages.json").write_text("{", encoding="utf-8")
    with pytest.raises(MODULE.PreflightError, match="invalid JSON"):
        MODULE.verify(broken)
