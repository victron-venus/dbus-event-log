"""Rerun gate integration; a cloned validation job must not pass the gate."""

import importlib.util
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, call

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location(
    "release_control_gate", ROOT / "scripts/release_control.py"
)
rc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rc)
SHA = "a" * 40


class GateIntegrationTests(unittest.TestCase):
    """Publication gates reject stale evidence through the real integration path."""

    def test_gate_rejects_cloned_validation_and_accepts_fresh_execution(self):
        detail = {
            "id": 123,
            "run_attempt": 2,
            "head_sha": SHA,
            "path": rc.WORKFLOW,
            "run_started_at": "2026-11-03T02:00:00Z",
        }
        gate = {
            "name": "Release gate",
            "status": "completed",
            "conclusion": "success",
            "head_sha": SHA,
            "run_attempt": 2,
            "started_at": "2026-11-03T02:01:00Z",
            "completed_at": "2026-11-03T02:05:00Z",
            "steps": [
                {
                    "name": "Check",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-11-03T02:02:00Z",
                    "completed_at": "2026-11-03T02:04:00Z",
                }
            ],
        }
        validation = deepcopy(gate)
        validation.update(
            name="checks / CI gate",
            started_at="2026-11-03T01:01:00Z",
            completed_at="2026-11-03T01:05:00Z",
        )
        gh = Mock()
        gh.api.return_value = detail
        gh.pages.return_value = [gate, validation]
        with self.assertRaisesRegex(rc.ReleaseError, "predates"):
            rc.release_gate_ready(gh, 123, SHA, 2)
        self.assertIn(call("actions/runs/123/attempts/2/jobs", "jobs"), gh.pages.call_args_list)
        validation.update(started_at=gate["started_at"], completed_at=gate["completed_at"])
        self.assertTrue(rc.release_gate_ready(gh, 123, SHA, 2))


if __name__ == "__main__":
    unittest.main()
