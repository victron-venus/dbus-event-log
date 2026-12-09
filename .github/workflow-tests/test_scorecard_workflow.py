"""Keep OpenSSF publication compatible and GitHub upload fail closed."""

import importlib.util
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCORECARD_PIN = re.compile(
    r"uses:[ \t]+ossf/scorecard-action@([0-9a-f]{40})[ \t]+#[ \t]*(v\d+\.\d+\.\d+)[ \t]*$",
    re.MULTILINE,
)
# Each scorecard-action release bundles one Scorecard release, and the completeness
# guard is revalidated against exactly that release. Renovate maintains the inline
# release comment that selects the entry here, so an automatic bump is checked by
# this test as well as by the guard it changes on main.
BUNDLED = {
    "v2.6.0": {
        "version": "v5.7.0",
        "commit": "d7552fb3cdc05e9f6426177d3328887304fce554",
    },
}
ALLOWED = {
    "actions/checkout",
    "actions/upload-artifact",
    "github/codeql-action/upload-sarif",
    "ossf/scorecard-action",
    "step-security/harden-runner",
}


def guard_release():
    """Load the Scorecard release the completeness guard accepts."""
    spec = importlib.util.spec_from_file_location(
        "validate_scorecard_json", ROOT / "scripts/validate_scorecard_json.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load the Scorecard completeness guard")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.VERSION


def validate_bundled_release(source, guard):
    """Require the guard's release to be the one the pinned action bundles."""
    pins = SCORECARD_PIN.findall(source)
    if len(pins) != 1:
        raise ValueError(
            "Expected one scorecard-action step pinned to a commit SHA with an "
            "inline release comment"
        )
    action = pins[0][1]
    if action not in BUNDLED:
        raise ValueError(
            f"No Scorecard release recorded for scorecard-action {action}; read "
            "that release's notes, scan a repository with it, then record the "
            "bundled release in BUNDLED and scripts/validate_scorecard_json.py"
        )
    bundles = BUNDLED[action]
    if guard != bundles:
        raise ValueError(
            "scorecard-action "
            f"{action} bundles Scorecard {bundles['version']} ({bundles['commit']}) "
            f"but the guard pins {guard.get('version')} ({guard.get('commit')}); "
            "revalidate the guard and its fixture against the bundled release first"
        )
    return bundles


def validate(workflow):
    """Apply the pinned action's publishing constraints to the real workflow."""
    assert "env" not in workflow and "defaults" not in workflow
    assert workflow["permissions"] == "read-all"
    jobs = workflow["jobs"]
    publisher = jobs["scorecard"]
    assert publisher["runs-on"] == "ubuntu-latest"
    assert not {"env", "defaults", "container", "services"} & publisher.keys()
    assert publisher["permissions"]["id-token"] == "write"
    for job_id, job in jobs.items():
        if job_id != "scorecard":
            assert job.get("permissions", {}).get("id-token") != "write"
    for step in publisher["steps"]:
        assert "run" not in step
        assert step["uses"].split("@")[0] in ALLOWED
    scan = next(s for s in publisher["steps"] if s["uses"].startswith("ossf/scorecard-action@"))
    assert scan["with"]["publish_results"] == "true"
    artifact = next(
        s for s in publisher["steps"] if s["uses"].startswith("actions/upload-artifact@")
    )
    assert set(artifact["with"]["path"].split()) == {"results.json", "results.sarif"}
    assert artifact["with"]["if-no-files-found"] == "error"
    analysis = jobs["analysis"]
    assert analysis["needs"] == "scorecard"
    steps = analysis["steps"]
    download = next(s for s in steps if s.get("uses", "").startswith("actions/download-artifact@"))
    assert download["with"] == {"name": artifact["with"]["name"]}
    guard_index = next(i for i, s in enumerate(steps) if s.get("id") == "scorecard_completeness")
    upload_index = next(
        i
        for i, s in enumerate(steps)
        if s.get("uses", "").startswith("github/codeql-action/upload-sarif@")
    )
    assert guard_index < upload_index
    assert "python3 scripts/validate_scorecard_json.py" in steps[guard_index]["run"]
    assert (
        steps[upload_index]["if"]
        == "${{ success() && steps.scorecard_completeness.outcome == 'success' }}"
    )
    assert steps[upload_index]["with"]["sarif_file"] == "results.sarif"


