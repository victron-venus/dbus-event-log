"""Keep one issue listing the workflows failing on the default branch.

The body is rendered from the latest completed run of each watched workflow, so
it needs no stored state: a passing run drops its row, and the issue closes when
nothing is failing. Every completed run of a watched workflow triggers a resync,
and a daily schedule covers an event that never arrived. The issue's label is
created when the repository does not have it yet.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeAlias

API_ROOT = "https://api.github.com"
TITLE = "Default branch workflow failures"
LABEL = "default-branch-failure"
LABEL_COLOR = "b60205"
LABEL_DESCRIPTION = "A watched workflow is failing on the default branch"
FAILURES = frozenset({"failure", "startup_failure", "timed_out"})
# This workflow is absent on purpose: it resyncs on a schedule itself, so watching
# it would make one failing resync queue another instead of reporting a failure.
WATCHED = ("Release pipeline", "Scorecard supply-chain security")
Transport: TypeAlias = Callable[[str, str, dict[str, Any] | None], Any]


@dataclass(frozen=True)
class Problem:
    """A watched workflow that failed or has no completed run on the branch."""

    workflow: str
    conclusion: str | None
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
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
                body: bytes = response.read()
        except urllib.error.HTTPError as error:
            raise ApiError(error.code, error.read().decode(errors="replace")) from error
        return json.loads(body) if body else None


class ApiError(RuntimeError):
    """A GitHub API response the caller handles instead of a traceback."""

    def __init__(self, status: int, body: str) -> None:
        """Keep the status and body of the rejected request."""
        super().__init__(f"{status}: {body}")
        self.status = status
        self.body = body


def ensure_label(client: Client) -> None:
    """Create the tracking label unless the repository already has it."""
    path = f"/repos/{client.repository}/labels/{urllib.parse.quote(LABEL)}"
    try:
        client.call("GET", path, None)
    except ApiError as error:
        if error.status != 404:
            raise
        client.call(
            "POST",
            f"/repos/{client.repository}/labels",
            {"name": LABEL, "color": LABEL_COLOR, "description": LABEL_DESCRIPTION},
        )


def problems(client: Client, branch: str) -> list[Problem]:
    """Return the watched workflows that failed or have no completed run on the branch."""
    actions = f"/repos/{client.repository}/actions/workflows"
    listing = client.call("GET", f"{actions}?per_page=100", None)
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
    found: list[Problem] = []
    for workflow in sorted(WATCHED):
        runs = client.call(
            "GET",
            f"{actions}/{ids[workflow]}/runs"
            f"?branch={urllib.parse.quote(branch)}&status=completed&per_page=1",
            None,
        )
        latest = runs.get("workflow_runs") if isinstance(runs, dict) else None
        if not latest:
            found.append(Problem(workflow, None, "", ""))
        elif latest[0]["conclusion"] in FAILURES:
            found.append(
                Problem(
                    workflow=workflow,
                    conclusion=latest[0]["conclusion"],
                    url=latest[0]["html_url"],
                    sha=latest[0]["head_sha"],
                )
            )
    return found


def render(found: list[Problem]) -> str:
    """Render the tracking issue body for the problems found now."""
    if not found:
        return "No watched workflow is failing on the default branch.\n"
    lines = [
        "The watched workflows that failed, or have no completed run, on the",
        "default branch are listed below. The issue closes when none remains.",
        "",
        "| Workflow | Result | Run | Commit |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {item.workflow} "
        f"| {item.conclusion or 'no completed run on the default branch'} "
        f"| {f'[run]({item.url})' if item.url else '—'} "
        f"| {f'`{item.sha}`' if item.sha else '—'} |"
        for item in found
    ]
    return "\n".join(lines) + "\n"


def sync(client: Client, branch: str) -> str:
    """Create, refresh or close the tracking issue; report what changed."""
    found = problems(client, branch)
    body = render(found)
    listing = client.call(
        "GET", f"/repos/{client.repository}/issues?labels={LABEL}&state=open", None
    )
    if not isinstance(listing, list):
        raise ValueError("Issue listing is not a list")
    if not listing:
        if not found:
            return "unchanged"
        ensure_label(client)
        client.call(
            "POST",
            f"/repos/{client.repository}/issues",
            {"title": TITLE, "body": body, "labels": [LABEL]},
        )
        return "created"
    issue = listing[0]
    number = issue["number"]
    if not found:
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
