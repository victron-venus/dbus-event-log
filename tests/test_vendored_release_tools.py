"""Exercise vendored release helpers inside the measured source boundary."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import runpy
import shutil
import sys
import tarfile
import tempfile
import types
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str, relative: str) -> types.ModuleType:
    """Load one vendored script without changing the module search path."""
    path = ROOT / relative
    if not path.exists():
        return types.ModuleType(name)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {relative}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WEB_METADATA = load_script("write_web_build_metadata", "scripts/write_web_build_metadata.py")
NATIVE_INSTALLER = load_script("install_native", "docker/install-native.py")
WORKFLOW_CONTRACTS = load_script("release_workflow_contracts", "scripts/workflow_contracts.py")


@unittest.skipUnless(
    (ROOT / "scripts/write_web_build_metadata.py").exists(),
    "vendored scripts are not packaged in the sdist",
)
class WebBuildMetadataTests(unittest.TestCase):
    """Record exact hashes for web build output inside its checkout."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root / "package.json").write_text(
            '{"name": "demo-web", "version": "1.2.3"}\n', encoding="utf-8"
        )
        self.script = self.root / "scripts/write_web_build_metadata.py"
        self.script.parent.mkdir()
        self.script.write_text("", encoding="utf-8")
        self.enterContext(patch.object(WEB_METADATA, "__file__", str(self.script)))

    def run_metadata(self, *targets: str) -> None:
        """Run the metadata CLI with paths relative to the isolated checkout."""
        with patch.object(sys, "argv", ["write_web_build_metadata.py", *targets]):
            WEB_METADATA.main()

    def test_records_hashes_and_ignores_existing_build_info(self) -> None:
        output = self.root / "dist/web"
        (output / "assets").mkdir(parents=True)
        (output / "app.js").write_text("console.log('ok')\n", encoding="utf-8")
        (output / "assets/app.css").write_text("body {}\n", encoding="utf-8")
        (output / "build-info.json").write_text("stale\n", encoding="utf-8")
        self.run_metadata("dist/web")
        metadata = json.loads((output / "build-info.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["package"], "demo-web")
        self.assertEqual(metadata["version"], "1.2.3")
        self.assertEqual(
            [item["path"] for item in metadata["files"]],
            ["app.js", "assets/app.css"],
        )
        for item in metadata["files"]:
            digest = hashlib.sha256((output / item["path"]).read_bytes()).hexdigest()
            self.assertEqual(item["sha256"], digest)

    def test_rejects_symlinks_empty_outputs_files_and_outside_paths(self) -> None:
        output = self.root / "dist/web"
        output.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "empty"):
            self.run_metadata("dist/web")
        (output / "app.js").write_text("{}", encoding="utf-8")
        link = output / "link.js"
        link.symlink_to(output / "app.js")
        with self.assertRaisesRegex(ValueError, "symlinks"):
            self.run_metadata("dist/web")
        link.unlink()
        with self.assertRaisesRegex(ValueError, "directory"):
            self.run_metadata("package.json")
        with self.assertRaises(ValueError):
            self.run_metadata("..")


@unittest.skipUnless(
    (ROOT / "docker/install-native.py").exists(),
    "vendored scripts are not packaged in the sdist",
)
class NativeInstallerTests(unittest.TestCase):
    """Keep the native source build path deterministic and fail closed."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.downloads = self.root / "downloads"
        self.wheels = self.root / "wheels"
        self.enterContext(patch.object(NATIVE_INSTALLER, "ROOT", self.root))
        self.enterContext(patch.object(NATIVE_INSTALLER, "DOWNLOADS", self.downloads))
        self.enterContext(patch.object(NATIVE_INSTALLER, "WHEELS", self.wheels))

    def archive_with(self, archive_name: str, files: dict[str, str]) -> Path:
        """Create a locked source archive with one directory per first path part."""
        self.downloads.mkdir(exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=self.root))
        for relative, content in files.items():
            path = staging / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        archive = self.downloads / archive_name
        with tarfile.open(archive, "w:gz") as tar:
            for child in sorted(staging.iterdir()):
                tar.add(child, arcname=child.name)
        return archive

    def reset_workspace(self) -> None:
        """Remove state left by one failed build before the next subcase."""
        for path in (self.root / "pycairo", self.downloads):
            shutil.rmtree(path, ignore_errors=True)

    def test_pip_uses_current_interpreter_without_shell(self) -> None:
        with patch.object(NATIVE_INSTALLER.subprocess, "run") as run:
            NATIVE_INSTALLER.pip("install", "demo")
        run.assert_called_once_with([sys.executable, "-m", "pip", "install", "demo"], check=True)

    def test_build_compiles_source_and_installs_wheel(self) -> None:
        archive = self.archive_with("pycairo-1.0.tar.gz", {"pycairo-1.0/setup.py": ""})
        self.assertIsInstance(archive, Path)
        self.wheels.mkdir()
        calls: list[tuple[str, ...]] = []

        def fake_pip(*arguments: str) -> None:
            calls.append(arguments)
            if arguments[0] == "wheel":
                (self.wheels / "pycairo-1.0-py3-none-any.whl").write_bytes(b"wheel")

        with patch.object(NATIVE_INSTALLER, "pip", side_effect=fake_pip):
            NATIVE_INSTALLER.build("pycairo")
        self.assertEqual(calls[0][0], "wheel")
        self.assertIn(f"--config-settings=build-dir={self.root / 'pycairo-meson'}", calls[0])
        self.assertEqual(calls[0][-1], str(self.root / "pycairo/pycairo-1.0"))
        self.assertEqual(calls[1][0], "install")
        self.assertEqual(calls[1][-1], str(self.wheels / "pycairo-1.0-py3-none-any.whl"))

    def test_build_rejects_ambiguous_or_incomplete_sources_and_wheels(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "locked source"):
            NATIVE_INSTALLER.build("pycairo")
        self.downloads.mkdir(exist_ok=True)
        self.archive_with("pycairo-1.0.tar.gz", {"a/x": ""})
        self.archive_with("pycairo-2.0.tar.gz", {"b/x": ""})
        with self.assertRaisesRegex(RuntimeError, "locked source"):
            NATIVE_INSTALLER.build("pycairo")
        for members in ({"one/a": "", "two/b": ""}, {"root.txt": ""}):
            with self.subTest(members=members):
                self.reset_workspace()
                self.archive_with("pycairo-1.0.tar.gz", members)
                with self.assertRaisesRegex(RuntimeError, "source root"):
                    NATIVE_INSTALLER.build("pycairo")
        self.reset_workspace()
        self.archive_with("pycairo-1.0.tar.gz", {"pycairo-1.0/setup.py": ""})
        self.wheels.mkdir()
        with (
            patch.object(NATIVE_INSTALLER, "pip"),
            self.assertRaisesRegex(RuntimeError, "native wheel"),
        ):
            NATIVE_INSTALLER.build("pycairo")
        shutil.rmtree(self.root / "pycairo")
        self.wheels.joinpath("pycairo-1.whl").write_bytes(b"1")
        self.wheels.joinpath("pycairo-2.whl").write_bytes(b"2")
        with (
            patch.object(NATIVE_INSTALLER, "pip"),
            self.assertRaisesRegex(RuntimeError, "native wheel"),
        ):
            NATIVE_INSTALLER.build("pycairo")

    def test_main_installs_requirements_and_removes_build_root(self) -> None:
        calls: list[tuple[str, ...]] = []
        built: list[str] = []

        def fake_pip(*arguments: str) -> None:
            calls.append(arguments)
            if arguments[0] == "download":
                stem = "a" if arguments[-1].endswith("cairo.txt") else "b"
                (self.downloads / f"{stem}.whl").write_bytes(b"wheel")

        def fake_build(name: str) -> None:
            built.append(name)
            self.wheels.mkdir(exist_ok=True)
            (self.wheels / f"{name}-1.whl").write_bytes(b"wheel")

        with (
            patch.object(NATIVE_INSTALLER, "pip", side_effect=fake_pip),
            patch.object(NATIVE_INSTALLER, "build", side_effect=fake_build),
        ):
            NATIVE_INSTALLER.main()
        self.assertEqual(built, ["pycairo", "pygobject"])
        self.assertEqual(calls[0][-1], "requirements-docker-cairo.txt")
        self.assertEqual(calls[1][-1], "requirements-docker.txt")
        self.assertEqual(calls[2][:2], ("install", "--no-index"))
        self.assertTrue(calls[2][-2].endswith("a.whl"))
        self.assertTrue(calls[2][-1].endswith("b.whl"))
        self.assertFalse(self.root.exists())


class _StopFuzzError(Exception):
    """Stop the fake fuzz loop after its entry point is registered."""


@unittest.skipUnless(
    (ROOT / "fuzz/fuzz_event.py").exists(),
    "the fuzz target is not packaged in the sdist",
)
class FuzzEventTests(unittest.TestCase):
    """Run the fuzz oracle against invalid and valid events with a fake engine."""

    def test_oracle_ignores_invalid_json_and_checks_valid_events(self) -> None:
        fake = types.ModuleType("atheris")
        captured: dict[str, object] = {}

        def setup(arguments: list[str], function: object) -> None:
            captured["arguments"] = arguments
            captured["function"] = function

        def fuzz() -> None:
            raise _StopFuzzError

        setattr(fake, "instrument_imports", contextlib.nullcontext)
        setattr(fake, "instrument_func", lambda function: function)
        setattr(fake, "Setup", setup)
        setattr(fake, "Fuzz", fuzz)
        saved_package = sys.modules.get("dbus_event_log")
        saved_path = list(sys.path)
        try:
            with (
                patch.dict(sys.modules, {"atheris": fake}),
                self.assertRaises(_StopFuzzError),
            ):
                runpy.run_path(str(ROOT / "fuzz/fuzz_event.py"), run_name="__main__")
        finally:
            sys.path[:] = saved_path
            if saved_package is None:
                sys.modules.pop("dbus_event_log", None)
            else:
                sys.modules["dbus_event_log"] = saved_package
        function = cast(Callable[[bytes], None], captured["function"])
        function(b"not json")
        event = {
            "event_type": "signal",
            "service_name": "com.example",
            "object_path": "/",
        }
        function(json.dumps(event).encode())


@unittest.skipUnless(
    (ROOT / "scripts/workflow_contracts.py").exists() and (ROOT / ".github/workflows").exists(),
    "repository workflow contracts are not packaged in the sdist",
)
class WorkflowContractsTests(unittest.TestCase):
    """Exercise the complete repository policy and workflow layout checks."""

    def test_real_policy_workflows_and_layout_are_accepted(self) -> None:
        self.assertIn("consistent", WORKFLOW_CONTRACTS.validate(ROOT))
        self.assertIn("consistent", WORKFLOW_CONTRACTS.validate(ROOT, actions_only=True))
        WORKFLOW_CONTRACTS.validate_layout(ROOT)

    def test_layout_violations_report_multiline_and_line_shapes(self) -> None:
        for source in (
            "a: [one,\n  two]\n",
            "a: 'one\n  two'\n",
            "a: one\n  two\n",
        ):
            with self.subTest(source=source):
                problems = WORKFLOW_CONTRACTS.layout_violations(source)
                self.assertTrue(problems)
                self.assertIn("continuation line", problems[0][1])
        lines = ["  key:", "  - item", "  flow:", "  [one, two]", "  - &anchor"]
        shapes = {shape for _, shape in WORKFLOW_CONTRACTS._line_layout_violations(lines)}
        self.assertIn("sequence item shares its key's column", shapes)
        self.assertIn("flow collection starts on the line after its key", shapes)
        self.assertIn("sequence item holds only an anchor or alias", shapes)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / ".github/workflows"
            folder.mkdir(parents=True)
            (folder / "bad.yml").write_text("a: [one,\n  two]\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Strict config reader rejects"):
                WORKFLOW_CONTRACTS.validate_layout(Path(directory))

    def test_sonar_multicriteria_and_organization_checks(self) -> None:
        text = "\n".join(
            (
                "# comment",
                "sonar.issue.ignore.multicriteria=e1,e1,e2,e3",
                "sonar.issue.ignore.multicriteria=e1,e1,e2,e4",
                "sonar.issue.ignore.multicriteria.e4.ruleKey=unknown:rule",
                "sonar.issue.ignore.multicriteria.e4.resourceKey=**/*.py",
                "sonar.issue.ignore.multicriteria.e5.resourceKey=**/*.py",
                "sonar.issue.ignore.multicriteria.e6.ruleKey=python:S1",
                "sonar.issue.ignore.multicriteria.e7.resourceKey=**/*.py",
                "sonar.issue.ignore.multicriteria.e7.ruleKey=bad",
                "sonar.issue.ignore.multicriteria.e8.ruleKey=python:S2",
                "sonar.issue.ignore.multicriteria.e8.resourceKey=**/*.py",
            )
        )
        rendered = "\n".join(WORKFLOW_CONTRACTS.sonar_multicriteria_problems(text))
        for fragment in (
            "declared 2 times",
            "names e1 more than once",
            "missing from the sonar.issue.ignore.multicriteria list",
            "with no ruleKey and resourceKey",
            "entry e5 has no ruleKey",
            "entry e6 has no resourceKey",
            "bad is not a rule key",
            "unknown rule repository 'unknown'",
        ):
            self.assertIn(fragment, rendered)
        missing = WORKFLOW_CONTRACTS.sonar_multicriteria_problems(
            "sonar.issue.ignore.multicriteria.e1.ruleKey=python:S1\n"
        )
        self.assertTrue(any("list is missing" in problem for problem in missing))
        valid = "\n".join(
            (
                "sonar.issue.ignore.multicriteria=e1",
                "sonar.issue.ignore.multicriteria.e1.ruleKey=python:S1",
                "sonar.issue.ignore.multicriteria.e1.resourceKey=**/*.py",
                "sonar.organization=victron-venus",
            )
        )
        self.assertEqual(WORKFLOW_CONTRACTS.sonar_multicriteria_problems(valid), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            WORKFLOW_CONTRACTS.validate_sonar_multicriteria(root)
            WORKFLOW_CONTRACTS.validate_sonar_organization(root, "victron-venus/demo")
            properties = root / ".sonarcloud.properties"
            properties.write_text(
                "not a key line\nsonar.organization=other\n" + text, encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "multicriteria"):
                WORKFLOW_CONTRACTS.validate_sonar_multicriteria(root)
            with self.assertRaisesRegex(ValueError, "repository owner is 'victron-venus'"):
                WORKFLOW_CONTRACTS.validate_sonar_organization(root, "victron-venus/demo")
            properties.write_text(valid, encoding="utf-8")
            WORKFLOW_CONTRACTS.validate_sonar_multicriteria(root)
            WORKFLOW_CONTRACTS.validate_sonar_organization(root, "victron-venus/demo")

    def test_platform_scope_requires_recorded_verdict_for_native_legs(self) -> None:
        WORKFLOW_CONTRACTS.validate_platform_scope({})
        native = WORKFLOW_CONTRACTS.NATIVE_LEGS
        for bad_classifier in ({}, {"uses": "wrong"}):
            with (
                self.subTest(classifier=bad_classifier),
                self.assertRaisesRegex(ValueError, "shared change scope"),
            ):
                WORKFLOW_CONTRACTS.validate_platform_scope(
                    {native: {"jobs": {"platform-scope": bad_classifier}}}
                )
        classifier: dict[str, Any] = {
            "uses": "./.github/workflows/change-scope.yml",
            "with": {"platform-paths": "[]"},
        }
        with self.assertRaisesRegex(ValueError, "surface they observe"):
            WORKFLOW_CONTRACTS.validate_platform_scope(
                {native: {"jobs": {"platform-scope": classifier}}}
            )
        workflow: dict[str, Any] = {
            "jobs": {
                "platform-scope": {
                    "uses": "./.github/workflows/change-scope.yml",
                    "with": {"platform-paths": '["src/**"]'},
                },
                "linux": {"strategy": {"matrix": {"os": ["ubuntu-latest"]}}},
                "mac": {
                    "needs": "platform-scope",
                    "if": WORKFLOW_CONTRACTS.STAND_DOWN,
                    "strategy": {"matrix": {"os": ["macos-14"]}},
                },
            }
        }
        WORKFLOW_CONTRACTS.validate_platform_scope({native: workflow})
        jobs = workflow["jobs"]
        assert isinstance(jobs, dict)
        mac = jobs["mac"]
        assert isinstance(mac, dict)
        mac["needs"] = "other"
        with self.assertRaisesRegex(ValueError, "stand down only"):
            WORKFLOW_CONTRACTS.validate_platform_scope({native: workflow})

    def test_pull_request_types_and_codeql_pins_cover_edge_cases(self) -> None:
        pull_request_types = WORKFLOW_CONTRACTS.pull_request_types
        self.assertIsNone(pull_request_types({"on": "push"}))
        self.assertEqual(pull_request_types({"on": {"push": {}}}), set())
        self.assertIsNone(pull_request_types({"on": {"pull_request": None}}))
        self.assertIsNone(pull_request_types({"on": {"pull_request": ["opened"]}}))
        self.assertIsNone(pull_request_types({"on": {"pull_request": {"types": []}}}))
        self.assertEqual(
            pull_request_types({"on": {"pull_request": {"types": ["closed"]}}}),
            {"closed"},
        )
        closing = WORKFLOW_CONTRACTS.is_closing_only(
            {"on": {"pull_request": {"types": ["closed"]}}}
        )
        mixed = WORKFLOW_CONTRACTS.is_closing_only(
            {"on": {"pull_request": {"types": ["closed", "opened"]}}}
        )
        self.assertTrue(closing)
        self.assertFalse(mixed)
        sha, other = "a" * 40, "b" * 40
        init = "github/codeql-action/init@" + sha
        analyze = "github/codeql-action/analyze@"
        duplicate = {"jobs": {"j": {"steps": [{"uses": init}, {"uses": analyze + other}]}}}
        with self.assertRaisesRegex(ValueError, "must share one full commit SHA"):
            WORKFLOW_CONTRACTS.validate_codeql({"a.yml": duplicate})
        first = {"jobs": {"j": {"steps": [{"uses": init}]}}}
        second = {"jobs": {"j": {"steps": [{"uses": analyze + other}]}}}
        with self.assertRaisesRegex(ValueError, "across workflows must share"):
            WORKFLOW_CONTRACTS.validate_codeql({"a.yml": first, "b.yml": second})
        WORKFLOW_CONTRACTS.validate_codeql({"a.yml": first})
