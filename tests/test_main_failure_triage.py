"""Exercise the default-branch failure tracking issue."""

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "main_failure_triage", ROOT / "scripts/main_failure_triage.py"
)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load the triage script")
TRIAGE: Any = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = TRIAGE
SPEC.loader.exec_module(TRIAGE)
SHA = "a" * 40
RUN = "https://github.com/o/r/actions/runs/17"
QUERY = "?branch=main&status=completed&per_page=1"
UNRUN = "no completed run on the default branch"


def listing(*names: str) -> dict[str, Any]:
    """Return the workflow listing for the named workflows."""
    return {"workflows": [{"id": index, "name": name} for index, name in enumerate(names, 1)]}


def runs(conclusion: str | None = "failure") -> dict[str, Any]:
    """Return one latest completed run with the given conclusion, or none."""
    if conclusion is None:
        return {"workflow_runs": []}
    return {"workflow_runs": [{"conclusion": conclusion, "html_url": RUN, "head_sha": SHA}]}


class Recorder:
    """Record requests and replay canned responses."""

    def __init__(self, *responses: Any) -> None:
        """Start with no requests and the given canned responses."""
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self.responses = list(responses)

    def __call__(self, method: str, path: str, payload: dict[str, Any] | None) -> Any:
        """Return the next canned response for one recorded request."""
        self.calls.append((method, path, payload))
        return self.responses.pop(0) if self.responses else {}

    def payload(self, index: int) -> dict[str, Any]:
        """Return the payload of one recorded request."""
        recorded = self.calls[index][2]
        if recorded is None:
            raise AssertionError("Request has no payload")
        return recorded


def api(*responses: Any) -> tuple[Any, Recorder]:
    """Return a client over a recording transport, and the recorder."""
    recorder = Recorder(*responses)
    return TRIAGE.Client("token", "o/r", recorder), recorder


class ProblemTests(unittest.TestCase):
    """Read the watched workflows' latest completed runs."""

    def test_reports_only_watched_workflows_that_failed(self) -> None:
        client, _ = api(listing(*TRIAGE.WATCHED), runs(), runs("success"))
        found = TRIAGE.problems(client, "main")
        self.assertEqual([item.workflow for item in found], [TRIAGE.WATCHED[0]])
        self.assertEqual((found[0].conclusion, found[0].sha), ("failure", SHA))

    def test_reports_a_workflow_with_no_completed_run(self) -> None:
        client, _ = api(listing(*TRIAGE.WATCHED), runs(None), runs("success"))
        found = TRIAGE.problems(client, "main")
        self.assertEqual(
            [(item.workflow, item.conclusion, item.url) for item in found],
            [(TRIAGE.WATCHED[0], None, "")],
        )

    def test_requests_are_repository_qualified(self) -> None:
        client, recorder = api(listing(*TRIAGE.WATCHED), runs(), runs("success"))
        TRIAGE.problems(client, "main")
        self.assertEqual(
            [path for _, path, _ in recorder.calls],
            [
                "/repos/o/r/actions/workflows?per_page=100",
                "/repos/o/r/actions/workflows/1/runs" + QUERY,
                "/repos/o/r/actions/workflows/2/runs" + QUERY,
            ],
        )

    def test_ignores_conclusions_that_are_not_failures(self) -> None:
        for conclusion in ("success", "cancelled", "skipped", "neutral"):
            with self.subTest(conclusion=conclusion):
                client, _ = api(listing(*TRIAGE.WATCHED), runs(conclusion), runs(conclusion))
                self.assertEqual(TRIAGE.problems(client, "main"), [])

    def test_requires_every_watched_workflow_to_exist(self) -> None:
        client, _ = api(listing(TRIAGE.WATCHED[0]))
        with self.assertRaisesRegex(ValueError, "No workflow named Scorecard"):
            TRIAGE.problems(client, "main")


class RenderTests(unittest.TestCase):
    """Render the problems found now."""

    def test_lists_each_failure(self) -> None:
        body = TRIAGE.render([TRIAGE.Problem(TRIAGE.WATCHED[0], "failure", RUN, SHA)])
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | failure | [run]({RUN}) | `{SHA}` |", body)

    def test_lists_a_workflow_with_no_completed_run(self) -> None:
        body = TRIAGE.render([TRIAGE.Problem(TRIAGE.WATCHED[1], None, "", "")])
        self.assertIn(f"| {TRIAGE.WATCHED[1]} | {UNRUN} | — | — |", body)

    def test_reports_nothing_failing(self) -> None:
        self.assertEqual(
            TRIAGE.render([]),
            "No watched workflow is failing on the default branch.\n",
        )


class SyncTests(unittest.TestCase):
    """Create, refresh or close exactly one issue."""

    def client(self, *responses: Any) -> Any:
        """Return a client recording requests against canned responses."""
        client, self.recorder = api(*responses)
        return client

    def open_issue(self, body: str = "old") -> list[dict[str, Any]]:
        """Return the issue listing holding one open tracking issue."""
        return [{"number": 7, "body": body}]

    def test_opens_the_issue_when_absent(self) -> None:
        client = self.client(listing(*TRIAGE.WATCHED), runs(), runs("success"), [])
        self.assertEqual(TRIAGE.sync(client, "main"), "created")
        payload = self.recorder.payload(4)
        self.assertEqual(payload["title"], "Default branch workflow failures")
        self.assertEqual(payload["labels"], ["default-branch-failure"])
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | failure |", payload["body"])

    def test_opens_the_issue_for_a_workflow_with_no_completed_run(self) -> None:
        client = self.client(listing(*TRIAGE.WATCHED), runs(None), runs("success"), [])
        self.assertEqual(TRIAGE.sync(client, "main"), "created")
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | {UNRUN} |", self.recorder.payload(4)["body"])

    def test_refreshes_a_stale_body(self) -> None:
        client = self.client(listing(*TRIAGE.WATCHED), runs(), runs("success"), self.open_issue())
        self.assertEqual(TRIAGE.sync(client, "main"), "updated")
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | failure |", self.recorder.payload(4)["body"])

    def test_leaves_an_identical_body_alone(self) -> None:
        body = TRIAGE.render([TRIAGE.Problem(TRIAGE.WATCHED[0], "failure", RUN, SHA)])
        client = self.client(
            listing(*TRIAGE.WATCHED), runs(), runs("success"), self.open_issue(body)
        )
        self.assertEqual(TRIAGE.sync(client, "main"), "unchanged")
        self.assertEqual(len(self.recorder.calls), 4)

    def test_closes_the_issue_when_nothing_is_failing_or_unrun(self) -> None:
        client = self.client(
            listing(*TRIAGE.WATCHED),
            runs("success"),
            runs("success"),
            self.open_issue(),
        )
        self.assertEqual(TRIAGE.sync(client, "main"), "closed")
        payload = self.recorder.payload(4)
        self.assertEqual(payload["state"], "closed")
        self.assertIn("No watched workflow is failing", payload["body"])

    def test_does_nothing_without_an_issue_or_a_problem(self) -> None:
        client = self.client(listing(*TRIAGE.WATCHED), runs("success"), runs("success"), [])
        self.assertEqual(TRIAGE.sync(client, "main"), "unchanged")
        self.assertEqual(len(self.recorder.calls), 4)


if __name__ == "__main__":
    unittest.main()
