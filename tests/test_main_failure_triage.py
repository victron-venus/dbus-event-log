"""Exercise the default-branch failure tracking issue."""

import importlib.util
import json
import sys
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, cast
from unittest import mock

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
        """Return the next canned response, or raise the next canned error."""
        self.calls.append((method, path, payload))
        response = self.responses.pop(0) if self.responses else {}
        if isinstance(response, BaseException):
            raise response
        return response

    def payload(self, index: int) -> dict[str, Any]:
        """Return the payload of one recorded request."""
        recorded = self.calls[index][2]
        if recorded is None:
            raise AssertionError("Request has no payload")
        return recorded


def label_absent() -> tuple[Any, ...]:
    """Return the canned responses of a repository that lacks the tracking label."""
    return (
        TRIAGE.ApiError(404, "Not Found"),
        {"name": TRIAGE.LABEL},
        {"number": 8},
    )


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
        client = self.client(listing(*TRIAGE.WATCHED), runs(), runs("success"), [], *label_absent())
        self.assertEqual(TRIAGE.sync(client, "main"), "created")
        self.assertEqual(
            [f"{method} {path}" for method, path, _ in self.recorder.calls[4:]],
            [
                f"GET /repos/o/r/labels/{TRIAGE.LABEL}",
                "POST /repos/o/r/labels",
                "POST /repos/o/r/issues",
            ],
        )
        payload = self.recorder.payload(6)
        self.assertEqual(payload["title"], "Default branch workflow failures")
        self.assertEqual(payload["labels"], [TRIAGE.LABEL])
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | failure |", payload["body"])

    def test_opens_the_issue_for_a_workflow_with_no_completed_run(self) -> None:
        client = self.client(
            listing(*TRIAGE.WATCHED), runs(None), runs("success"), [], *label_absent()
        )
        self.assertEqual(TRIAGE.sync(client, "main"), "created")
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | {UNRUN} |", self.recorder.payload(6)["body"])

    def test_creates_the_tracking_label_with_the_issue(self) -> None:
        client = self.client(listing(*TRIAGE.WATCHED), runs(), runs("success"), [], *label_absent())
        TRIAGE.sync(client, "main")
        payload = self.recorder.payload(5)
        self.assertEqual(
            (payload["name"], payload["color"], payload["description"]),
            (TRIAGE.LABEL, TRIAGE.LABEL_COLOR, TRIAGE.LABEL_DESCRIPTION),
        )

    def test_reuses_a_label_the_repository_already_has(self) -> None:
        client = self.client(
            listing(*TRIAGE.WATCHED),
            runs(),
            runs("success"),
            [],
            {"name": TRIAGE.LABEL},
            {"number": 8},
        )
        self.assertEqual(TRIAGE.sync(client, "main"), "created")
        self.assertEqual([method for method, _, _ in self.recorder.calls[4:]], ["GET", "POST"])

    def test_propagates_a_label_lookup_that_is_not_a_missing_label(self) -> None:
        client = self.client(
            listing(*TRIAGE.WATCHED),
            runs(),
            runs("success"),
            [],
            TRIAGE.ApiError(403, "Forbidden"),
        )
        with self.assertRaises(TRIAGE.ApiError):
            TRIAGE.sync(client, "main")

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


class Stub:
    """Hold the state one GitHub stub serves and keeps."""

    def __init__(self) -> None:
        """Start with no conclusions, labels or issues."""
        self.conclusions: dict[str, str] = {}
        self.labels: set[str] = set()
        self.label_posts = 0
        self.issues: dict[int, dict[str, Any]] = {}


