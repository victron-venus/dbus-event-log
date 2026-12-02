"""Record default-branch workflow failures in one tracking issue.

Read the completed run from ``GITHUB_EVENT_PATH`` and refresh the open issue
labelled ``default-branch-failure``: a failing workflow adds or replaces its row,
and a later passing run of the same workflow removes it and closes the issue
once nothing is failing. The issue therefore describes the default branch as it
is now, instead of accumulating runs nobody revisits.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

API_ROOT = "https://api.github.com"
TITLE = "Default branch workflow failures"
LABEL = "default-branch-failure"
MARKER = "<!-- default-branch-failure: "
FAILURES = frozenset({"failure", "startup_failure", "timed_out"})
STATE = re.compile(re.escape(MARKER) + r"(?P<state>.*?) -->")
Transport = Callable[[str, str, "dict[str, Any] | None"], Any]


@dataclass(frozen=True)
class Run:
    """One completed run of a default-branch workflow."""

    workflow: str
    run_id: int
    conclusion: str
    branch: str
    url: str
    sha: str


@dataclass(frozen=True)
class Failure:
    """The latest failing run of one workflow."""

    workflow: str
    run_id: int
    conclusion: str
    url: str
    sha: str


def text(value: object, name: str) -> str:
    """Require a non-empty string from an event or a recorded state."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"Workflow run event is missing {name}")
    return value


def number(value: object, name: str) -> int:
    """Require an integer identifier from an event or a recorded state."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"Workflow run event is missing {name}")
    return value


def workflow_run(event: object) -> Run:
    """Read the completed run from a workflow_run event payload."""
    if not isinstance(event, dict):
        raise ValueError("Event payload is not an object")
    run = event.get("workflow_run")
    if not isinstance(run, dict):
        raise ValueError("Event payload has no workflow_run")
    return Run(
        workflow=text(run.get("name"), "workflow_run.name"),
        run_id=number(run.get("id"), "workflow_run.id"),
        conclusion=text(run.get("conclusion"), "workflow_run.conclusion"),
        branch=text(run.get("head_branch"), "workflow_run.head_branch"),
        url=text(run.get("html_url"), "workflow_run.html_url"),
        sha=text(run.get("head_sha"), "workflow_run.head_sha"),
    )


def apply(state: dict[str, Failure], run: Run, branch: str) -> dict[str, Failure]:
    """Record a failure or clear a workflow, never regressing to an older run."""
    if run.branch != branch:
        return state
    current = state.get(run.workflow)
    if run.conclusion in FAILURES:
        if current is not None and current.run_id >= run.run_id:
            return state
        return {
            **state,
            run.workflow: Failure(
                workflow=run.workflow,
                run_id=run.run_id,
                conclusion=run.conclusion,
                url=run.url,
                sha=run.sha,
            ),
        }
    if current is None or current.run_id >= run.run_id:
        return state
    return {name: failure for name, failure in state.items() if name != run.workflow}


def cell(value: str) -> str:
    """Keep one value inside one table cell."""
    return value.replace("|", "\\|").replace("\n", " ").strip()


def render(state: dict[str, Failure]) -> str:
    """Render the issue body together with its machine-readable state."""
    ordered = [state[name] for name in sorted(state, key=str.casefold)]
    lines = [
        "Failures of the workflows that run on the default branch are recorded",
        "here, so a red `main` is noticed without watching the Actions tab. A",
        "later passing run of the same workflow removes its row, and this issue",
        "closes when no tracked workflow is failing.",
    ]
    if ordered:
        lines += [
            "",
            "| Workflow | Result | Run | Commit |",
            "| --- | --- | --- | --- |",
        ]
        lines += [
            f"| {cell(failure.workflow)} | {cell(failure.conclusion)} | "
            f"[#{failure.run_id}]({failure.url}) | `{cell(failure.sha)}` |"
            for failure in ordered
        ]
    else:
        lines += ["", "No tracked workflow is failing on the default branch."]
    payload = {"failures": [asdict(failure) for failure in ordered]}
    lines += ["", MARKER + json.dumps(payload, sort_keys=True) + " -->"]
    return "\n".join(lines) + "\n"


def parse(body: str) -> dict[str, Failure]:
    """Read the recorded state, rejecting a body edited into an unusable shape."""
    match = STATE.search(body)
    if match is None:
        return {}
    recorded = json.loads(match["state"])
    rows = recorded.get("failures") if isinstance(recorded, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Tracking issue state is malformed")
    state: dict[str, Failure] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Tracking issue state is malformed")
        failure = Failure(
            workflow=text(row.get("workflow"), "workflow"),
            run_id=number(row.get("run_id"), "run_id"),
            conclusion=text(row.get("conclusion"), "conclusion"),
            url=text(row.get("url"), "url"),
            sha=text(row.get("sha"), "sha"),
        )
        state[failure.workflow] = failure
    return state


@dataclass
class Client:
    """Send the issue requests with the token the workflow grants."""

    token: str
    repository: str
    transport: Transport | None = None

    def call(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        """Send one REST request, or the transport standing in for it."""
        if self.transport is not None:
            return self.transport(method, path, payload)
        request = urllib.request.Request(
            API_ROOT + path,
            data=None if payload is None else json.dumps(payload).encode(),
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
            body: bytes = response.read()
        return json.loads(body) if body else None


def triage(client: Client, event: object, branch: str) -> str:
    """Create, refresh or close the tracking issue; report what changed."""
    run = workflow_run(event)
    if run.branch != branch:
        return "ignored"
    issues = client.call(
        "GET",
        f"/repos/{client.repository}/issues?labels={LABEL}&state=open&per_page=100",
    )
    if not isinstance(issues, list):
        raise ValueError("Issue listing is not a list")
    issue = issues[0] if issues else None
    number: object = None
    state: dict[str, Failure] = {}
    if issue is not None:
        if not isinstance(issue, dict):
            raise ValueError("Issue listing entry is not an object")
        number = issue.get("number")
        body = issue.get("body")
        state = parse(body if isinstance(body, str) else "")
    updated = apply(state, run, branch)
    if updated == state:
        return "unchanged"
    rendered = render(updated)
    if number is None:
        client.call(
            "POST",
            f"/repos/{client.repository}/issues",
            {"title": TITLE, "body": rendered, "labels": [LABEL]},
        )
        return "created"
    payload: dict[str, Any] = {"body": rendered}
    if not updated:
        payload |= {"state": "closed", "state_reason": "completed"}
    client.call("PATCH", f"/repos/{client.repository}/issues/{number}", payload)
    return "updated" if updated else "closed"


def main() -> int:
    """Triage the run described by the event the workflow received."""
    path = Path(os.environ["GITHUB_EVENT_PATH"])
    event = json.loads(path.read_text(encoding="utf-8"))
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("GH_TOKEN or GITHUB_TOKEN is required")
    branch = "main"
    repository = event.get("repository") if isinstance(event, dict) else None
    if isinstance(repository, dict):
        name = repository.get("default_branch")
        if isinstance(name, str) and name:
            branch = name
    outcome = triage(Client(token, os.environ["GITHUB_REPOSITORY"]), event, branch)
    print(f"Default branch failure triage: {outcome}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
