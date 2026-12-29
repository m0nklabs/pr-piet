#!/usr/bin/env python3
"""Pin the workflow wiring for a dedupe-skipped review run (pr-piet #35).

The status-comment regression (a dedupe-skipped run overwrote the status with
its own verdict) was fixed in reusable-pr-piet.yml plus submit_review.py. These
lightweight assertions parse the workflow YAML so a wrong output name, a wrong
step id or a revert of the dedupe gate fails the suite.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "reusable-pr-piet.yml"


def _jobs() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _step(job: str, name: str) -> dict:
    for step in _jobs()[job]["steps"]:
        if step.get("name", "").startswith(name):
            return step
    raise AssertionError(f"step {name!r} not found in {job}")


class TestDedupeSkipWorkflowWiring(unittest.TestCase):
    def test_both_submit_steps_pass_the_dedupe_skip_file(self):
        for job, prefix in (
            ("review_tier1", "Submit formele GitHub review"),
            ("review_tier2", "Submit formele review"),
        ):
            run = _step(job, prefix)["run"]
            self.assertIn('--dedupe-skipped-file "$dedupe_skip_path"', run, job)
            self.assertIn('echo "dedupe_skipped=true" >> "$GITHUB_OUTPUT"', run, job)
            self.assertIn(
                'echo "dedupe_state=$(cat "$dedupe_skip_path")" >> "$GITHUB_OUTPUT"',
                run,
                job,
            )

    def test_status_steps_mirror_the_existing_review_on_dedupe_skip(self):
        for job, prefix in (
            ("review_tier1", "Één eindbeoordeling"),
            ("review_tier2", "Tier-2 eindbeoordeling"),
        ):
            run = _step(job, prefix)["run"]
            self.assertIn("steps.submit.outputs.dedupe_skipped", run, job)
            self.assertIn("steps.submit.outputs.dedupe_state", run, job)

    def test_detect_steps_force_clean_false_on_dedupe_skip(self):
        for job, clean in (("review_tier1", "tier1_clean"), ("review_tier2", "tier2_clean")):
            run = _step(job, "Detecteer")["run"]
            block = 'if [ "${{ steps.submit.outputs.dedupe_skipped }}" = "true" ]; then'
            self.assertIn(block, run, job)
            after = run.split(block, 1)[1]
            self.assertIn('clean="false"', after.split("fi", 1)[0], job)
            self.assertIn(f"{clean}=${{clean}}", run, job)

    def test_tier2_gate_runs_only_on_clean_tier1(self):
        cond = _jobs()["review_tier2"]["if"]
        self.assertIn("needs.review_tier1.outputs.tier1_clean == 'true'", cond)


if __name__ == "__main__":
    unittest.main()
