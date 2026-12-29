#!/usr/bin/env python3
"""Tests voor de tijdvenster-dedupe in submit_review.py (pure helpers)."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from submit_review import _review_marker, minutes_since  # noqa: E402


class TestMinutesSince(unittest.TestCase):
    def test_recent_timestamp_is_small(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        age = minutes_since(now)
        self.assertIsNotNone(age)
        self.assertLess(age, 1.0)

    def test_hour_old_is_about_sixty(self):
        stamp = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        age = minutes_since(stamp)
        self.assertGreater(age, 59.0)
        self.assertLess(age, 61.0)

    def test_empty_and_garbage_are_none(self):
        self.assertIsNone(minutes_since(""))
        self.assertIsNone(minutes_since("not-a-timestamp"))

    def test_naive_timestamp_is_treated_as_utc(self):
        # GitHub levert altijd 'Z', maar een naive stamp mag geen crash geven.
        naive = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        age = minutes_since(naive)
        self.assertGreater(age, 4.0)
        self.assertLess(age, 6.0)


class TestReviewMarker(unittest.TestCase):
    def test_marker_contains_head(self):
        sha = "5ce8364b" + "0" * 32
        marker = _review_marker(sha)
        self.assertIn(sha, marker)
        self.assertTrue(marker.startswith("<!--"))
        self.assertTrue(marker.endswith("-->"))


if __name__ == "__main__":
    unittest.main()


class TestModelInBody(unittest.TestCase):
    """De dedupe mag alleen een écht duplicaat (zelfde model) overslaan."""

    def test_reads_the_meta_line(self):
        from submit_review import model_in_body

        body = "## PR-Piet review\n\nhead `bede5447` · model `z-ai/glm-5.3` · 1 blocking\n"
        self.assertEqual(model_in_body(body), "z-ai/glm-5.3")

    def test_missing_model_is_empty(self):
        from submit_review import model_in_body

        self.assertEqual(model_in_body("## PR-Piet review\n\nhead `abc` · 0 blocking"), "")
        self.assertEqual(model_in_body(""), "")

    def test_different_models_are_not_duplicates(self):
        from submit_review import model_in_body

        previous = "head `abc` · model `deepseek/deepseek-v4.1-flash-1017` · 1 blocking"
        self.assertNotEqual(
            model_in_body(previous), "github-copilot/openai/gpt-6.1-sol"
        )
        self.assertEqual(
            model_in_body(previous), "deepseek/deepseek-v4.1-flash-1017"
        )


class TestStatusStateFromReviewBody(unittest.TestCase):
    """Een dedupe-skip spiegelt de status van de bestaande review."""

    def test_headings_map_to_status_states(self):
        from submit_review import status_state_from_review_body

        self.assertEqual(
            status_state_from_review_body("## PR-Piet review — no findings\n\nhead `abc`"),
            "clean",
        )
        self.assertEqual(
            status_state_from_review_body(
                "## PR-Piet review — nothing to review\n\nhead `abc`"
            ),
            "skipped",
        )
        self.assertEqual(
            status_state_from_review_body(
                "## PR-Piet review — non-blocking findings\n\nhead `abc`"
            ),
            "findings",
        )
        self.assertEqual(
            status_state_from_review_body(
                "## PR-Piet review — changes requested\n\nhead `abc`"
            ),
            "findings",
        )

    def test_unknown_or_empty_body_defaults_to_findings(self):
        from submit_review import status_state_from_review_body

        self.assertEqual(status_state_from_review_body(""), "findings")
        self.assertEqual(
            status_state_from_review_body("## PR-Piet review\n\nhead `abc`"),
            "findings",
        )

    def test_heading_is_found_case_insensitively_below_markers(self):
        from submit_review import status_state_from_review_body

        body = "<!-- marker -->\n## PR-Piet review — No Findings\n\nhead `abc`\n"
        self.assertEqual(status_state_from_review_body(body), "clean")
        body = "<!-- marker -->\n## PR-Piet review — Nothing To Review\n\nhead `abc`\n"
        self.assertEqual(status_state_from_review_body(body), "skipped")


class TestStatusStateFromRenderedBody(unittest.TestCase):
    """Pin the parser against the headings render_review_body actually emits."""

    def test_render_then_parse_round_trips_every_state(self):
        from submit_review import render_review_body, status_state_from_review_body

        def rendered(review: dict) -> str:
            return render_review_body(
                {"review": review}, "abcdef12", model_label="z-ai/glm-5.3"
            )

        cases = [
            ({"key_issues_to_review": []}, "clean"),
            ({"no_reviewable_files": True, "key_issues_to_review": []}, "skipped"),
            ({"key_issues_to_review": [{
                "issue_header": "[hypothetical] Maybe",
                "issue_content": "uncertain",
                "relevant_file": "a.py",
                "start_line": 1,
                "end_line": 1,
            }]}, "findings"),
            ({"key_issues_to_review": [{
                "issue_header": "[verified-bug] Real",
                "issue_content": "confirmed",
                "relevant_file": "a.py",
                "start_line": 1,
                "end_line": 1,
            }]}, "findings"),
        ]
        for review, expected in cases:
            with self.subTest(review=review):
                self.assertEqual(
                    status_state_from_review_body(rendered(review)), expected
                )