class GithubStub(BaseHTTPRequestHandler):
    """Serve the endpoints the triage script uses, keeping the issue it is given."""

    stub: Stub

    def log_message(self, *args: Any) -> None:
        """Stay quiet; the tests assert on responses, not on the request log."""

    def send(self, status: int, payload: Any) -> None:
        """Answer one request with JSON."""
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def payload(self) -> dict[str, Any]:
        """Read the JSON object a write request carries."""
        length = int(self.headers.get("Content-Length") or 0)
        read = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(read, dict):
            raise ValueError("Write body is not an object")
        return read

    def route(self, method: str) -> None:
        """Answer one request the way GitHub would."""
        path = self.path.partition("?")[0]
        if method != "GET" and self.headers.get("Content-Type") != "application/json":
            self.send(415, {"message": "Unsupported Media Type"})
        elif method == "GET" and path == "/repos/o/r/actions/workflows":
            self.send(
                200,
                {
                    "workflows": [
                        {"id": index, "name": name} for index, name in enumerate(TRIAGE.WATCHED, 1)
                    ]
                },
            )
        elif method == "GET" and path.startswith("/repos/o/r/actions/workflows/"):
            name = TRIAGE.WATCHED[int(path.split("/")[6]) - 1]
            self.send(
                200,
                {
                    "workflow_runs": [
                        {
                            "conclusion": self.stub.conclusions[name],
                            "html_url": RUN,
                            "head_sha": SHA,
                        }
                    ]
                },
            )
        elif method == "GET" and path == "/repos/o/r/issues":
            self.send(
                200,
                [dict(issue) for issue in self.stub.issues.values() if issue["state"] == "open"],
            )
        elif method == "GET" and path.startswith("/repos/o/r/labels/"):
            name = path.rsplit("/", 1)[1]
            if name in self.stub.labels:
                self.send(200, {"name": name})
            else:
                self.send(404, {"message": "Not Found"})
        elif method == "POST" and path == "/repos/o/r/labels":
            read = self.payload()
            self.stub.labels.add(str(read["name"]))
            self.stub.label_posts += 1
            self.send(201, read)
        elif method == "POST" and path == "/repos/o/r/issues":
            read = self.payload()
            if read.get("labels") != [TRIAGE.LABEL]:
                self.send(422, {"message": "Validation Failed"})
                return
            number = len(self.stub.issues) + 1
            issue = {
                "number": number,
                "state": "open",
                "title": read["title"],
                "body": read["body"],
            }
            self.stub.issues[number] = issue
            self.send(201, issue)
        elif method == "PATCH" and path.startswith("/repos/o/r/issues/"):
            issue = self.stub.issues[int(path.rsplit("/", 1)[1])]
            read = self.payload()
            issue.update({key: read[key] for key in ("body", "state") if key in read})
            self.send(200, issue)
        else:
            self.send(404, {"message": "Not Found"})

    def do_GET(self) -> None:
        """Answer a read."""
        self.route("GET")

    def do_POST(self) -> None:
        """Answer a create."""
        self.route("POST")

    def do_PATCH(self) -> None:
        """Answer an edit."""
        self.route("PATCH")


class TransportTests(unittest.TestCase):
    """Drive the real HTTP client through create, update and close."""

    def setUp(self) -> None:
        """Serve the stub on a free loopback port for one test."""
        self.stub = Stub()
        handler = type("StubHandler", (GithubStub,), {"stub": self.stub})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def sync(self, *conclusions: str) -> str:
        """Sync against the stub with the given latest conclusions on main."""
        self.stub.conclusions = dict(zip(TRIAGE.WATCHED, conclusions, strict=True))
        port = cast("tuple[str, int]", self.server.server_address)[1]
        with mock.patch.object(TRIAGE, "API_ROOT", f"http://127.0.0.1:{port}"):
            outcome: str = TRIAGE.sync(TRIAGE.Client("token", "o/r"), "main")
        return outcome

    def test_creates_the_issue_then_refreshes_and_closes_it(self) -> None:
        self.assertEqual(self.sync("failure", "success"), "created")
        self.assertEqual(self.stub.labels, {TRIAGE.LABEL})
        self.assertEqual(self.stub.label_posts, 1)
        issue = self.stub.issues[1]
        self.assertEqual((issue["state"], issue["title"]), ("open", TRIAGE.TITLE))
        self.assertIn(f"| {TRIAGE.WATCHED[0]} | failure |", issue["body"])
        self.assertEqual(self.sync("failure", "failure"), "updated")
        self.assertIn(f"| {TRIAGE.WATCHED[1]} | failure |", self.stub.issues[1]["body"])
        self.assertEqual(self.stub.label_posts, 1)
        self.assertEqual(self.sync("success", "success"), "closed")
        self.assertEqual(self.stub.issues[1]["state"], "closed")
        self.assertIn("No watched workflow is failing", self.stub.issues[1]["body"])
        self.assertEqual(len(self.stub.issues), 1)

    def test_opens_nothing_until_a_workflow_breaks(self) -> None:
        self.assertEqual(self.sync("success", "success"), "unchanged")
        self.assertEqual(self.stub.issues, {})
        self.assertEqual(self.sync("failure", "success"), "created")
        self.assertEqual(self.stub.issues[1]["state"], "open")

    def test_leaves_the_issue_alone_when_the_body_is_unchanged(self) -> None:
        self.assertEqual(self.sync("failure", "success"), "created")
        self.assertEqual(self.sync("failure", "success"), "unchanged")
        self.assertEqual(self.stub.label_posts, 1)


if __name__ == "__main__":
    unittest.main()
