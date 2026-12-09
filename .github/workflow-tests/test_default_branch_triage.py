"""Keep default-branch failure triage complete and minimal."""

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
NAME = "main-failure-triage.yml"
# Push and schedule start a run by themselves. workflow_dispatch does not: a
# manual run picks its own ref and never fires unless someone asks, so it must
# not add its workflow to the watched list.
AUTOMATIC = ("push", "schedule")
SPEC = importlib.util.spec_from_file_location(
    "main_failure_triage", ROOT / "scripts/main_failure_triage.py"
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load the triage script")
TRIAGE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TRIAGE
SPEC.loader.exec_module(TRIAGE)


def load(name: str) -> dict[str, Any]:
    """Load a committed workflow without YAML boolean coercion."""
    return yaml.load(  # nosec B506
        (ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader
    )


def runs_by_itself(triggers: dict[str, Any]) -> bool:
    """Whether one workflow's triggers start a run on the default branch unasked."""
    push = triggers.get("push")
    branches = push.get("branches") if isinstance(push, dict) else None
    pushed = push is not None and (
        branches is None or "main" in (branches if isinstance(branches, list) else [branches])
    )
    return pushed or "schedule" in triggers


def default_branch_workflows() -> set[str]:
    """Name every workflow that runs on the default branch by itself."""
    names = set()
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        document = load(path.name)
        if runs_by_itself(document.get("on") or {}):
            names.add(document["name"])
    return names


def resync_name() -> str:
    """Name the workflow that maintains the tracking issue."""
    return load(NAME)["name"]


def watched_workflows() -> set[str]:
    """Name the default-branch workflows that are watched, which excludes the resync.

    The resync runs on a schedule of its own, so watching it would make one
    failing resync queue another one instead of reporting a workflow failure.
    """
    return default_branch_workflows() - {resync_name()}


class DefaultBranchTriageTests(unittest.TestCase):
    """Check the triage workflow against the workflows it has to watch."""

    def test_every_default_branch_workflow_is_watched(self) -> None:
        watched = set(load(NAME)["on"]["workflow_run"]["workflows"])
        self.assertEqual(watched, watched_workflows())
        self.assertEqual(watched, set(TRIAGE.WATCHED))

    def test_manual_runs_are_not_default_branch_triggers(self) -> None:
        self.assertFalse(runs_by_itself({"workflow_dispatch": {}}))
        self.assertFalse(runs_by_itself({"workflow_dispatch": {}, "pull_request": {}}))
        self.assertFalse(runs_by_itself({"push": {"branches": ["release"]}}))
        self.assertTrue(runs_by_itself({"push": {}, "workflow_dispatch": {}}))
        self.assertTrue(runs_by_itself({"schedule": [{"cron": "0 0 * * *"}]}))

    def test_the_resync_workflow_never_watches_itself(self) -> None:
        document = load(NAME)
        self.assertEqual(set(document["on"]), {"schedule", "workflow_dispatch", "workflow_run"})
        self.assertIn(document["name"], default_branch_workflows())
        self.assertNotIn(document["name"], watched_workflows())
        self.assertNotIn(document["name"], TRIAGE.WATCHED)
        self.assertNotIn(document["name"], document["on"]["workflow_run"]["workflows"])

    def test_resyncs_daily(self) -> None:
        self.assertEqual(load(NAME)["on"]["schedule"], [{"cron": "17 5 * * *"}])

    def test_runs_on_completed_default_branch_runs(self) -> None:
        trigger = load(NAME)["on"]["workflow_run"]
        self.assertEqual(trigger["workflows"], list(TRIAGE.WATCHED))
        self.assertEqual(trigger["branches"], ["main"])
        self.assertEqual(trigger["types"], ["completed"])

    def test_triage_runs_are_serialized(self) -> None:
        self.assertEqual(
            load(NAME)["concurrency"],
            {"group": "default-branch-failure-triage", "cancel-in-progress": "false"},
        )

    def test_permissions_are_limited_to_the_tracking_issue(self) -> None:
        document = load(NAME)
        self.assertEqual(document["permissions"], {"contents": "read"})
        self.assertEqual(
            document["jobs"]["triage"]["permissions"],
            {"actions": "read", "contents": "read", "issues": "write"},
        )

    def test_the_script_owns_the_issue_identity(self) -> None:
        step = load(NAME)["jobs"]["triage"]["steps"][-1]
        self.assertEqual(step["run"], "python3 scripts/main_failure_triage.py")
        self.assertEqual(
            step["env"],
            {
                "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
                "GH_TOKEN": "${{ github.token }}",
            },
        )
        self.assertTrue((ROOT / "scripts/main_failure_triage.py").is_file())
        self.assertEqual(TRIAGE.TITLE, "Default branch workflow failures")
        self.assertEqual(TRIAGE.LABEL, "default-branch-failure")


if __name__ == "__main__":
    unittest.main()
