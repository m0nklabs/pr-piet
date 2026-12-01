"""Unit-tests voor upsert_status_comment (één persistente eindbeoordeling
per PR — operator-besluit 2026-10-03, caretaker PR #12).

Run: python3 -m unittest tests.test_upsert_status_comment -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from upsert_status_comment import (  # noqa: E402
    STATUS_MARKER,
    find_status_comment,
    status_comments,
    render_status,
)

HEAD = "abcdef1234567890abcdef1234567890abcdef12"


class TestRenderStatus(unittest.TestCase):
    def test_clean_contains_marker_and_verdict(self):
        body = render_status("clean", HEAD)
        self.assertIn(STATUS_MARKER, body)
        self.assertIn("no findings", body)
        self.assertIn("`abcdef12`", body)

    def test_findings_points_at_formal_review(self):
        body = render_status("findings", HEAD)
        self.assertIn(STATUS_MARKER, body)
        self.assertIn("findings", body)
        self.assertIn("inline suggestions", body)

    def test_detail_is_appended(self):
        body = render_status("clean", HEAD, "12 bestanden")
        self.assertIn("12 bestanden", body)

    def test_running_state_marks_start_of_review(self):
        """Operator-wens 2026-10-03: één post, in de tijd geëdit —
        start ("review loopt") en eindconclusie in DEZELFDE comment."""
        body = render_status("running", HEAD)
        self.assertIn(STATUS_MARKER, body)
        self.assertIn("review in progress", body)
        self.assertIn("`abcdef12`", body)

    def test_failed_state_is_honest(self):
        """Een gefaalde run mag de thread niet in 'in progress' achterlaten
        (gezien bij de mislukte /review2-E2E op pr-piet-test PR #19)."""
        body = render_status("failed", HEAD)
        self.assertIn(STATUS_MARKER, body)
        self.assertIn("review failed", body)
        self.assertIn("No review was posted", body)

    def test_failed_state_carries_the_reason(self):
        """Operator-besluit 2026-12-01: 'zie de workflow-run' is geen antwoord.

        Wie een review aanvroeg moet op de PR zelf kunnen lezen WAAROM er geen
        review kwam, zodat hij het probleem kan doorgeven in plaats van te
        wachten op iets dat nooit komt.
        """
        reason = "het model leverde geen bruikbare review op (lege of afgekapte output)"
        body = render_status("failed", HEAD, reason)
        self.assertIn(STATUS_MARKER, body)
        self.assertIn("review failed", body)
        self.assertIn(reason, body, "de concrete reden hoort in de body")
        self.assertNotIn(
            "see the workflow run for the error", body,
            "de generieke verwijzing mag niet meer als enige uitleg staan",
        )
        # De reden staat één keer (in de tail), niet ook nog in de head-regel.
        self.assertEqual(body.count(reason), 1)

    def test_body_never_matches_sweep_delete_filter(self):
        """Kritiek: de opschoon-step verwijdert comments die op
        'PR Reviewer Guide' of '[Persistent review]' matchen — de
        statuscomment mag daar nooit onder vallen, anders wist elke run
        zijn eigen eindbeoordeling."""
        for state in ("clean", "findings", "failed", "running"):
            body = render_status(state, HEAD)
            self.assertNotIn("PR Reviewer Guide", body)
            self.assertNotIn("[Persistent review]", body)

    def test_missing_head_is_safe(self):
        body = render_status("clean", "")
        self.assertIn("`?`", body)


class TestFindStatusComment(unittest.TestCase):
    def test_none_when_absent(self):
        comments = [{"id": 1, "body": "PR Reviewer Guide", "updated_at": "x"}]
        self.assertIsNone(find_status_comment(comments))

    def test_oldest_marker_wins(self):
        """De canonieke thread is de OUDSTE comment met onze marker.

        Regressie voor caretaker-llamacpp PR #16 (2026-10-25): met
        "nieuwste-op-updated_at" wezen twee parallelle runs (auto-review +
        /review) elk naar de comment van de ándere run, waardoor de eigen
        comment voor eeuwig op "review in progress" bleef staan.
        """
        comments = [
            {"id": 1, "body": STATUS_MARKER + " oud", "updated_at": "2026-01-01"},
            {"id": 2, "body": STATUS_MARKER + " nieuw", "updated_at": "2026-02-01"},
            {"id": 3, "body": "iets anders", "updated_at": "2026-03-01"},
        ]
        found = find_status_comment(comments)
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], 1)

    def test_choice_is_stable_regardless_of_update_order(self):
        """De keuze mag niet afhangen van wie het laatst schreef."""
        first = [
            {"id": 10, "body": STATUS_MARKER + " a", "updated_at": "2026-01-01"},
            {"id": 20, "body": STATUS_MARKER + " b", "updated_at": "2026-05-01"},
        ]
        second = [
            {"id": 10, "body": STATUS_MARKER + " a", "updated_at": "2026-09-01"},
            {"id": 20, "body": STATUS_MARKER + " b", "updated_at": "2026-05-01"},
        ]
        self.assertEqual(find_status_comment(first)["id"], 10)
        self.assertEqual(find_status_comment(second)["id"], 10)

    def test_status_comments_sorted_oldest_first(self):
        comments = [
            {"id": 30, "body": STATUS_MARKER + " c"},
            {"id": 10, "body": STATUS_MARKER + " a"},
            {"id": 20, "body": "geen marker"},
        ]
        self.assertEqual([c["id"] for c in status_comments(comments)], [10, 30])


if __name__ == "__main__":
    unittest.main()
