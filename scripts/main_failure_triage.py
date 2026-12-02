"""Keep one issue listing the workflows failing on the default branch.

The body is rendered from the latest completed run of each watched workflow, so
it needs no stored state: a passing run drops its row, and the issue closes when
nothing is failing. Every completed run of a watched workflow triggers a resync.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeAlias

API_ROOT = "https://api.github.com"
TITLE = "Default branch workflow failures"
LABEL = "default-branch-failure"
FAILURES = frozenset({"failure", "startup_failure", "timed_out"})
WATCHED = ("Release pipeline", "Scorecard supply-chain security")
Transport: TypeAlias = Callable[[str, str, dict[str, Any] | None], Any]


@dataclass(frozen=True)
class Failing:
    """A watched workflow whose latest completed run on the branch failed."""

    workflow: str
    conclusion: str
    url: str
    sha: str


@dataclass
class Client:
    """Send requests with the token and permissions the workflow grants."""

    token: str
    repository: str
    transport: Transport | None = None

    def call(self, method: str, path: str, payload: dict[str, Any] | None) -> Any:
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


def failing_runs(call: Transport, branch: str) -> list[Failing]:
    """Return the watched workflows whose latest completed run on the branch failed."""
    listing = call("GET", "/actions/workflows?per_page=100", None)
    if not isinstance(listing, dict) or not isinstance(listing.get("workflows"), list):
        raise ValueError("Workflow listing is malformed")
    ids = {
        workflow["name"]: workflow["id"]
        for workflow in listing["workflows"]
        if isinstance(workflow, dict) and workflow.get("name") in WATCHED
    }
    if set(ids) != set(WATCHED):
        missing = ", ".join(sorted(set(WATCHED) - set(ids)))
        raise ValueError(f"No workflow named {missing}")
    failing: list[Failing] = []
    for workflow in sorted(WATCHED):
        runs = call(
            "GET",
            f"/actions/workflows/{ids[workflow]}/runs"
            f"?branch={urllib.parse.quote(branch)}&status=completed&per_page=1",
            None,
        )
        latest = runs.get("workflow_runs") if isinstance(runs, dict) else None
        if not latest:
            continue
        if latest[0]["conclusion"] in FAILURES:
            failing.append(
                Failing(
                    workflow=workflow,
                    conclusion=latest[0]["conclusion"],
                    url=latest[0]["html_url"],
                    sha=latest[0]["head_sha"],
                )
            )
    return failing


def render(failing: list[Failing]) -> str:
    """Render the tracking issue body for the failures found now."""
    if not failing:
        return "No watched workflow is failing on the default branch.\n"
    lines = [
        "The watched workflows whose latest completed run on the default branch",
        "failed are listed below. The issue closes when they pass again.",
        "",
        "| Workflow | Result | Run | Commit |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {item.workflow} | {item.conclusion} | [run]({item.url}) | `{item.sha}` |"
        for item in failing
    ]
    return "\n".join(lines) + "\n"


def sync(client: Client, branch: str) -> str:
    """Create, refresh or close the tracking issue; report what changed."""
    failing = failing_runs(client.call, branch)
    body = render(failing)
    listing = client.call(
        "GET", f"/repos/{client.repository}/issues?labels={LABEL}&state=open", None
    )
    if not isinstance(listing, list):
        raise ValueError("Issue listing is not a list")
    if not listing:
        if not failing:
            return "unchanged"
        client.call(
            "POST",
            f"/repos/{client.repository}/issues",
            {"title": TITLE, "body": body, "labels": [LABEL]},
        )
        return "created"
    issue = listing[0]
    number = issue["number"]
    if not failing:
        client.call(
            "PATCH",
            f"/repos/{client.repository}/issues/{number}",
            {"body": body, "state": "closed", "state_reason": "completed"},
        )
        return "closed"
    if issue.get("body") == body:
        return "unchanged"
    client.call("PATCH", f"/repos/{client.repository}/issues/{number}", {"body": body})
    return "updated"


def main() -> int:
    """Sync the tracking issue for the branch the event names."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("GH_TOKEN or GITHUB_TOKEN is required")
    client = Client(token, os.environ["GITHUB_REPOSITORY"])
    branch = os.environ.get("DEFAULT_BRANCH", "main")
    print(f"Default branch failure triage: {sync(client, branch)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
