"""Unit-tests voor submit_review.render_review_body — zakelijke review-body
zonder de "PR Reviewer Guide"-candy (operator-wens 2026-10-03, caretaker
PR #12).

Run: python3 -m unittest tests.test_render_review_body -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from submit_review import render_review_body  # noqa: E402

HEAD = "abcdef1234567890abcdef1234567890abcdef12"

CANDY = [
    "PR Reviewer Guide",
    "🔍",
    "key observations",
    "Estimated effort",
    "PR contains tests",
    "No security concerns",
    "No major issues detected",
    "🔵",
]

# Sinds het operator-besluit van 2026-11-02 blokkeert alleen [verified-bug];
# een ongetagde bevinding is non-blocking (zie tests/test_verdict.py).
BLOCKING = {
    "issue_header": "[verified-bug] Off-by-one in chunked() step",
    "issue_content": "range(0, len(items), size + 1) skips the last chunk.",
    "relevant_file": "text_utils.py",
    "start_line": 25,
    "end_line": 25,
}
NONBLOCKING = {
    "issue_header": "Missing size guard",
    "issue_content": "UNCERTAIN: size 0 would loop forever.",
    "relevant_file": "text_utils.py",
    "start_line": 18,
    "end_line": 18,
}


def data(*issues: dict) -> dict:
    return {"review": {"key_issues_to_review": list(issues)}}


UNTAGGED = {
    "issue_header": "Off-by-one in chunked() step",
    "issue_content": "range(0, len(items), size + 1) skips the last chunk.",
    "relevant_file": "text_utils.py",
    "start_line": 25,
    "end_line": 25,
}


class TestRenderReviewBody(unittest.TestCase):
    def test_untagged_finding_is_non_blocking(self):
        """Policy 2026-11-02: an unclassified finding must not block a merge."""
        body = render_review_body(data(UNTAGGED), HEAD)
        self.assertIn("## PR-Piet review — non-blocking findings", body)
        self.assertIn("0 blocking", body)
        self.assertIn("(non-blocking)", body)

    def test_blocking_findings_heading_and_detail(self):
        body = render_review_body(data(BLOCKING), HEAD)
        self.assertIn("## PR-Piet review — changes requested", body)
        self.assertIn("`abcdef12`", body)
        self.assertIn("1 blocking", body)
        self.assertIn("Off-by-one in chunked() step", body)
        self.assertIn("`text_utils.py:25`", body)
        self.assertIn("skips the last chunk", body)

    def test_clean_body_is_short_and_sober(self):
        body = render_review_body(data(), HEAD)
        self.assertIn("## PR-Piet review — no findings", body)
        self.assertIn("No blocking issues were found", body)

    def test_nonblocking_only_is_labelled(self):
        body = render_review_body(data(NONBLOCKING), HEAD)
        self.assertIn("non-blocking findings", body)
        self.assertIn("(non-blocking)", body)

    def test_no_candy_phrases_or_emoji(self):
        """Kernklacht van de operator: geen 'candy ass'-look meer."""
        for payload in (data(BLOCKING, NONBLOCKING), data(), data(NONBLOCKING)):
            body = render_review_body(payload, HEAD)
            for needle in CANDY:
                self.assertNotIn(needle, body, f"candy gevonden: {needle}")

    def test_findings_are_numbered_in_order(self):
        body = render_review_body(data(BLOCKING, NONBLOCKING), HEAD)
        self.assertLess(body.index("1. **"), body.index("2. **"))

    def test_missing_head_is_handled(self):
        body = render_review_body(data(BLOCKING), "")
        self.assertNotIn("head `", body)

    def test_answer_hint_is_shown_with_findings(self):
        """Agents learn where an answer is read: the last reply of a resolved thread."""
        for payload in (data(BLOCKING), data(NONBLOCKING), data(BLOCKING, NONBLOCKING)):
            body = render_review_body(payload, HEAD)
            self.assertEqual(body.count("<sub>Answering a finding:"), 1)
            self.assertIn("<sub>Answering a finding:", body)
            self.assertIn("resolve the thread", body)
            self.assertIn("PR conversation is not read", body)
            self.assertIn("skipped as a duplicate", body)
            self.assertIn("within 15 minutes", body)
            self.assertTrue(body.endswith("</sub>"), body[-40:])

    def test_answer_hint_quotes_the_configured_dedupe_window(self):
        """The number comes from --dedupe-window-minutes, not from a literal in the hint."""
        body = render_review_body(data(BLOCKING), HEAD, dedupe_window_minutes=30)
        self.assertIn("within 30 minutes", body)
        self.assertNotIn("within 15 minutes", body)

    def test_answer_hint_drops_the_dedupe_sentence_when_dedupe_is_off(self):
        body = render_review_body(data(BLOCKING), HEAD, dedupe_window_minutes=0)
        self.assertIn("<sub>Answering a finding:", body)
        self.assertNotIn("duplicate", body)

    def test_answer_hint_none_window_matches_the_fallback_route(self):
        """None is _blocking_review's fallback route: any earlier bot review blocks."""
        body = render_review_body(data(BLOCKING), HEAD, dedupe_window_minutes=None)
        self.assertIn("already has a PR-Piet review is skipped as a duplicate", body)
        self.assertNotIn("minutes", body)

    def test_answer_hint_is_absent_without_findings(self):
        body = render_review_body(data(), HEAD)
        self.assertNotIn("Answering a finding", body)


if __name__ == "__main__":
    unittest.main()


class TestReviewIdentity(unittest.TestCase):
    """Het incrementele anker (fork-patch #6) leunt op de identity-marker in
    ONZE formele review-body — pr-piet ruimt de pr-agent guide-comments
    immers op."""

    def test_default_identity_is_full(self):
        body = render_review_body(data(BLOCKING), HEAD)
        self.assertIn("<!-- pr-agent:review:full -->", body)

    def test_incremental_identity_is_used_when_asked(self):
        from submit_review import PR_REVIEW_IDENTITY_INCREMENTAL

        body = render_review_body(data(BLOCKING), HEAD, PR_REVIEW_IDENTITY_INCREMENTAL)
        self.assertIn("<!-- pr-agent:review:incremental -->", body)
        self.assertNotIn("<!-- pr-agent:review:full -->", body)

    def test_identity_marker_is_within_first_five_lines(self):
        """Regressietest (E2E pr-piet-test PR #22): de identity-matcher van de
        fork kijkt alleen in de eerste 5 regels van de body. Stond de marker
        achteraan (na de findings), dan werd het incrementele anker gemist en
        draaide elke push een volledige review."""
        for payload in (data(BLOCKING, NONBLOCKING), data(), data(NONBLOCKING)):
            body = render_review_body(payload, HEAD, "<!-- pr-agent:review:full -->")
            head_lines = body.splitlines()[:5]
            self.assertTrue(
                any("<!-- pr-agent:review:" in line for line in head_lines),
                f"identity-marker niet in de eerste 5 regels: {head_lines}",
            )

    def test_identity_helper_picks_incremental_only_for_incremental_body(self):
        from submit_review import (
            PR_REVIEW_IDENTITY_FULL,
            PR_REVIEW_IDENTITY_INCREMENTAL,
            identity_for_body,
        )

        self.assertEqual(
            identity_for_body("## Incremental PR Reviewer Guide\n\nx"),
            PR_REVIEW_IDENTITY_INCREMENTAL,
        )
        self.assertEqual(
            identity_for_body("## PR Reviewer Guide\n\nno issues"),
            PR_REVIEW_IDENTITY_FULL,
        )
        self.assertEqual(identity_for_body(""), PR_REVIEW_IDENTITY_FULL)