class ScorecardWorkflowTests(unittest.TestCase):
    """Exercise the checked-in workflow and the known unsafe arrangements."""

    def setUp(self):
        # BaseLoader yields basic strings/collections, never Python objects.
        self.workflow = yaml.load(  # nosec B506
            (ROOT / ".github/workflows/scorecards.yml").read_text(),
            Loader=yaml.BaseLoader,
        )

    def test_publishing_and_guarded_upload_contract(self):
        validate(self.workflow)

    def test_pinned_action_bundles_the_release_the_guard_accepts(self):
        source = (ROOT / ".github/workflows/scorecards.yml").read_text()
        self.assertEqual(validate_bundled_release(source, guard_release()), guard_release())

    def test_unrecorded_action_bump_names_the_next_step(self):
        source = (ROOT / ".github/workflows/scorecards.yml").read_text()
        bumped = SCORECARD_PIN.sub(lambda pin: pin[0].replace(pin[2], "v2.7.0"), source)
        with self.assertRaisesRegex(
            ValueError, r"No Scorecard release recorded for scorecard-action v2\.7\.0"
        ):
            validate_bundled_release(bumped, guard_release())

    def test_guard_pin_disagreeing_with_the_action_release_fails(self):
        source = (ROOT / ".github/workflows/scorecards.yml").read_text()
        previous = {
            "version": "v5.6.0",
            "commit": "61e84743356275f6ffca23b1b2f2cb945e19eb96",
        }
        with self.assertRaisesRegex(ValueError, "revalidate the guard"):
            validate_bundled_release(source, previous)

    def test_mutable_or_uncommented_action_reference_is_rejected(self):
        source = (ROOT / ".github/workflows/scorecards.yml").read_text()
        cases = {
            "moving tag": SCORECARD_PIN.sub("uses: ossf/scorecard-action@v2.6.0", source),
            "moving comment": SCORECARD_PIN.sub(
                lambda pin: pin[0].split(" #")[0] + "  # main", source
            ),
        }
        for label, moving in cases.items():
            with (
                self.subTest(case=label),
                self.assertRaisesRegex(ValueError, "inline release comment"),
            ):
                validate_bundled_release(moving, guard_release())

    def test_custom_run_in_publishing_job_is_rejected(self):
        self.workflow["jobs"]["scorecard"]["steps"].append({"run": "python3 guard.py"})
        with self.assertRaises(AssertionError):
            validate(self.workflow)

    def test_validation_job_cannot_mint_publication_identity(self):
        self.workflow["jobs"]["analysis"]["permissions"]["id-token"] = "write"
        with self.assertRaises(AssertionError):
            validate(self.workflow)

    def test_artifact_must_be_from_this_workflow_run(self):
        for step in self.workflow["jobs"]["analysis"]["steps"]:
            if step.get("uses", "").startswith("actions/download-artifact@"):
                step["with"]["run-id"] = "1234"
        with self.assertRaises(AssertionError):
            validate(self.workflow)

    def test_upload_cannot_run_without_successful_completeness_guard(self):
        for step in self.workflow["jobs"]["analysis"]["steps"]:
            if step.get("uses", "").startswith("github/codeql-action/upload-sarif@"):
                step["if"] = "always()"
        with self.assertRaises(AssertionError):
            validate(self.workflow)

    def test_scan_must_preserve_both_original_formats(self):
        for step in self.workflow["jobs"]["scorecard"]["steps"]:
            if step["uses"].startswith("actions/upload-artifact@"):
                step["with"]["path"] = "results.sarif"
        with self.assertRaises(AssertionError):
            validate(self.workflow)


if __name__ == "__main__":
    unittest.main()
