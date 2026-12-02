"""Exercise the default-branch failure tracking issue."""

import importlib.util
import json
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


def event(**changes: Any) -> dict[str, Any]:
    """Build the workflow_run payload the workflow receives."""
    run: dict[str, Any] = {
        "name": "Release pipeline",
        "id": 17,
        "conclusion": "failure",
        "head_branch": "main",
        "html_url": "https://github.com/o/r/actions/runs/17",
        "head_sha": SHA,
    }
    run.update(changes)
    return {"workflow_run": run}


def failure(name: str, run_id: int) -> Any:
    """Build one recorded failure."""
    return TRIAGE.Failure(
        workflow=name,
        run_id=run_id,
        conclusion="failure",
        url=f"https://github.com/o/r/actions/runs/{run_id}",
        sha=SHA,
    )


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


class WorkflowRunTests(unittest.TestCase):
    """Read the completed run out of the event payload."""

    def test_reads_the_completed_run(self) -> None:
        run = TRIAGE.workflow_run(event())
        self.assertEqual(
            (run.workflow, run.run_id, run.conclusion),
            ("Release pipeline", 17, "failure"),
        )
        self.assertEqual(
            (run.branch, run.url, run.sha),
            ("main", "https://github.com/o/r/actions/runs/17", SHA),
        )

    def test_rejects_a_payload_without_a_complete_run(self) -> None:
        payloads: tuple[dict[str, Any], ...] = (
            {},
            {"workflow_run": {}},
            {"workflow_run": {"name": "x"}},
        )
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                TRIAGE.workflow_run(payload)


class ApplyTests(unittest.TestCase):
    """Track the latest run per workflow without losing ordering."""

    def test_records_and_replaces_a_failure(self) -> None:
        state = TRIAGE.apply({}, TRIAGE.workflow_run(event()), "main")
        self.assertEqual(state["Release pipeline"].run_id, 17)
        newer = TRIAGE.apply(state, TRIAGE.workflow_run(event(id=18)), "main")
        self.assertEqual(newer["Release pipeline"].run_id, 18)

    def test_older_and_foreign_runs_do_not_change_the_state(self) -> None:
        state = {"Release pipeline": failure("Release pipeline", 18)}
        self.assertEqual(state, TRIAGE.apply(state, TRIAGE.workflow_run(event(id=17)), "main"))
        self.assertEqual(
            state,
            TRIAGE.apply(state, TRIAGE.workflow_run(event(head_branch="topic", id=19)), "main"),
        )

    def test_passing_run_clears_only_its_workflow(self) -> None:
        state = {
            "Release pipeline": failure("Release pipeline", 17),
            "Scorecard supply-chain security": failure("Scorecard supply-chain security", 5),
        }
        cleared = TRIAGE.apply(
            state, TRIAGE.workflow_run(event(conclusion="success", id=18)), "main"
        )
        self.assertEqual(list(cleared), ["Scorecard supply-chain security"])

    def test_stale_success_does_not_clear_a_newer_failure(self) -> None:
        state = {"Release pipeline": failure("Release pipeline", 18)}
        self.assertEqual(
            state,
            TRIAGE.apply(state, TRIAGE.workflow_run(event(conclusion="success", id=17)), "main"),
        )


