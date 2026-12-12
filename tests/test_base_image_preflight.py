"""Reject base-image and Debian snapshot skew before any container build runs."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import lzma
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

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
SNAPSHOT = "20261209T000000Z"
# The preflight reads the same pin the build uses; keep the fixture on it.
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
        "Types: deb\n"
        f"URIs: https://snapshot.debian.org/archive/debian/{snapshot}/\n"
        "Suites: trixie trixie-updates\n"
        "Components: main\n\n"
        "Types: deb\n"
        f"URIs: https://snapshot.debian.org/archive/debian-security/{snapshot}/\n"
        "Suites: trixie-security\n"
        "Components: main\n",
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
    assert SNAPSHOT in problems[0]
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


ARCHIVE = "https://snapshot.debian.org/archive/debian/" + SNAPSHOT


def test_record_rewrites_the_inventory_from_the_pinned_inputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One command replaces transcribing the image and snapshot versions by hand."""
    root = checkout(tmp_path)
    newer = {
        "libc6": "2.41-12+deb13u6",
        "libc6-dev": "2.41-12+deb13u6",
        "zlib1g": "1:1.4-1",
        "zlib1g-dev": "1:1.4-1",
    }
    with (
        patch.object(
            MODULE,
            "image_versions",
            return_value={"libc6": newer["libc6"], "zlib1g": newer["zlib1g"]},
        ),
        patch.object(MODULE, "snapshot_versions", return_value={"amd64": newer, "arm64": newer}),
    ):
        assert MODULE.main(["--record", "--root", str(root)]) == 0
    record = json.loads((root / "docker/base-image-packages.json").read_text(encoding="utf-8"))
    assert record["packages"] == {
        "libc6": {"image": newer["libc6"], "snapshot": newer["libc6"]},
        "libc6-dev": {"snapshot": newer["libc6-dev"]},
        "zlib1g": {"image": newer["zlib1g"], "snapshot": newer["zlib1g"]},
        "zlib1g-dev": {"snapshot": newer["zlib1g-dev"]},
    }
    assert MODULE.verify(root)[1] == []
    assert "Recorded" in capsys.readouterr().out


