#!/usr/bin/env python3
"""Pin the org-wide tier-1 default in the reusable workflow."""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "reusable-pr-piet.yml"


class TestTier1Default(unittest.TestCase):
    def _inputs(self) -> dict:
        doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        # YAML 1.1 parses the unquoted `on` key as True.
        on = doc.get(True) or doc.get("on")
        return on["workflow_call"]["inputs"]

    def test_tier1_default_is_the_copilot_gpt_6_1_sol_route(self):
        inputs = self._inputs()
        default = inputs["model_tier1"]["default"]
        self.assertEqual(default, "openai/github-copilot/openai/gpt-6.1-sol")
        # The cosmetic label must track the model's last path segment.
        self.assertEqual(
            inputs["model_tier1_label"]["default"], default.rsplit("/", 1)[-1]
        )


if __name__ == "__main__":
    unittest.main()