class RenderTests(unittest.TestCase):
    """Keep the issue body readable and machine-readable at once."""

    def test_roundtrips_state_through_the_issue_body(self) -> None:
        state = {
            "Release pipeline": failure("Release pipeline", 17),
            "Scorecard supply-chain security": failure("Scorecard supply-chain security", 5),
        }
        self.assertEqual(TRIAGE.parse(TRIAGE.render(state)), state)

    def test_render_is_stable_for_the_same_state(self) -> None:
        state = {"b": failure("b", 2), "a": failure("a", 1)}
        self.assertEqual(TRIAGE.render(state), TRIAGE.render(dict(reversed(list(state.items())))))

    def test_table_cells_stay_on_one_row(self) -> None:
        state = {"a|b\nc": failure("a|b\nc", 1)}
        body = TRIAGE.render(state)
        self.assertIn("| a\\|b c | failure |", body)
        self.assertEqual(TRIAGE.parse(body), state)

    def test_empty_state_says_nothing_is_failing(self) -> None:
        body = TRIAGE.render({})
        self.assertIn("No tracked workflow is failing on the default branch.", body)
        self.assertEqual(TRIAGE.parse(body), {})

    def test_body_without_a_state_marker_is_empty(self) -> None:
        self.assertEqual(TRIAGE.parse("an issue a human wrote"), {})

    def test_malformed_state_is_rejected(self) -> None:
        bodies = (
            TRIAGE.MARKER + "not json -->",
            TRIAGE.MARKER + json.dumps({"failures": {}}) + " -->",
            TRIAGE.MARKER + json.dumps({"failures": [{"workflow": "x"}]}) + " -->",
        )
        for body in bodies:
            with (
                self.subTest(body=body),
                self.assertRaises(ValueError),
            ):
                TRIAGE.parse(body)


class TriageTests(unittest.TestCase):
    """Open, refresh and close exactly one issue."""

    def client(self, *responses: Any) -> Any:
        """Return a client recording requests against canned responses."""
        self.recorder = Recorder(*responses)
        return TRIAGE.Client("token", "o/r", self.recorder)

    def test_opens_the_tracking_issue(self) -> None:
        outcome = TRIAGE.triage(self.client([]), event(), "main")
        self.assertEqual(outcome, "created")
        self.assertEqual(len(self.recorder.calls), 2)
        method, path, _ = self.recorder.calls[1]
        payload = self.recorder.payload(1)
        self.assertEqual((method, path), ("POST", "/repos/o/r/issues"))
        self.assertEqual(payload["title"], "Default branch workflow failures")
        self.assertEqual(payload["labels"], ["default-branch-failure"])
        self.assertIn("| Release pipeline | failure |", payload["body"])

    def test_refreshes_the_open_issue(self) -> None:
        body = TRIAGE.render({"Release pipeline": failure("Release pipeline", 17)})
        client = self.client([{"number": 7, "body": body}])
        outcome = TRIAGE.triage(
            client,
            event(name="Scorecard supply-chain security", id=5),
            "main",
        )
        self.assertEqual(outcome, "updated")
        method, path, _ = self.recorder.calls[1]
        payload = self.recorder.payload(1)
        self.assertEqual((method, path), ("PATCH", "/repos/o/r/issues/7"))
        self.assertEqual(
            sorted(TRIAGE.parse(payload["body"])),
            ["Release pipeline", "Scorecard supply-chain security"],
        )

    def test_repeated_run_is_a_no_op(self) -> None:
        body = TRIAGE.render({"Release pipeline": failure("Release pipeline", 17)})
        client = self.client([{"number": 7, "body": body}])
        self.assertEqual(TRIAGE.triage(client, event(), "main"), "unchanged")
        self.assertEqual(len(self.recorder.calls), 1)

    def test_passing_run_closes_the_issue(self) -> None:
        body = TRIAGE.render({"Release pipeline": failure("Release pipeline", 17)})
        client = self.client([{"number": 7, "body": body}])
        outcome = TRIAGE.triage(client, event(conclusion="success", id=18), "main")
        self.assertEqual(outcome, "closed")
        payload = self.recorder.payload(1)
        self.assertEqual(payload["state"], "closed")
        self.assertEqual(TRIAGE.parse(payload["body"]), {})

    def test_other_branches_are_ignored_before_any_request(self) -> None:
        client = self.client()
        outcome = TRIAGE.triage(client, event(head_branch="topic"), "main")
        self.assertEqual(outcome, "ignored")
        self.assertEqual(self.recorder.calls, [])


if __name__ == "__main__":
    unittest.main()