def test_record_refuses_a_snapshot_older_than_the_image(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Recording a snapshot APT cannot install would only move the failure later."""
    root = checkout(tmp_path)
    path = root / "docker/base-image-packages.json"
    before = path.read_text(encoding="utf-8")
    stale = {
        **AVAILABLE,
        "libc6": "2.41-12+deb13u4",
        "libc6-dev": "2.41-12+deb13u4",
    }
    with (
        patch.object(MODULE, "image_versions", return_value=INSTALLED),
        patch.object(MODULE, "snapshot_versions", return_value={"amd64": stale, "arm64": stale}),
    ):
        assert MODULE.main(["--record", "--root", str(root)]) == 1
    error = capsys.readouterr().err
    assert "libc6-dev 2.41-12+deb13u4 depends on libc6" in error
    assert "cannot downgrade" in error
    assert path.read_text(encoding="utf-8") == before


def test_record_refuses_dev_versions_that_cannot_resolve(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A snapshot whose -dev package depends on a missing version is not recorded."""
    root = checkout(tmp_path)
    path = root / "docker/base-image-packages.json"
    before = path.read_text(encoding="utf-8")
    split = {**AVAILABLE, "zlib1g-dev": "1:1.3.dfsg+really1.3.1-1+b1"}
    with (
        patch.object(MODULE, "image_versions", return_value=INSTALLED),
        patch.object(MODULE, "snapshot_versions", return_value={"amd64": split, "arm64": split}),
    ):
        assert MODULE.main(["--record", "--root", str(root)]) == 1
    assert "zlib1g-dev 1:1.3.dfsg+really1.3.1-1+b1" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == before


def test_record_validates_each_architecture_separately(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A lagging arm64 index cannot hide behind a newer amd64 one."""
    root = checkout(tmp_path)
    path = root / "docker/base-image-packages.json"
    before = path.read_text(encoding="utf-8")
    behind = {
        **AVAILABLE,
        "libc6": "2.41-12+deb13u4",
        "libc6-dev": "2.41-12+deb13u4",
    }
    with (
        patch.object(MODULE, "image_versions", return_value=INSTALLED),
        patch.object(
            MODULE, "snapshot_versions", return_value={"amd64": AVAILABLE, "arm64": behind}
        ),
    ):
        assert MODULE.main(["--record", "--root", str(root)]) == 1
    error = capsys.readouterr().err
    assert "arm64: libc6-dev 2.41-12+deb13u4" in error
    assert "amd64:" not in error
    assert path.read_text(encoding="utf-8") == before


def test_record_refuses_architectures_that_disagree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One recorded version cannot describe two architectures that differ."""
    root = checkout(tmp_path)
    path = root / "docker/base-image-packages.json"
    before = path.read_text(encoding="utf-8")
    ahead = {
        **AVAILABLE,
        "libc6": "2.41-12+deb13u6",
        "libc6-dev": "2.41-12+deb13u6",
    }
    with (
        patch.object(MODULE, "image_versions", return_value=INSTALLED),
        patch.object(
            MODULE, "snapshot_versions", return_value={"amd64": AVAILABLE, "arm64": ahead}
        ),
    ):
        assert MODULE.main(["--record", "--root", str(root)]) == 1
    assert "libc6 2.41-12+deb13u5 on amd64 but 2.41-12+deb13u6 on arm64" in (
        capsys.readouterr().err
    )
    assert path.read_text(encoding="utf-8") == before


def test_record_refuses_image_variants_that_disagree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One recorded image version cannot describe two differing image variants."""
    root = checkout(tmp_path)
    path = root / "docker/base-image-packages.json"
    before = path.read_text(encoding="utf-8")
    behind = {**INSTALLED, "libc6": "2.41-12+deb13u4"}
    with (
        patch.object(
            MODULE,
            "image_versions",
            side_effect=lambda reference, architecture: (
                INSTALLED if architecture == "amd64" else behind
            ),
        ),
        patch.object(
            MODULE, "snapshot_versions", return_value={"amd64": AVAILABLE, "arm64": AVAILABLE}
        ),
    ):
        assert MODULE.main(["--record", "--root", str(root)]) == 1
    assert "libc6 2.41-12+deb13u5 installed on amd64 but 2.41-12+deb13u4 on arm64" in (
        capsys.readouterr().err
    )
    assert path.read_text(encoding="utf-8") == before


def test_highest_version_follows_dpkg_ordering(capsys: pytest.CaptureFixture[str]) -> None:
    """The recorded version is the one APT installs, not the string maximum."""
    found = {
        "libc6": {"2.41-12+deb13u4", "2.41-12+deb13u10"},
        "libc6-dev": {"2.41-12+deb13u10"},
        "zlib1g": {"1:1.3-1"},
        "zlib1g-dev": {"1:1.3-1"},
    }
    assert MODULE.highest(found, SNAPSHOT) == {
        "libc6": "2.41-12+deb13u10",
        "libc6-dev": "2.41-12+deb13u10",
        "zlib1g": "1:1.3-1",
        "zlib1g-dev": "1:1.3-1",
    }
    assert "recording 2.41-12+deb13u10" in capsys.readouterr().out
    with pytest.raises(MODULE.PreflightError, match="offers no libc6-dev"):
        MODULE.highest({**found, "libc6-dev": set()}, SNAPSHOT)


def test_index_is_checked_against_the_snapshot_release() -> None:
    """The downloaded index must be the one the snapshot publishes."""
    index = lzma.compress(
        b"Package: libc6\nVersion: 2.41-12+deb13u5\nArchitecture: amd64\n\n"
        b"Package: gcc\nVersion: 14\n\n"
    )
    digest = hashlib.sha256(index).hexdigest()
    release = f"SHA256:\n {digest} {len(index)} main/binary-amd64/Packages.xz\n"
    with patch.object(MODULE, "fetch", side_effect=[release.encode(), index]):
        found = MODULE.index_versions(ARCHIVE, "trixie", "main", "amd64")
    assert found["libc6"] == {"2.41-12+deb13u5"}
    assert found["libc6-dev"] == set()
    tampered = release.replace(digest, "0" * 64).encode()
    with (
        patch.object(MODULE, "fetch", side_effect=[tampered, index]),
        pytest.raises(MODULE.PreflightError, match="does not match its published"),
    ):
        MODULE.index_versions(ARCHIVE, "trixie", "main", "amd64")
    with (
        patch.object(MODULE, "fetch", return_value=release.encode()),
        pytest.raises(MODULE.PreflightError, match=r"lists no main/binary-arm64/Packages.xz"),
    ):
        MODULE.index_versions(ARCHIVE, "trixie", "main", "arm64")


def test_image_versions_runs_the_pinned_platform_once() -> None:
    """Each architecture's variant is executed once, and failures name the error."""
    output = types.SimpleNamespace(
        returncode=0, stdout="libc6 2.41-12+deb13u5\nzlib1g 1:1.3.dfsg+really1.3.1-1+deb13u1\n"
    )
    with patch.object(MODULE.subprocess, "run", return_value=output) as run:
        assert MODULE.image_versions(REFERENCE, "arm64") == INSTALLED
    command = run.call_args.args[0]
    assert command[:7] == [
        "docker",
        "run",
        "--rm",
        "--pull=missing",
        "--platform",
        "linux/arm64",
        REFERENCE,
    ]
    assert command[8:] == [
        "-W",
        "-f=${Package} ${Version}\n",
        "libc6",
        "zlib1g",
    ]
    refused = types.SimpleNamespace(returncode=125, stdout="", stderr="daemon is not running")
    with (
        patch.object(MODULE.subprocess, "run", return_value=refused),
        pytest.raises(MODULE.PreflightError, match="daemon is not running"),
    ):
        MODULE.image_versions(REFERENCE, "amd64")
    with (
        patch.object(MODULE.subprocess, "run", side_effect=FileNotFoundError("docker")),
        pytest.raises(MODULE.PreflightError, match="cannot run docker"),
    ):
        MODULE.image_versions(REFERENCE, "amd64")


def test_checked_in_record_is_what_record_renders() -> None:
    """--record reproduces the committed file byte for byte from the same data."""
    path = ROOT / "docker/base-image-packages.json"
    text = path.read_text(encoding="utf-8")
    record = json.loads(text)
    rebuilt = MODULE.build_record(
        record["image"],
        record["digest"],
        record["snapshot"],
        {name: entry["image"] for name, entry in record["packages"].items() if "image" in entry},
        {name: entry["snapshot"] for name, entry in record["packages"].items()},
    )
    assert json.dumps(rebuilt, indent=2) + "\n" == text


def test_archives_come_from_the_pinned_sources(tmp_path: Path) -> None:
    """The suites and components read are exactly the ones the build uses."""
    archives = MODULE.read_archives(ROOT / "docker/debian.sources")
    assert [
        (uri.rsplit("/", 1)[-1], suites, components) for uri, suites, components in archives
    ] == [
        (SNAPSHOT, ("trixie", "trixie-updates"), ("main",)),
        (SNAPSHOT, ("trixie-security",), ("main",)),
    ]
    broken = tmp_path / "debian.sources"
    broken.write_text(
        f"URIs: https://snapshot.debian.org/archive/debian/{SNAPSHOT}/\n", encoding="utf-8"
    )
    with pytest.raises(MODULE.PreflightError, match="suites and components"):
        MODULE.read_archives(broken)
