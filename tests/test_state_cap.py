"""Unit-tests voor de cap op de persistente bevindingen-state.

Aanleiding: bij elke her-review herhaalt de prompt een eerdere bevinding
"word for word". Stond de opgeslagen tekst afgekapt op 400 tekens, dan werd die
afgekapte tekst dus elke ronde opnieuw gepost — inclusief de afgekapte staart,
waardoor de bruikbare uitleg verloren ging (gezien op oelala #292, 2026-11-29).
Operator-besluit 2026-12-01: cap naar 2000.

Run: python3 -m unittest tests.test_state_cap -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import submit_review  # noqa: E402


class TestStateCap(unittest.TestCase):
    def test_cap_is_2000(self):
        self.assertEqual(submit_review._MAX_STATE_CONTENT, 2000)

    def test_content_below_the_cap_is_not_clipped(self):
        content = "x" * 1500
        entry = submit_review._state_entry(
            {"relevant_file": "a.py", "issue_header": "[backlog] t", "issue_content": content},
            "active",
        )
        self.assertEqual(len(entry["content"]), 1500)
        self.assertFalse(entry["content"].endswith("…"))

    def test_marker_never_exceeds_the_hard_limit(self):
        """GitHub weigert een review-body boven 65.536 tekens; een review die
        niet geplaatst kan worden is de faalmodus die we net hebben weggehaald.
        De marker moet dus altijd binnen de eigen grens blijven."""
        import json
        findings = [
            {
                "id": f"f{i}.py::[backlog] t{i}",
                "state": "active",
                "path": f"f{i}.py",
                "start_line": 1,
                "end_line": 2,
                "header": f"[backlog] t{i}",
                "content": "z" * 1999,
            }
            for i in range(20)
        ]
        marker = submit_review.findings_state_marker(findings)
        self.assertLessEqual(len(marker), submit_review._MAX_STATE_MARKER)
        payload = marker.split("pr-piet-findings:v1 ", 1)[1].rsplit(" -->", 1)[0]
        trimmed = json.loads(payload)["findings"]
        self.assertGreaterEqual(len(trimmed), 1, "er moet minstens één bevinding overblijven")
        # Wat overleeft moet de VOORAAN geordende set zijn (actief eerst), dus de
        # bewaarde id's zijn een prefix van de input — niet de nieuwste.
        self.assertEqual([e["id"] for e in trimmed], [f["id"] for f in findings[: len(trimmed)]])

    def test_model_derived_line_numbers_cannot_inflate_the_marker(self):
        """start_line/end_line gingen ongeclipt mee: een 120k-tekens string gaf
        een marker van 240k (bevinding op #12). Nu ge-coerced naar int of None."""
        entry = submit_review._state_entry(
            {"relevant_file": "a.py", "issue_header": "[backlog] x",
             "issue_content": "c", "start_line": "9" * 120000, "end_line": ["a", "b"]},
            "active",
        )
        self.assertIsNone(entry["start_line"])
        self.assertIsNone(entry["end_line"])
        self.assertLessEqual(len(submit_review.findings_state_marker([entry])), 500)

    def test_id_is_stable_across_the_stored_form(self):
        """De hash moet over WAT WE OPSLAAN gaan, niet over de ruwe invoer.
        Anders levert opnieuw aanbieden van de bewaarde (geclipte) velden een
        ander id op en verschijnt dezelfde bevinding alsnog dubbel — blocking
        bevinding 'Identity drift' op #12."""
        raw = {
            "relevant_file": "a" * 400 + "/x.py",
            "issue_header": "[verified-bug] " + "h" * 5000,
            "issue_content": "c",
        }
        first = submit_review._state_entry(raw, "active")
        replayed = submit_review._state_entry(
            {
                "relevant_file": first["path"],
                "issue_header": first["header"],
                "issue_content": "c",
            },
            "active",
        )
        self.assertEqual(first["id"], replayed["id"], "round-trip moet hetzelfde id geven")
        state = submit_review.build_findings_state(
            [{"relevant_file": first["path"], "issue_header": first["header"],
              "issue_content": "c"}],
            [first],
            pr_paths=None,
        )
        self.assertEqual(len(state), 1, "geen dubbele entry bij her-invoer")
        self.assertEqual(state[0]["state"], "active")

    def test_short_keys_stay_unhashed_but_identities_are_not_clipped(self):
        """Korte keys blijven kaal (achterwaarts compatibel) en de identiteit
        wordt niet ingekort: pad en header staan er volledig in."""
        short = {"relevant_file": "a" * 100, "issue_header": "h" * 100}
        self.assertNotIn("#", submit_review._finding_key(short))
        entry = submit_review._state_entry(
            {"relevant_file": "p" * 250, "issue_header": "+" * 199,
             "issue_content": "c"},
            "active",
        )
        self.assertEqual(entry["path"], "p" * 250, "pad wordt niet meer geclipt")
        self.assertEqual(entry["header"], "+" * 199, "header wordt niet meer geclipt")

    def test_legacy_id_does_not_duplicate_a_finding(self):
        """Markers van vóór de hash-invoering bewaren de kale 'path::header'.
        Zonder die vorm als match te tellen verschijnt een bevinding één ronde
        dubbel: active (nieuwe id) + resolved (oude id) — blocking bevinding #12."""
        long_header = "[verified-bug] " + "h" * 5000
        issue = {"relevant_file": "a.py", "issue_header": long_header, "issue_content": "nieuw"}
        legacy = {
            "id": f"a.py::{long_header}", "state": "active", "path": "a.py",
            "header": long_header, "content": "oud",
        }
        state = submit_review.build_findings_state([issue], [legacy], pr_paths=None)
        self.assertEqual(len(state), 1, "geen dubbele entry na de id-formaatwissel")
        self.assertEqual(state[0]["state"], "active")
        self.assertIn("#", state[0]["id"], "de nieuwe id is de gehashte vorm")

    def test_marker_shares_the_github_body_budget(self):
        """De marker deelt 65.536 tekens met de gerenderde body. Zonder budget
        gaf 8 x 5000 tekens een body+marker van 69.948 -> GitHub weigert de
        review (blocking bevinding 'Body overflow' op #12)."""
        findings = [
            {
                "id": f"f{i}.py::[backlog] t{i}", "state": "active", "path": f"f{i}.py",
                "start_line": 1, "end_line": 2, "header": f"[backlog] t{i}",
                "content": "z" * 5000,
            }
            for i in range(8)
        ]
        raw_body = "x" * 40000
        budget = submit_review.GITHUB_BODY_LIMIT - len(raw_body) - submit_review._BODY_HEADROOM
        marker = submit_review.findings_state_marker(findings, max_len=budget)
        self.assertLessEqual(
            len(raw_body) + len(marker), submit_review.GITHUB_BODY_LIMIT,
            "body + marker moet onder GitHubs limiet blijven",
        )
        # En zonder budget zou het wél misgaan: dat is de regressie die dit dekt.
        unbounded = submit_review.findings_state_marker(findings)
        self.assertGreater(len(raw_body) + len(unbounded), submit_review.GITHUB_BODY_LIMIT)

    def test_entry_that_cannot_fit_yields_no_marker(self):
        """De 'laatste entry'-uitzondering is weg: past hij niet, dan geen state.
        Nooit een marker die GitHub's bodylimiet laat klappen."""
        impossible = {
            "id": "x", "state": "active", "path": "p",
            "start_line": 1, "end_line": 2, "header": "h", "content": "z" * 40000,
        }
        self.assertEqual(submit_review.findings_state_marker([impossible]), "")

    def test_short_keys_stay_backwards_compatible(self):
        """Bestaande markers moeten herkend blijven: korte keys veranderen niet."""
        issue = {"relevant_file": "x/y.py", "issue_header": "[backlog] t"}
        self.assertEqual(submit_review._finding_key(issue), "x/y.py::[backlog] t")

    def test_overlong_header_gets_a_bounded_unique_key(self):
        issue = {"relevant_file": "a.py", "issue_header": "[verified-bug] " + "h" * 5000}
        key = submit_review._finding_key(issue)
        self.assertLessEqual(len(key), 60, "een lange key wordt begrensd")
        self.assertIn("#", key, "en herkenbaar gehasht")
        other = dict(issue, issue_header="[verified-bug] " + "h" * 5001)
        self.assertNotEqual(key, submit_review._finding_key(other),
                            "twee lange headers mogen niet op dezelfde key vallen")

    def test_single_huge_entry_cannot_bypass_the_marker_cap(self):
        """De trimmer stopt bij één entry; zonder clips op path/header leverde
        die escape een marker van 140k op (blocking bevinding op #12)."""
        big = {
            "relevant_file": "a" * 600,
            "issue_header": "[verified-bug] " + "h" * 70000,
            "issue_content": "c" * 9999,
        }
        entry = submit_review._state_entry(big, "active")
        self.assertLessEqual(len(entry["id"]), 60, "de identiteit wordt begrensd")
        marker = submit_review.findings_state_marker([entry])
        # De entry zelf is bewust NIET geclipt (identiteit en padfilter moeten op
        # de echte waarde werken); past hij niet, dan is er geen marker — nooit
        # een te grote.
        self.assertLessEqual(len(marker), submit_review._MAX_STATE_MARKER)
        self.assertEqual(marker, "", "een onmogelijk grote entry levert geen state op")

    def test_content_above_the_cap_is_clipped_with_marker(self):
        content = "y" * 5000
        entry = submit_review._state_entry(
            {"relevant_file": "a.py", "issue_header": "[backlog] t", "issue_content": content},
            "active",
        )
        self.assertEqual(len(entry["content"]), 2001, "2000 tekens + het weglatingsteken")
        self.assertTrue(entry["content"].endswith("…"))


if __name__ == "__main__":
    unittest.main()
